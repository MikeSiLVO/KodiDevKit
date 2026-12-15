"""Plugin entry point and the listener behind hovers, completions, phantoms and on-save checks."""

from __future__ import annotations

import sublime_plugin
import sublime

import time
import re
import os
import html
from collections import Counter
from copy import deepcopy
from bisect import bisect_right
from urllib.parse import quote, unquote
from typing import Any, NamedTuple
from enum import Enum

import logging
from lxml import etree as ET
from threading import Timer
import mdpopups

# quiet mdpopups' markdown logger before the local imports start logging
logging.getLogger('MARKDOWN').setLevel(logging.WARNING)

from .libs.utils.infobool import (  # noqa: E402
    STATE_FALSE,
    STATE_INVALID,
    STATE_NEEDS_CONTEXT,
    STATE_OFFLINE,
    STATE_TRUE,
    check_condition,
    probe_booleans,
    read_probe,
)
from .libs.utils.expressions import (  # noqa: E402
    extract_expression_at_offset, flatten_expressions, split_top_level_commas)
from .libs.utils.xml import PARSER, get_root_from_file, parse_error_issue  # noqa: E402
from .libs.utils.validation import (  # noqa: E402
    CallContexts, is_runtime_placeholder, resolve_param_in_name)
from .libs.sublime.view import jump_to_label_declaration  # noqa: E402
from .libs.infoprovider.provider import INFOS  # noqa: E402
from .libs.kodi.jsonrpc import kodi  # noqa: E402

SETTINGS_FILE = 'kodidevkit.sublime-settings'


CONST_ATTRIBUTES = {"x", "y", "width", "height", "center", "max", "min", "w", "h", "time",
                    "acceleration", "delay", "start", "end", "border", "repeat"}


CONST_NODES = {"posx", "posy", "left", "centerleft", "right", "centerright", "top", "centertop",
               "bottom", "centerbottom", "width", "height", "offsetx", "offsety", "textoffsetx",
               "textoffsety", "textwidth", "spinposx", "spinposy", "spinwidth", "spinheight",
               "radioposx", "radioposy", "radiowidth", "radioheight", "markwidth", "markheight",
               "sliderwidth", "sliderheight", "itemgap", "bordersize", "timeperimage", "fadetime",
               "pauseatend", "depth"}

LABEL_TAGS = {"label", "label2", "altlabel", "property", "hinttext"}

VISIBLE_TAGS = {"visible", "enable", "usealttexture", "expression", "autoscroll", "selected"}

# fixed dark background; syntax colors read the same under any theme
POPUP_CSS = """
html, body {
    background-color: #1B2530;
    color: #D8DEE9;
    margin: 0;
    padding: 0;
}
/* element too: mdpopups' own div.mdpopups rule beats a bare class */
div.mdpopups {
    border-left: 3px solid #14A9D5;
    border-top: 1px solid #3E4F5A;
    border-right: 1px solid #3E4F5A;
    border-bottom: 1px solid #3E4F5A;
    border-radius: 0 4px 4px 0;
    background-color: #1B2530;
    color: #D8DEE9;
    padding: 10px 16px;
    margin: 0;
}
.mdpopups div, .mdpopups p {
    background-color: #1B2530;
    color: #D8DEE9;
    margin: 0 0 2px 0;
    padding: 0;
    line-height: 1.5;
}
.mdpopups a {
    color: #14A9D5;
    text-decoration: none;
}
.mdpopups .highlight {
    border-radius: 3px;
    padding: 4px 6px;
    background-color: #1B2530;
}
.mdpopups .kdk-verdict {
    padding: 2px 8px;
    border-radius: 3px;
    font-weight: bold;
}
.mdpopups .kdk-true {
    background-color: #1E4620;
    color: #7CE38B;
}
.mdpopups .kdk-false {
    background-color: #4A1D1D;
    color: #F28B82;
}
.mdpopups .kdk-invalid {
    background-color: #4A3A1D;
    color: #F2C744;
}
.mdpopups .kdk-offline {
    background-color: #2A2F36;
    color: #8A97A5;
}
.mdpopups .kdk-rule {
    border-top: 1px solid #3E4F5A;
    margin: 6px 0;
}
.mdpopups .kdk-sub {
    color: #8A97A5;
    font-size: 0.9em;
}
"""


POPUP_WRAP_COLUMN = 100

# past this a tooltip cannot show the text, and a verdict on unseen text misleads
EXPANSION_LIMIT = 1200

CALL_VARIANT_LIMIT = 6

# color and word, not emoji: emoji fonts differ across platforms
_VERDICT_TEXT = {
    STATE_TRUE: ("kdk-true", "TRUE"),
    STATE_FALSE: ("kdk-false", "FALSE"),
    STATE_INVALID: ("kdk-invalid", "NOT PARSEABLE"),
    STATE_NEEDS_CONTEXT: ("kdk-offline", "NEEDS INCLUDE CONTEXT"),
    STATE_OFFLINE: ("kdk-offline", "KODI UNREACHABLE"),
}

# XML's five predefined entities; conditions carry them as &amp; and quotes
_XML_ENTITIES = {"&quot;": '"', "&apos;": "'", "&lt;": "<", "&gt;": ">", "&amp;": "&"}


def _decode_entities(text):
    """Decode XML's five entities, &amp; last, back to the characters the skin means."""
    for entity, char in _XML_ENTITIES.items():
        if entity != "&amp;":
            text = text.replace(entity, char)
    return text.replace("&amp;", "&")


def _verdict_html(state, detail=""):
    """Verdict pill for a condition, with any detail as a subdued second line."""
    style, label = _VERDICT_TEXT.get(state, ("kdk-offline", "UNKNOWN"))
    body = f'<div><span class="kdk-verdict {style}">{label}</span></div>'
    if detail:
        body += f'<div class="kdk-sub">{html.escape(detail)}</div>'
    return body


# characters that end an operand; hovering one is not on an item
_OPERAND_STOP = set(" \t+|[]<>\"'")


def _on_tag_name(line_text, cursor_offset):
    """True when the caret is on an element's tag name, not an attribute."""
    before = line_text[:cursor_offset]
    if before.rfind("<") <= before.rfind(">"):
        return False
    return bool(re.match(r"</?\s*[\w.-]*$", before[before.rfind("<"):]))


def _operand_clause(line_text, cursor_offset):
    """The single condition item under the caret, or None on an operator or gap."""
    at = line_text[cursor_offset] if 0 <= cursor_offset < len(line_text) else ""
    if not at or at in _OPERAND_STOP:
        return None
    return extract_expression_at_offset(line_text, cursor_offset) or None


class _Step(Enum):
    """A hover step's answer passing the caret on to the next step; None stops with no tooltip."""

    NEXT = 0


_NEXT = _Step.NEXT

_BLOCK_HEADS = {"INFO", "ESCINFO", "VAR", "ESCVAR", "MAP", "ESCMAP", "EXP", "LOCALIZE", "ADDON"}

_CODE_IN_COMMENT = re.compile(
    r'\$INFO\[|\$VAR\[|\$ESCINFO\[|\$EXP\[|\$MAP\[|'
    r'Window\.|Control\.|Skin\.|String\.|Player\.|Container\.|ListItem\.|'
    r'\b(?:Is|Has)[A-Za-z_]+'
)


class _Hover(NamedTuple):
    """What the hover steps read about the caret: its line, word, selection, block and element."""

    view: Any
    region: Any
    scope_name: str
    line_text: str
    cursor_offset: int
    row: int
    word: str
    word_start: int
    selected: str
    scope_content: str
    dollar_pos: int
    token: str
    info_type: str
    info_id: str
    addon_id: str
    element: Any


def _block_parts(token):
    """Keyword, name looked up and any addon id of a $NAME[...] token; empty strings for others."""
    head, bracket, rest = token.partition("[")
    keyword = head[1:] if head.startswith("$") else head
    if not bracket or keyword not in _BLOCK_HEADS:
        return "", "", ""
    content = rest.rsplit("]", 1)[0]
    if keyword != "ADDON":
        return keyword, content.split(",", 1)[0].strip(), ""
    parts = content.split(None, 1)
    if len(parts) == 2:
        return keyword, parts[1].strip(), parts[0].strip()
    return keyword, content.strip(), ""


def _live_tip(info):
    """Kodi's live value of the infolabel; None in the request cooldown, _NEXT when it has none."""
    if getattr(kodi, '_cooldown_until', 0) > time.time():
        return None
    result = kodi.request(method="XBMC.GetInfoLabels", params={"labels": [info]})
    if result:
        _, value = result["result"].popitem()
        if value:
            return str(value)
    return _NEXT


def _window_name_tip(hover):
    """File of the window the all-caps name under the caret names."""
    if "constant.other.allcaps" not in hover.scope_name:
        return _NEXT
    window_name = hover.scope_content.lower()[1:-1]
    window_names = INFOS.WINDOW_NAMES
    if window_name not in window_names:
        return _NEXT
    window_filenames = INFOS.WINDOW_FILENAMES
    window_index = window_names.index(window_name)
    return window_filenames[window_index] if window_index < len(window_filenames) else _NEXT


def _info_tip(hover):
    """Live value of the $INFO block the caret is in; nothing on a [COLOR name inside it."""
    if hover.info_type not in {"INFO", "ESCINFO"}:
        return _NEXT
    start = hover.word_start
    # a word after [COLOR names a color, not an info
    if hover.word and start >= 7 and hover.line_text[start - 7:start].upper() == "[COLOR ":
        return None
    return _live_tip(hover.info_id)


def _localize_tip(hover):
    """Translations of the $LOCALIZE id the caret is in; the hover ends here even with none."""
    if hover.info_type != "LOCALIZE":
        return _NEXT
    return INFOS.return_label(hover.info_id)


def _addon_tip(hover):
    """Text of the $ADDON[id label] string the caret is in."""
    if hover.info_type != "ADDON" or not hover.addon_id or not hover.info_id:
        return _NEXT
    return INFOS.return_addon_label(hover.addon_id, hover.info_id) or _NEXT


def _condition_name_tip(hover):
    """Verdict on the whole condition attribute, with the caret on its name."""
    element = hover.element
    if (element is None or "condition" not in element.attrib
            or "entity.other.attribute-name" not in hover.scope_name
            or hover.scope_content.strip() != "condition"):
        return _NEXT
    return evaluate_condition(hover.view, element.attrib["condition"], element) or _NEXT


def _condition_item_tip(hover):
    """Verdict on the one item under the caret inside a condition attribute."""
    element = hover.element
    if ("string.quoted.double.xml" not in hover.scope_name or element is None
            or "condition" not in element.attrib or not _in_attribute(hover, "condition")):
        return _NEXT
    # the whole attribute shows on the `condition` name
    cond = _operand_clause(hover.line_text, hover.cursor_offset)
    verdict = evaluate_condition(hover.view, cond, element) if cond else None
    return verdict or _NEXT


def _in_attribute(hover, name):
    """True when the caret lies in the first attribute of that name from its line's start on."""
    found = hover.view.find(name + r'\s*=\s*"[^"]*"', hover.view.line(hover.region).begin())
    return bool(found and found.contains(hover.region))


def _element_reference(element, selected):
    """Name an <include> or <font> refers to when the selection is it: its text, else content."""
    if element.text and selected == element.text.strip():
        return element.text.strip()
    if element.tag == "include":
        name = (element.attrib.get("content") or "").strip()
        if name and selected == name:
            return name
    return None


def _line_reference(line_text):
    """Kind and name of the include or font the line refers to, the name None when there is none."""
    attr_match = re.search(r'<include[^>]*\bcontent\s*=\s*"([^"]+)"', line_text)
    if attr_match:
        return "include", attr_match.group(1).strip()
    ref_match = (re.search(r'<(include|font)[^>]*>([^<]+)</\1>', line_text)
                 or re.match(r'\s*<(include|font)[^>]*>(\S+)', line_text))
    if ref_match:
        return ref_match.group(1), ref_match.group(2).strip()
    return "include", None


def _param_tip(hover):
    """A param's live $INFO value or condition verdict; nothing for $PARAM, bools or [COLOR."""
    element = hover.element
    if element is None or element.tag != "param":
        return _NEXT
    text = extract_expression_at_offset(hover.line_text, hover.cursor_offset) or hover.selected.strip()
    # a forwarded $PARAM has nothing to look up
    if "$PARAM[" in text:
        return None
    info = text.split("$INFO[", 1)[1].split("]", 1)[0].split(",", 1)[0].strip() if "$INFO[" in text else ""
    if info:
        tip = _live_tip(info)
        if tip is not _NEXT:
            return tip
    if text.strip().lower() in {"true", "false", "yes", "no"} or "[COLOR" in text.upper():
        return None
    if (any(op in text for op in ['|', '+', '!', '[', ']'])
            and "entity.name.tag" not in hover.scope_name
            and hover.info_type not in {"INFO", "ESCINFO", "VAR", "ESCVAR", "MAP", "ESCMAP", "EXP"}):
        verdict = evaluate_condition(hover.view, text)
        if verdict:
            return verdict
    return _param_condition_tip(hover, text)


def _is_condition_role(role):
    """True when the role places the param in a condition tag or a condition attribute."""
    return isinstance(role, tuple) and (
        (role[0] == "tag" and role[1] in VISIBLE_TAGS) or (role[0] == "attr" and role[1] == "condition"))


def _param_condition_tip(hover, text):
    """Verdict on a bare param value, only where the include uses the param as a condition."""
    element = hover.element
    parent = element.getparent()
    if (parent is None or parent.tag != "include" or not parent.get("content")
            or not re.search(r"[A-Za-z]", text)):
        return _NEXT
    addon = INFOS.addon
    file_name = hover.view.file_name()
    resolver = getattr(addon, "resolve_param_role", None) if addon else None
    if not (addon and resolver and file_name):
        return _NEXT
    role = resolver(addon.xml_folder_of(file_name), parent.get("content"), element.get("name") or "")
    if not _is_condition_role(role):
        return _NEXT
    # whole body on the param name, a single item inside the body
    if re.search(r'\bname="[^"]*$', hover.line_text[:hover.cursor_offset]):
        cond = (element.text or "").strip()
    else:
        cond = _operand_clause(hover.line_text, hover.cursor_offset)
    verdict = evaluate_condition(hover.view, cond) if cond else None
    return verdict or _NEXT


def _visible_owner(element, row):
    """The element or its nearest ancestor that is a condition tag; None when neither is."""
    owner = element
    while owner is not None and owner.tag not in VISIBLE_TAGS:
        parent = owner.getparent()
        if parent is None or getattr(parent, "sourceline", 0) > (row + 1):
            return None
        owner = parent
    return owner


def _visible_tip(hover):
    """Verdict on a condition tag: the whole on its name, one item on an operand, else nothing."""
    owner = _visible_owner(hover.element, hover.row)
    if owner is None:
        return _NEXT
    line_text, cursor_offset = hover.line_text, hover.cursor_offset
    if _on_tag_name(line_text, cursor_offset):
        cond = "".join(owner.itertext()).strip()
    elif line_text[:cursor_offset].rfind("<") > line_text[:cursor_offset].rfind(">"):
        return None
    else:
        cond = _operand_clause(line_text, cursor_offset)
        if not cond:
            return None
    cond = re.sub(r"\s*\+\s*", " + ", cond.strip())
    return evaluate_condition(hover.view, cond, owner) or _NEXT


def _label_tip(hover):
    """Translations of the id in a label tag; nothing for a $PARAM."""
    element = hover.element
    if element is None or element.tag not in LABEL_TAGS:
        return _NEXT
    if "$PARAM[" in hover.selected:
        return None
    return INFOS.return_label(hover.selected) or _NEXT


def _selected_image_tip(hover):
    """Info on the image file the selection names."""
    if not hover.selected.endswith((".png", ".gif", ".jpg")):
        return _NEXT
    return INFOS.get_image_info(hover.selected) or _NEXT


def _group_ancestors_tip(hover):
    """Ancestor positions, on the opening tag name of a group or container control."""
    element = hover.element
    if (element is None or element.tag != "control" or "entity.name.tag" not in hover.scope_name
            or "</" in hover.selected):
        return _NEXT
    if element.get("type", "").lower() not in {"group", "grouplist", "list", "panel", "fixedlist", "wraplist"}:
        return _NEXT
    return INFOS.get_ancestor_info(element)


def _color_tip(hover):
    """Swatch for the color the selection names."""
    return INFOS.get_color_info_html(hover.selected.strip()) or _NEXT


def _skin_expressions(view):
    """`$EXP` definitions for the xml folder of the view's file."""
    addon = INFOS.addon
    file_name = view.file_name()
    if not addon or not file_name:
        return {}
    folder = addon.xml_folder_of(file_name)
    return (getattr(addon, "expression_map", None) or {}).get(folder, {})


def _enclosing_include(element):
    """Name of the include definition holding the element, or None outside one."""
    if element is None:
        return None
    return next((a.get("name") for a in element.iterancestors("include") if a.get("name")), None)


def evaluate_condition(view, condition, element=None):
    """Popup HTML with a condition's verdict and, for one item, Kodi's help; None if neither."""
    verdict = _condition_verdict(view, condition, _enclosing_include(element))
    help_text = _condition_help_text(_decode_entities(condition or ""))
    if not help_text:
        return verdict
    sentence, values = _help_parts(help_text)
    note = html.escape(sentence) + (f"<br>{html.escape(', '.join(values))}" if values else "")
    rule = '<div class="kdk-rule"></div>' if verdict else ""
    return f'{verdict or ""}{rule}<div class="kdk-sub">{note}</div>'


def _condition_verdict(view, condition, include=None):
    """Popup HTML giving a Kodi boolean condition's verdict, or None if there is none."""
    condition = _decode_entities(condition or "").strip()
    if not condition or not re.search(r"[A-Za-z]", condition):
        return None
    if include and "$PARAM[" in condition:
        return _call_verdicts(view, condition, include)

    # JSON-RPC never sees the skin's expressions; Kodi expands them at load
    flattened, unknown = flatten_expressions(condition, _skin_expressions(view))
    if unknown:
        return _verdict_html(STATE_INVALID, f"undefined expression {sorted(unknown)[0]}")

    expansion = flattened if flattened != condition else ""
    if len(flattened) > EXPANSION_LIMIT:
        return _verdict_html(STATE_OFFLINE, "expression too large to evaluate")

    problem = check_condition(flattened)
    if problem:
        return _verdict_html(*problem)

    if getattr(kodi, "_cooldown_until", 0) > time.time():
        return None
    result = kodi.request(method="XBMC.GetInfoBooleans",
                          params={"booleans": probe_booleans(flattened)})
    state = read_probe(result, flattened)

    body = _verdict_html(state)
    if expansion:
        body += '<div class="kdk-rule"></div><div class="kdk-sub">expands to</div>'
        body += mdpopups.syntax_highlight(
            view=view,
            src=_soft_wrap_source(expansion, POPUP_WRAP_COLUMN),
            language="text",
            allow_code_wrap=True,
        )
    return body


_PARAM_REF = re.compile(r"\$PARAM\[([^\]]+)\]")


def _call_verdicts(view, condition, include):
    """Verdict rows, one per way calls fill the $PARAM, up to a limit; None in request cooldown."""
    addon = INFOS.addon
    file_name = view.file_name()
    if addon is None or not file_name or getattr(addon, "include_usages", None) is None:
        return _verdict_html(STATE_NEEDS_CONTEXT, "unresolved $PARAM")
    contexts = CallContexts(addon, addon.xml_folder_of(file_name)).for_include(include)
    if not contexts:
        return _verdict_html(STATE_NEEDS_CONTEXT, f"nothing calls {include}")

    variants = _call_variants(condition, contexts)
    if not variants:
        return _verdict_html(STATE_NEEDS_CONTEXT, f"only runtime placeholders fill {include}'s params")

    expressions = _skin_expressions(view)
    rows = [_variant_row(filled, values, expressions)
            for filled, values in list(variants.items())[:CALL_VARIANT_LIMIT]]
    probes = [probe for state, _, flattened in rows if state is None
              for probe in probe_booleans(flattened)]
    result = None
    if probes:
        if getattr(kodi, "_cooldown_until", 0) > time.time():
            return None
        result = kodi.request(method="XBMC.GetInfoBooleans", params={"booleans": probes})
    body = "".join(_verdict_row(state or read_probe(result, flattened), values)
                   for state, values, flattened in rows)
    hidden = len(variants) - CALL_VARIANT_LIMIT
    if hidden > 0:
        body += f'<div class="kdk-sub">and {hidden} more ways the calls fill it</div>'
    return body


def _call_variants(condition, contexts):
    """Conditions the calls make, each with its params as text; none with runtime placeholders."""
    names = list(dict.fromkeys(_PARAM_REF.findall(condition)))
    variants = {}
    for context in contexts:
        filled = resolve_param_in_name(condition, context)
        if not is_runtime_placeholder(filled):
            values = ", ".join(f"{name}={_shortened(context.get(name, ''))}" for name in names)
            variants.setdefault(filled, values)
    return variants


def _variant_row(filled, values, expressions):
    """State, popup text and flattened condition of one variant; state None if Kodi must judge."""
    flattened, unknown = flatten_expressions(filled, expressions)
    if unknown:
        return STATE_INVALID, f"{values}: undefined expression {sorted(unknown)[0]}", flattened
    problem = check_condition(flattened)
    if problem:
        return problem[0], f"{values}: {problem[1]}", flattened
    if len(flattened) > EXPANSION_LIMIT:
        return STATE_OFFLINE, f"{values}: expression too large to evaluate", flattened
    return None, values, flattened


def _shortened(value, columns=40):
    """A param value cut to its share of a popup row, quoted when empty."""
    if not value:
        return '""'
    return value if len(value) <= columns else value[:columns - 3] + "..."


def _params_html(rows):
    """Captioned header naming each include param: its default, where it is forwarded, if unused."""
    lines = []
    for name, default, direct, forwards in rows:
        targets = [f"-> {target}.{param}" for target, param, _ in forwards]
        values = [v for v in [default, *(value for _, _, value in forwards)] if v is not None]
        unused = default is not None and not direct and not forwards
        fixed = len(" ".join([name, *targets] + ["(unused)"] * unused)) + 3 * len(values)
        columns = max(10, (POPUP_WRAP_COLUMN - fixed) // max(1, len(values)))
        parts = [f"<b>{html.escape(name)}</b>"]
        if default is not None:
            parts.append(f"= {html.escape(_shortened(default, columns))}")
        for (_, _, value), text in zip(forwards, targets):
            shown = "" if value is None else f" = {html.escape(_shortened(value, columns))}"
            parts.append(f"{html.escape(text)}{shown}")
        if unused:
            parts.append("(unused)")
        lines.append(" ".join(parts))
    return f'<div class="kdk-sub">params</div><div>{"<br>".join(lines)}</div>'


def _without_params(include):
    """Copy of the include without the <param> declarations the header lists."""
    stripped = deepcopy(include)
    for param in stripped.findall("param"):
        stripped.remove(param)
    return stripped


def _parsed_xml(text):
    """Root of the text when it opens with a tag and parses as XML, else None."""
    if not text.startswith("<"):
        return None
    try:
        return ET.fromstring(text, PARSER)
    except ET.XMLSyntaxError:
        return None


def _strip_stamps(root):
    """Strip the resolver's `_kdk_` attributes from every node of the tree."""
    for el in root.iter():
        for attr in [a for a in el.attrib if a.startswith("_kdk_")]:
            del el.attrib[attr]


def _verdict_row(state, detail):
    """Verdict pill with its detail on the same line."""
    style, label = _VERDICT_TEXT.get(state, ("kdk-offline", "UNKNOWN"))
    return (f'<div><span class="kdk-verdict {style}">{label}</span> '
            f'<span class="kdk-sub">{html.escape(detail)}</span></div>')


_WRAP_BREAK_CHARS = ",|+"


_HELP_TAG = re.compile(r"</?(?:b|c|i|em|strong|code)>")
_HELP_VALUE = re.compile(r"\s*-\s*<b>([^<]+)</b>")


def _help_parts(text):
    """Split Kodi's help into its plain sentence and the values it lists, if any."""
    text = text or ""
    values = _HELP_VALUE.findall(text)
    return " ".join(_HELP_TAG.sub("", _HELP_VALUE.sub("", text)).split()), values


def _help_details(text):
    """Kodi's help text for a completion's details line, listed values last, HTML-escaped."""
    sentence, values = _help_parts(text)
    return html.escape(" ".join([sentence] + ([", ".join(values)] if values else [])))


_PARAM_GROUP = re.compile(r"\(([^()]*)\)")


def _info_stem(text):
    """The stem `Foo(50)` and `Foo(id)` share: the info lowercased, every argument emptied."""
    text = text.lower()
    while True:
        emptied = _PARAM_GROUP.sub("\0", text)
        if emptied == text:
            return text.replace("\0", "()")
        text = emptied


def _help_index(entries):
    """Help per lowercased code, and per stem where only one code has it."""
    stems = Counter(_info_stem(code) for code, _help in entries)
    exact = {code.lower(): help_text for code, help_text in entries}
    by_stem = {_info_stem(code): help_text for code, help_text in entries
               if stems[_info_stem(code)] == 1}
    return exact, by_stem


def _condition_help_text(condition):
    """Kodi's help for a condition that is one item, matched exactly, else by its stem."""
    item = condition.strip().lstrip("!").strip()
    depth = 0
    for char in item:
        depth += (char in "([") - (char in ")]")
        if char in "+|" and depth == 0:
            return None
    if not item or item.startswith("["):
        return None
    exact, by_stem = _kodi_derived(INFOS.conditions, "help", _help_index)
    return exact.get(item.lower()) or by_stem.get(_info_stem(item))


_TAG_TYPE_HINTS = {
    "visible": "condition", "enable": "condition",
    "include": "include", "font": "font",
    "colordiffuse": "color", "textcolor": "color",
    "focusedcolor": "color", "disabledcolor": "color",
    "shadowcolor": "color", "selectedcolor": "color",
    "invalidcolor": "color", "hitrectcolor": "color",
    "texture": "path", "texturefocus": "path",
    "texturenofocus": "path", "bordertexture": "path",
    "imagepath": "path",
    "onclick": "builtin", "onfocus": "builtin",
    "onunfocus": "builtin", "onback": "builtin",
    "onup": "builtin", "ondown": "builtin",
    "onleft": "builtin", "onright": "builtin",
    "onnext": "builtin", "onprev": "builtin",
    "oninfo": "builtin", "altclick": "builtin",
    "ontextchange": "builtin",
    "onload": "builtin", "onunload": "builtin",
}


def _control_type(element):
    """Lowercased type of the nearest typed <control> at or above the element, else None."""
    while element is not None:
        if element.tag == "control" and "type" in element.attrib:
            return element.attrib["type"].lower()
        element = element.getparent()
    return None


def _template_attr_type(control_type, tag, attr_name):
    """Value type the control's template gives the tag's attribute, or None."""
    tag_attribs = INFOS.template_attribs.get(control_type, {}).get(tag, {})
    return tag_attribs.get(attr_name) if isinstance(tag_attribs, dict) else None


def _tag_value_type(control_type, tag):
    """Value type of the tag's text: the control template's, else a hint by tag name; else None."""
    value_type = INFOS.template_values.get(control_type, {}).get(tag) if control_type and tag else None
    return value_type or _TAG_TYPE_HINTS.get((tag or "").lower())


def _attr_hint(attr_name, line_text):
    """Value type of any condition attribute, or of an animation's effect or type; else None."""
    if attr_name == "condition":
        return "condition"
    if attr_name in ("effect", "type"):
        tag_on_line = re.search(r'<(\w+)', line_text)
        if tag_on_line and tag_on_line.group(1) == "animation":
            return "effect"
    return None


def _named_completions(nodes, annotation):
    """Completion per distinct non-empty name in the nodes, first one kept, annotated per node."""
    items, seen = [], set()
    for node in nodes:
        name = node.get("name")
        if name and name not in seen:
            seen.add(name)
            items.append([f"{name}\t{annotation(node)}", name])
    return items


def _value_completions(text_before):
    """Values Kodi's help lists for the condition whose parentheses the caret sits in."""
    call = re.search(r"([\w.]+)\(\w*$", text_before)
    if not call:
        return []
    _exact, by_stem = _kodi_derived(INFOS.conditions, "help", _help_index)
    _sentence, values = _help_parts(by_stem.get(call.group(1).lower() + "()"))
    return [sublime.CompletionItem(value, annotation="value") for value in values]


def _snippet_escape(text):
    """Escape the characters a Sublime snippet reads as markup."""
    return text.replace("\\", "\\\\").replace("$", "\\$").replace("}", "\\}")


def _completion_snippets(codes):
    """Snippet per code with a field for each parameter, skipping groups another code varies."""
    stems = Counter(code[:a] + "()" + code[b:] for code in codes
                    for a, b in (m.span() for m in _PARAM_GROUP.finditer(code)))
    snippets = []
    for code in codes:
        parts, last, field = [], 0, 0
        for match in _PARAM_GROUP.finditer(code):
            a, b = match.span()
            names = split_top_level_commas(match.group(1))
            if not names or stems[code[:a] + "()" + code[b:]] > 1:
                continue
            fields = []
            for name in names:
                field += 1
                fields.append(f"${{{field}:{_snippet_escape(name)}}}")
            parts += [_snippet_escape(code[last:a + 1]), ",".join(fields)]
            last = b - 1
        snippets.append("".join(parts) + _snippet_escape(code[last:]))
    return snippets


def _completion_items(entries, annotation):
    """Completion items for Kodi's conditions or builtins, with Kodi's help as details."""
    snippets = _completion_snippets([code for code, _help in entries])
    return [sublime.CompletionItem.snippet_completion(
        code, snippet, annotation=annotation, details=_help_details(help_text))
        for (code, help_text), snippet in zip(entries, snippets)]


_derived = {}


def _kodi_derived(entries, key, build):
    """Value built from one of Kodi's loaded lists, rebuilt once a reload replaces that list."""
    cached = _derived.get(key)
    if cached is None or cached[0] is not entries:
        cached = _derived[key] = (entries, build(entries))
    return cached[1]


def _soft_wrap_source(text, max_col):
    """Hard-wrap long lines at `,`, `|` or `+`, giving minihtml break points."""
    if max_col <= 0:
        return text
    out = []
    for line in text.splitlines():
        if len(line) <= max_col:
            out.append(line)
            continue
        m = re.match(r"^[\t ]*", line)
        indent = m.group(0) if m else ""
        cont = indent + "    "
        floor = len(indent) + 1  # don't break inside leading whitespace

        remaining = line
        while len(remaining) > max_col:
            cut = -1
            search_to = min(max_col, len(remaining) - 1)
            for i in range(search_to, floor - 1, -1):
                if remaining[i] in _WRAP_BREAK_CHARS:
                    cut = i + 1
                    break
            if cut < 0:
                break
            out.append(remaining[:cut])
            remaining = cont + remaining[cut:].lstrip()
            floor = len(cont) + 1
        out.append(remaining)
    return "\n".join(out)


def _setup_logging_once():
    """Install one root StreamHandler; safe to call after plugin reloads."""
    root = logging.getLogger()
    if not any(isinstance(h, logging.StreamHandler) for h in root.handlers):
        h = logging.StreamHandler()
        h.setFormatter(
            logging.Formatter(
                "%(asctime)s %(levelname)s %(name)s: %(message)s",
                "%H:%M:%S",
            )
        )
        root.addHandler(h)
    # WARNING is the root logger's default and counts as unset
    if root.level in (logging.NOTSET, logging.WARNING):
        root.setLevel(logging.INFO)

    from .libs.sublime.logging import DialogHandler
    pkg = logging.getLogger("KodiDevKit")
    pkg.propagate = True
    pkg.handlers.clear()
    pkg.addHandler(DialogHandler())


_setup_logging_once()

logger = logging.getLogger("KodiDevKit.kodidevkit")


def _apply_debug_level(settings):
    """Point debug_mode at the engine loggers, which are __name__-based under this package."""
    level = logging.DEBUG if bool(settings.get("debug_mode", False)) else logging.INFO
    logging.getLogger(f"{__package__}.libs" if __package__ else "libs").setLevel(level)


def _on_settings_changed():
    """Reload the settings into the plugin, its debug level, the Kodi client and its labels."""
    s = sublime.load_settings(SETTINGS_FILE)
    KodiDevKit.settings = s

    try:
        _apply_debug_level(s)
    except Exception:
        pass

    try:
        from .libs.kodi.jsonrpc import KodiJsonrpc
        kodi_client = INFOS.kodi
        if kodi_client:
            kodi_client.load_settings(s, force=True)
        else:
            INFOS.kodi = KodiJsonrpc(s)
            INFOS.kodi.load_settings(s, force=True)
        kodi.update_labels()
    except Exception:
        pass

    logger.info("settings reloaded from %s", SETTINGS_FILE)



def _show_fatal_xml_phantom():
    """If init_addon hit a broken XML file, open it and show an error phantom."""
    fatal = getattr(INFOS, "_fatal_xml_error", None)
    if not fatal:
        return
    from .libs.utils.xml import parse_error_issue
    issues = [parse_error_issue(fatal)]
    line_num = issues[0]["line"]

    def _open_and_show():
        window = sublime.active_window()
        if not window:
            return
        view = window.open_file(f"{fatal}:{line_num}", sublime.ENCODED_POSITION)

        def _when_loaded():
            if view.is_loading():
                sublime.set_timeout(_when_loaded, 50)
                return
            KodiDevKit._clear_phantoms(view)
            KodiDevKit._show_validation_phantoms(view, issues)
            point = view.text_point(max(0, line_num - 1), 0)
            view.show_at_center(point)

        _when_loaded()

    sublime.set_timeout(_open_and_show, 0)


def plugin_unloaded():
    """Sublime exit point: stop the report server."""
    import sys
    server = sys.modules.get(f"{__package__}.libs.reporting.server")
    if server:
        server.stop_server()


def plugin_loaded():
    """Sublime entry point: load settings and Kodi's labels, wire reload hooks, sync the project."""
    import sublime

    settings = sublime.load_settings('kodidevkit.sublime-settings')

    # applied now too, or a restart with debug_mode already set logs nothing extra
    try:
        _apply_debug_level(settings)
    except Exception:
        pass

    if settings.get("enable_file_logging", False):
        try:
            from .libs.sublime import logging as sublimelogger
            log_path = sublimelogger.enable_file_logging()
            print(f"[KodiDevKit] File logging enabled: {log_path}")
        except Exception as e:
            print(f"[KodiDevKit] Failed to enable file logging: {e}")

    try:
        KodiDevKit.settings = settings
    except Exception:
        pass

    try:
        settings.add_on_change('kdk_settings_reload', _on_settings_changed)
    except Exception:
        pass
    kodi.update_labels()

    try:
        _sync_project(sublime.active_window())
    except Exception:
        pass


def _in_addon(filename):
    """True when the file sits inside the loaded addon's folder."""
    path = getattr(INFOS.addon, "path", None)
    if not path or not filename:
        return False
    root = os.path.normcase(os.path.abspath(path))
    try:
        return os.path.commonpath([root, os.path.normcase(os.path.abspath(filename))]) == root
    except ValueError:
        return False


def _is_addon_settings(filename, path, folder):
    """True for an add-on's resources/settings.xml, which has its own schema, not a skin's."""
    return (
        filename.lower() == "settings.xml"
        and ("resources" in path.replace("\\", "/").lower().split("/"))
        and folder.lower() not in ["1080i", "720p", "16x9"]
    )


_disk_states = {}


def _disk_state(addon):
    """Modified time and size of each xml and po file the add-on's caches read, by path."""
    roots = [os.path.join(addon.path, folder) for folder in addon.xml_folders]
    roots += [os.path.join(addon.path, "colors"), addon.lang_path]
    paths = [addon.xml_file]
    for root in roots:
        for dirpath, _dirnames, filenames in os.walk(root):
            paths += [os.path.join(dirpath, name) for name in filenames
                      if name.lower().endswith((".xml", ".po"))]
    state = {}
    for path in paths:
        try:
            stat = os.stat(path)
        except OSError:
            continue
        state[path] = (stat.st_mtime_ns, stat.st_size)
    return state


def _remember_disk_state():
    """Remember the modified time and size of the loaded add-on's files, for later comparison."""
    addon = INFOS.addon
    if addon:
        _disk_states[addon.path] = _disk_state(addon)


def _pick_up_disk_changes():
    """Pick up files changed outside the editor since the last look, reloading what they affect."""
    addon = INFOS.addon
    if not addon:
        return
    state = _disk_state(addon)
    old = _disk_states.get(addon.path)
    _disk_states[addon.path] = state
    if old is None or old == state:
        return
    changed = sorted(p for p in state.keys() | old.keys() if state.get(p) != old.get(p))
    logger.info("reloading %d file(s) changed outside the editor", len(changed))
    if addon.xml_file in changed:
        INFOS.init_addon(addon.path)
        _remember_disk_state()
        return
    addon.update_xml_files()
    addon.reload(*[p for p in changed if p.lower().endswith(".xml")])
    if any(p.lower().endswith(".po") for p in changed):
        addon.update_labels()


def _sync_project(window):
    """Sync the addon to the window's folder, opening broken XML, and set the client log level."""
    if window is None:
        return
    project_folder = window.extract_variables().get("folder")
    if not project_folder:
        return
    addon = INFOS.addon
    if not addon or getattr(addon, "path", None) != project_folder:
        logger.info("project change detected: %s", project_folder)
        init_start = time.time()
        INFOS.load_settings(KodiDevKit.settings)
        INFOS.init_addon(project_folder)
        _remember_disk_state()
        _show_fatal_xml_phantom()
        init_elapsed = time.time() - init_start
        if init_elapsed > 1.0:
            logger.warning("init_addon SLOW: %.3fs project=%s", init_elapsed, project_folder)
    try:
        from .libs.kodi.jsonrpc import KodiJsonrpc
        KodiJsonrpc(KodiDevKit.settings).load_settings(KodiDevKit.settings, force=True)
    except Exception:
        pass


class KodiDevKit(sublime_plugin.EventListener):
    """Event listener behind the plugin: hovers, completions, phantoms and the on-save checks."""
    settings: "sublime.Settings | dict" = {}
    _phantom_sets = {}
    _validation_issues = {}
    _media_cache = {}
    _media_cache_timestamp = {}

    def __init__(self):
        super().__init__()
        self._modified_files = set()
        self._last_phantom_cleanup = 0

        self.timer = None
        self._prev_selections = {}

        self.root = None
        self.tree = None
        self._nodes = []
        self._node_lines = []

    def _index_nodes(self):
        """Build sorted parallel lists of elements and their source lines."""
        self._nodes = []
        self._node_lines = []
        if not self.tree:
            return
        for n in self.tree.iter():
            sl = getattr(n, "sourceline", None)
            if sl:
                self._nodes.append(n)
                self._node_lines.append(sl)

    def _element_at_row(self, row_one_based: int):
        """The element starting last on or before the row, rows counted from one."""
        if not self._node_lines:
            return None
        idx = bisect_right(self._node_lines, row_one_based) - 1
        if idx < 0:
            return None
        return self._nodes[idx]

    @staticmethod
    def _issue_in_file(issue: dict, file_path: str) -> bool:
        """True when the issue's call site is in the file, or it has none."""
        call_file = issue.get("call_file")
        if not call_file:
            return True
        return os.path.normpath(call_file) == os.path.normpath(file_path)

    @staticmethod
    def _clear_phantoms(view):
        """Clear validation phantoms and data from a view."""
        view_id = view.id()
        if view_id in KodiDevKit._phantom_sets:
            KodiDevKit._phantom_sets[view_id].update([])
            del KodiDevKit._phantom_sets[view_id]

        KodiDevKit._validation_issues.pop(view_id, None)


    @staticmethod
    def _show_validation_phantoms(view, issues):
        """Show validation issues as inline phantoms, grouped by source line."""
        if not issues:
            return

        view_id = view.id()

        sorted_issues = sorted(issues, key=lambda x: x.get("line", 1))
        total_issues = len(sorted_issues)

        issues_by_line = {}
        for issue in sorted_issues:
            line = issue.get("line", 1)
            if line not in issues_by_line:
                issues_by_line[line] = []
            issues_by_line[line].append(issue)

        sorted_lines = sorted(issues_by_line.keys())
        KodiDevKit._validation_issues[view_id] = sorted_lines

        if view_id not in KodiDevKit._phantom_sets:
            KodiDevKit._phantom_sets[view_id] = sublime.PhantomSet(view, "kodidevkit_validation")

        phantom_set = KodiDevKit._phantom_sets[view_id]
        phantoms = []

        total_lines = len(sorted_lines)

        severity_colors = {
            "error":   "--redish",
            "warning": "--orangish",
        }

        for line_idx, line_num in enumerate(sorted_lines):
            line_issues = issues_by_line[line_num]

            line = max(0, line_num - 1)
            point = view.text_point(line, 0)
            region = sublime.Region(point, point)

            severity_rank = {"error": 0, "warning": 1}
            worst = min(
                (issue.get("severity", "warning") for issue in line_issues),
                key=lambda s: severity_rank.get(s, 1)
            )
            border_color = severity_colors.get(worst, "--orangish")

            issue_items = []
            for issue in line_issues:
                msg = html.escape(issue.get("message", "Unknown issue"))
                issue_type = html.escape(issue.get("type", ""))
                sev = issue.get("severity", "warning")
                sev_color = severity_colors.get(sev, "--orangish")
                badge = f'<span class="sev-badge" style="color: var({sev_color});">[{sev}]</span> '
                source = ""
                if issue.get("include_file") and issue.get("include_line"):
                    target = f"{issue['include_file']}:{issue['include_line']}"
                    name = html.escape(f"{os.path.basename(issue['include_file'])}:{issue['include_line']}")
                    source = f' <a href="open:{quote(target)}">\u2192 {name}</a>'
                issue_items.append(f'<div class="issue-item">{badge}<span class="type">{issue_type}:</span> '
                                   f'{msg}{source}</div>')

            current_position = line_idx + 1
            nav_links = f'<a href="hide">✕ Dismiss</a> | <a href="next">Next Issue \u2192 ({current_position}/{total_lines} lines, {total_issues} total)</a>'

            html_content = f"""
                <body id="kodidevkit-phantom">
                    <style>
                        #kodidevkit-phantom {{
                            background-color: color(var({border_color}) alpha(0.15));
                            border-left: 3px solid var({border_color});
                            padding: 0.4rem 0.6rem;
                            margin: 0.2rem 0;
                        }}
                        #kodidevkit-phantom .issues {{
                            max-height: 20rem;
                            overflow-y: auto;
                        }}
                        #kodidevkit-phantom .issue-item {{
                            margin: 0.2rem 0;
                            font-size: 0.9rem;
                        }}
                        #kodidevkit-phantom .type {{
                            color: var({border_color});
                            font-weight: bold;
                        }}
                        #kodidevkit-phantom .sev-badge {{
                            font-size: 0.8rem;
                            font-weight: bold;
                        }}
                        #kodidevkit-phantom a {{
                            color: var(--bluish);
                            text-decoration: none;
                        }}
                        #kodidevkit-phantom a:hover {{
                            text-decoration: underline;
                        }}
                    </style>
                    <div class="issues">
                        {''.join(issue_items)}
                        <div style="margin-top: 0.3rem;">{nav_links}</div>
                    </div>
                </body>
            """

            phantom = sublime.Phantom(
                region,
                html_content,
                sublime.LAYOUT_BELOW,
                on_navigate=lambda href, v=view: KodiDevKit._on_phantom_navigate(href, v)
            )
            phantoms.append(phantom)

        phantom_set.update(phantoms)


    @staticmethod
    def _on_phantom_navigate(href, view):
        """Phantom link handler: dismiss, open the include line, or jump to the next issue."""
        view_id = view.id()

        if href == "hide":
            KodiDevKit._clear_phantoms(view)
        elif href.startswith("open:"):
            window = view.window()
            if window:
                window.open_file(unquote(href[len("open:"):]), sublime.ENCODED_POSITION)
        elif href == "next":
            if view_id not in KodiDevKit._validation_issues:
                return

            sorted_lines = KodiDevKit._validation_issues[view_id]
            if not sorted_lines:
                return

            visible = view.visible_region()
            visible_end_row = view.rowcol(visible.end())[0] + 1

            next_idx = None
            for i, line in enumerate(sorted_lines):
                if line > visible_end_row:
                    next_idx = i
                    break

            if next_idx is None:
                next_idx = 0

            next_line = sorted_lines[next_idx]
            next_line_idx = max(0, next_line - 1)
            point = view.text_point(next_line_idx, 0)
            view.show_at_center(point)

    @staticmethod
    def _get_media_completions(media_path):
        """Get the media files as completions, cached per media folder for 30 seconds."""
        if not media_path or not os.path.exists(media_path):
            return []

        cache_key = media_path
        current_time = time.time()
        cache_ttl = 30

        if cache_key in KodiDevKit._media_cache:
            cache_age = current_time - KodiDevKit._media_cache_timestamp.get(cache_key, 0)
            if cache_age < cache_ttl:
                return KodiDevKit._media_cache[cache_key]

        logger.debug(f"Rebuilding media cache for {media_path}")
        start_time = time.time()
        media_completions = []

        try:
            for dirpath, _, files in os.walk(media_path):
                rel_dir = os.path.relpath(dirpath, media_path)
                for fname in files:
                    rel_file = os.path.join(rel_dir, fname).lstrip("./").lstrip("\\")
                    rel_file = rel_file.replace("\\", "/")
                    media_completions.append([rel_file, rel_file])
        except Exception as e:
            logger.error(f"Error walking media path {media_path}: {e}")
            return []

        elapsed = time.time() - start_time
        logger.debug(f"Media cache rebuilt: {len(media_completions)} files in {elapsed:.3f}s")

        KodiDevKit._media_cache[cache_key] = media_completions
        KodiDevKit._media_cache_timestamp[cache_key] = current_time

        return media_completions

    @staticmethod
    def _tag_from_buffer(line_text, view, point):
        """Tag name of the nearest line at or above the caret that opens a tag, from the buffer."""
        row, _ = view.rowcol(point)
        m = re.match(r'\s*<(\w+)[\s>]', line_text)
        if m:
            return m.group(1)
        for i in range(row - 1, max(row - 20, -1), -1):
            prev_line = view.substr(view.line(view.text_point(i, 0)))
            m = re.match(r'\s*<(\w+)[\s>]', prev_line)
            if m:
                return m.group(1)
        return None

    def _get_completion_context(self, view, point):
        """Get the completion kind (tag value, attribute value or tag name) and its type."""
        row, col = view.rowcol(point)
        line_text = view.substr(view.line(point))
        text_before = line_text[:col]
        node = self._element_at_row(row + 1)
        ctrl_type = _control_type(node)

        attr_match = re.search(r'(\w+)="([^"]*?)$', text_before)
        if attr_match:
            attr_name = attr_match.group(1)
            attr_type = None
            if ctrl_type and node is not None:
                tag_key = self._tag_from_buffer(line_text, view, point) or node.tag
                attr_type = _template_attr_type(ctrl_type, tag_key, attr_name)
            return "attr_value", attr_type or _attr_hint(attr_name, line_text)

        if re.search(r'<\w*$', text_before) and ">" not in text_before.split("<")[-1]:
            return "tag_name", ctrl_type

        buf_tag = self._tag_from_buffer(line_text, view, point)
        value_type = _tag_value_type(ctrl_type, buf_tag or (node.tag if node is not None else None))
        return ("tag_value", value_type) if value_type else (None, None)

    def _completions_for_type(self, value_type, addon, folder):
        """Build completions for a value type from Kodi's lists and the skin's own files."""
        from .libs.validation.constants import ALLOWED_VALUES

        if value_type in ALLOWED_VALUES:
            return [[f"{val}\t{value_type}", val] for val in sorted(ALLOWED_VALUES[value_type])]
        if value_type == "effect":
            return [[f"{val}\teffect", val] for val in ["fade", "slide", "rotate", "rotatex", "rotatey", "zoom"]]
        if value_type == "controltype":
            return [[f"{ct}\tcontrol", ct] for ct in sorted(INFOS.template_attribs.keys())]
        if value_type == "color":
            return _named_completions(INFOS.get_colors(), lambda node: node.get("content", "color"))
        if value_type == "font":
            return _named_completions(addon.fonts[folder], lambda _: "font") if folder in addon.fonts else []
        if value_type == "include":
            inc_map = getattr(addon, "include_map", {}).get(folder, {})
            return [[f"{nm}\tinclude", nm] for nm in sorted(inc_map.keys())]
        if value_type in ("path", "texture"):
            return self._get_media_completions(addon.media_path)
        if value_type in ("condition", "builtin"):
            entries = getattr(INFOS, value_type + "s", [])
            return _kodi_derived(entries, value_type, lambda e: _completion_items(e, value_type))
        return []

    def on_query_completions(self, view, prefix, locations):
        """Completions for the caret's place in one of the loaded addon's XML files."""
        start = time.time()
        addon = INFOS.addon
        if not addon:
            return []

        filename = view.file_name()
        if not filename or not _in_addon(filename):
            return []

        scope_name = view.scope_name(locations[0])
        if "text.xml.kodi" not in scope_name:
            return []

        folder = addon.xml_folder_of(filename)

        ctx_type, detail = self._get_completion_context(view, locations[0])

        if ctx_type and detail:
            if detail == "condition":
                line_start = view.line(locations[0]).begin()
                values = _value_completions(view.substr(sublime.Region(line_start, locations[0])))
                if values:
                    return (values, sublime.INHIBIT_WORD_COMPLETIONS
                            | sublime.INHIBIT_EXPLICIT_COMPLETIONS)
            items = self._completions_for_type(detail, addon, folder)
            if items:
                elapsed = time.time() - start
                if elapsed > 0.2:
                    logger.warning("on_query_completions SLOW: %.3fs count=%d ctx=%s", elapsed, len(items), detail)
                flags = getattr(sublime, "INHIBIT_WORD_COMPLETIONS", 8)
                return (items, flags)

        return []

    def on_selection_modified_async(self, view):
        """Schedule the tooltip for a moved caret in the add-on's files, after the set delay."""
        addon = INFOS.addon
        if not addon:
            return
        if not _in_addon(view.file_name()):
            return
        sels = view.sel()
        if len(sels) != 1:
            return

        # the selection can change between the length check and the read
        try:
            region = sels[0]
        except IndexError:
            return

        if region.a != region.b:
            return

        view_id = view.id()
        prev = self._prev_selections.get(view_id)
        if prev is not None and region.a == prev.a and region.b == prev.b:
            return
        self._prev_selections[view_id] = region

        delay_ms = self.settings.get("tooltip_delay", 200)
        try:
            delay = int(delay_ms) / 1000.0
        except (TypeError, ValueError):
            delay = 0.2

        if self.timer is not None:
            try:
                if hasattr(self.timer, "cancel"):
                    self.timer.cancel()
                if hasattr(self.timer, "join") and self.timer.is_alive():
                    self.timer.join(timeout=0.05)
            except Exception as e:
                logger.debug("Timer cleanup: %s", e)
            finally:
                self.timer = None

        t = Timer(delay, self.show_tooltip, (view,))
        try:
            t.daemon = True
        except Exception:
            pass
        t.start()
        self.timer = t

    def get_tooltip(self, view):
        """Get the tooltip body for the cursor's current context, None when nothing applies."""
        sels = view.sel()
        if not sels:
            return None

        region = sels[0]
        scope_name = view.scope_name(region.b)
        if "source.python" in scope_name:
            line = view.line(region)
            col = region.b - line.begin()
            return INFOS.python_label_tooltip(view.substr(line), col, view.file_name() or "") or None
        if "text.xml.kodi" not in scope_name:
            return None
        if "comment" in scope_name and not _CODE_IN_COMMENT.search(view.substr(view.extract_scope(region.b))):
            return None

        hover = self._hover_at(view, region, scope_name)
        steps = (_window_name_tip, self._variable_tip, self._map_tip, _info_tip, _localize_tip, _addon_tip,
                 _condition_name_tip, _condition_item_tip, self._quoted_value_tip, self._reference_tip,
                 _param_tip, _visible_tip, _label_tip, _selected_image_tip, _group_ancestors_tip, _color_tip,
                 self._bare_name_tip)
        for step in steps:
            tip = step(hover)
            if tip is not _NEXT:
                return tip
        return None

    def _hover_at(self, view, region, scope_name):
        """What the hover steps read about the caret in the view."""
        flags = sublime.CLASS_WORD_START | sublime.CLASS_WORD_END
        line = view.line(region)
        line_text = view.substr(line)
        cursor_offset = region.begin() - line.begin()
        word_region = view.expand_by_class(region, flags, '$],')
        word = view.substr(word_region)
        dollar_pos, token = self._caret_token(line_text, cursor_offset, word)
        info_type, info_id, addon_id = _block_parts(token)
        row, _ = view.rowcol(region.begin())
        return _Hover(
            view=view, region=region, scope_name=scope_name, line_text=line_text, cursor_offset=cursor_offset,
            row=row, word=word, word_start=word_region.begin() - line.begin(),
            selected=view.substr(view.expand_by_class(region, flags, '<>"[]')),
            scope_content=view.substr(view.extract_scope(region.b)), dollar_pos=dollar_pos, token=token,
            info_type=info_type, info_id=info_id, addon_id=addon_id,
            element=self._element_at_row(row + 1) if self.tree else None)

    def _caret_token(self, line_text, cursor_offset, word):
        """Last $ up to the caret and the $NAME[...] it opens around the caret, else the word."""
        dollar_pos = line_text.rfind("$", 0, cursor_offset + 1)
        if dollar_pos == -1:
            return dollar_pos, word
        open_bracket = line_text.find("[", dollar_pos)
        if open_bracket == -1 or open_bracket >= cursor_offset:
            return dollar_pos, word
        # block may hold nested [...]
        close_bracket = self.find_end_bracket(line_text, '[', ']', open_bracket + 1)
        if close_bracket <= cursor_offset:
            return dollar_pos, word
        return dollar_pos, line_text[dollar_pos:close_bracket + 1]

    def _variable_tip(self, hover):
        """Definition of the $VAR the caret is in."""
        if hover.info_type not in {"VAR", "ESCVAR"}:
            return _NEXT
        return self.get_formatted_include(hover.selected, hover.view, kinds=("variable",)) or _NEXT

    def _map_tip(self, hover):
        """Definition of the $MAP on its name, what it maps the live value to on its argument."""
        if hover.info_type not in {"MAP", "ESCMAP"}:
            return _NEXT
        args = hover.token.split("[", 1)[1].rsplit("]", 1)[0].split(",")
        map_name = args[0].strip()
        # Kodi splits the block on every comma
        arg_index = hover.line_text.count(",", hover.dollar_pos + hover.token.find("[") + 1, hover.cursor_offset)
        if arg_index == 0:
            return self.get_formatted_include(map_name, hover.view, kinds=("map",)) or _NEXT
        if arg_index == 1 and len(args) > 1:
            return self._map_lookup_preview(hover.view, map_name, args[1].strip()) or _NEXT
        return _NEXT

    def _quoted_value_tip(self, hover):
        """Tip for a quoted attribute value: the control type's default, a label id or an image."""
        if "string.quoted.double.xml" not in hover.scope_name:
            return _NEXT
        content = hover.scope_content[1:-1]
        element = hover.element
        if (element is not None and element.tag == "control"
                and content == (element.attrib.get("type") or "").strip() and _in_attribute(hover, "type")):
            default_content = self.get_formatted_default(content, hover.view)
            if default_content:
                return default_content
        if content.isdigit() and element is not None and any(k in element.attrib for k in ("fallback", "label")):
            label_id = INFOS.return_label(content)
            if label_id:
                return label_id
        if content.endswith((".png", ".jpg", ".gif")):
            return INFOS.get_image_info(content) or _NEXT
        return _NEXT

    def _reference_tip(self, hover):
        """Definition of the include or font the caret names, from the tree or else the buffer."""
        element = hover.element
        selected = hover.selected.strip()
        if element is not None and element.tag in ("include", "font"):
            kind, name = element.tag, _element_reference(element, selected)
        else:
            # read the live buffer, which works before the file is saved
            kind, name = _line_reference(hover.line_text)
            if name and selected not in name:
                name = None
        if not name:
            return _NEXT
        return self.get_formatted_include(name, hover.view, kinds=(kind,)) or _NEXT

    def _bare_name_tip(self, hover):
        """Definition of the constant, expression or variable a bare name names."""
        selected = hover.selected.strip()
        if not selected or not re.match(r"^[A-Za-z_][\w\-]*$", selected):
            return _NEXT
        addon = INFOS.addon
        file_name = hover.view.file_name()
        if not addon or not file_name:
            return _NEXT
        folder = addon.xml_folder_of(file_name)
        maps = (
            getattr(addon, "constant_map", {}),
            getattr(addon, "expression_map", {}),
            getattr(addon, "variable_map", {}),
        )
        if not any(selected in m.get(folder, {}) for m in maps):
            return _NEXT
        kinds = ("constant", "expression", "variable")
        return self.get_formatted_include(selected, hover.view, kinds=kinds) or _NEXT

    @staticmethod
    def _map_lookup_preview(view, map_name, infolabel):
        """The infolabel's live value, and what the map turns it into."""
        if not infolabel or getattr(kodi, '_cooldown_until', 0) > time.time():
            return None

        result = kodi.request(method="XBMC.GetInfoLabels", params={"labels": [infolabel]})
        if not result:
            return None
        _, value = result["result"].popitem()
        if not value:
            return None

        raw = str(value)
        addon = INFOS.addon
        file_name = view.file_name()
        lookup = getattr(addon, "lookup_skin_map", None) if addon else None
        if not addon or not lookup or not file_name:
            return raw

        folder = addon.xml_folder_of(file_name)
        mapped = lookup(folder, map_name, raw)
        return raw if mapped == raw else f"{raw} -> {mapped}"

    @staticmethod
    def find_end_bracket(text, opener, closer, start_pos=0):
        """Find the closer for an already-opened bracket, nested pairs skipped; -1 when none."""
        blocks = 1
        for i in range(start_pos, len(text)):
            if text[i] == opener:
                blocks += 1
            elif text[i] == closer:
                blocks -= 1
                if blocks == 0:
                    return i
        return -1

    @staticmethod
    def _popup_target(view):
        """The loaded addon and the view's resolution folder, or None."""
        addon = INFOS.addon
        if not addon:
            return None
        file_path = view.file_name()
        if not file_path:
            return None
        folder = addon.xml_folder_of(file_path)
        return (addon, folder) if folder else None

    @staticmethod
    def get_formatted_include(content, view, kinds=None):
        """Get a popup body showing the definition of that name, of any kind or only those given."""
        target = KodiDevKit._popup_target(view)
        if target is None:
            return None
        addon, folder = target

        return_node = getattr(addon, "return_node", None)
        if not return_node:
            return None

        node = return_node(content, folder=folder, kinds=kinds)
        if not node:
            return None

        include_params = getattr(addon, "include_params", None)
        rows = []
        if include_params and node.get("type") == "include" and KodiDevKit.settings.get("tooltip_include_params", True):
            rows = include_params(folder, node["name"])
        if not rows:
            return KodiDevKit._render_definition(node['content'], view, folder)
        source = KodiDevKit._render_definition(_without_params(node['content']), view, folder)
        return f'{_params_html(rows)}<div class="kdk-rule"></div>{source or ""}'

    @staticmethod
    def get_formatted_default(control_type, view):
        """Render the `<default type="X">` block a control of that type inherits."""
        target = KodiDevKit._popup_target(view)
        if target is None:
            return None
        addon, folder = target

        entry = getattr(addon, "default_map", {}).get(folder, {}).get(control_type)
        if not entry:
            return None

        return KodiDevKit._render_definition(entry[0], view, folder)

    @staticmethod
    def _render_definition(content_elem, view, folder):
        """Render a definition body resolved and syntax-highlighted, plain values verbatim."""
        # an element for includes, variables and defaults, XML text for fonts, else a value
        if hasattr(content_elem, 'tag'):
            root = content_elem
        else:
            text = content_elem.strip() if isinstance(content_elem, str) else ""
            if not text:
                return None
            root = _parsed_xml(text)
            if root is None:
                return mdpopups.syntax_highlight(
                    view=view,
                    src=text,
                    language="text",
                    allow_code_wrap=True,
                )

        root = INFOS.resolve_xml(root, folder=folder)
        _strip_stamps(root)

        node_content = ET.tostring(root, encoding="unicode", pretty_print=True)
        if not node_content:
            return None
        if len(node_content) >= 50000:
            return "include too big for preview"
        node_content = _soft_wrap_source(node_content, POPUP_WRAP_COLUMN)
        return mdpopups.syntax_highlight(
            view=view,
            src=node_content,
            language="xml",
            allow_code_wrap=True,
        )

    def _is_definition_name_here(self, view, tag_names=("include", "variable", "constant", "expression", "map")) -> bool:
        """True when the caret is inside an opening definition tag (`<include name="...">`)."""
        try:
            pt = view.sel()[0].begin()
        except Exception:
            return False

        line_region = view.line(pt)
        text = view.substr(line_region)
        text_lower = text.lower()

        for tag in tag_names:
            open_pat = f"<{tag}"
            if open_pat not in text_lower:
                continue

            offset = pt - line_region.begin()
            start = text_lower.rfind(open_pat, 0, offset + 1)
            if start == -1:
                continue
            end = text_lower.find(">", start)
            if end == -1:
                continue

            tag_text = text_lower[start:end]
            # body `$EXP[]` on the same line still needs the popup
            if "name=" in tag_text and start <= offset <= end:
                return True

        return False

    def show_tooltip(self, view):
        """Show the mdpopups tooltip for the cursor's current context, if any."""
        if view is None or not view.is_valid():
            return

        window = view.window()
        if window is None or not view.file_name():
            return

        # `expression` left out: its body is a boolean, and hovering the name evaluates it
        if self._is_definition_name_here(view, ("include", "variable", "constant")):
            return

        tooltip = self.get_tooltip(view)
        if not tooltip:
            return

        try:
            mw = self.settings.get("tooltip_width", 1000)
            mh = self.settings.get("tooltip_height", 400)
            sublime.set_timeout(
                lambda v=view, c=tooltip, w=mw, h=mh: (
                    v.settings().set("kodidevkit.popup_kind", "tooltip"),
                    mdpopups.show_popup(
                        view=v,
                        content=c,
                        css=POPUP_CSS,
                        flags=sublime.COOPERATE_WITH_AUTO_COMPLETE,
                        max_width=w,
                        max_height=h,
                        on_navigate=lambda href, vv=v: jump_to_label_declaration(vv, href),
                        on_hide=lambda vv=v: vv.settings().erase("kodidevkit.popup_kind"),
                    )
                ),
                0,
            )
        except Exception as exc:
            try:
                view.settings().erase("kodidevkit.popup_kind")
            except Exception:
                pass
            logger.exception("Failed to show tooltip: %s", exc)

    def _hide_tooltip_only(self, view):
        """Hide our popup without touching popups owned by other plugins."""
        if not view.is_popup_visible():
            return
        try:
            if view.settings().get("kodidevkit.popup_kind") == "tooltip":
                view.hide_popup()
                s = view.settings()
                if s.has("kodidevkit.popup_kind"):
                    s.erase("kodidevkit.popup_kind")
        except Exception:
            # a failed popup teardown must never break editing
            pass

    def on_modified(self, view):
        """Hide the tooltip and clear the view's phantoms once its text changes."""
        start = time.time()
        self._hide_tooltip_only(view)
        if view.id() in KodiDevKit._phantom_sets:
            self._clear_phantoms(view)
            view.erase_status("kodidevkit_validation")
        elapsed = time.time() - start
        if elapsed > 0.1:
            logger.warning("on_modified SLOW: %.3fs view_id=%s", elapsed, view.id())

    def on_selection_modified(self, view):
        """Hide the tooltip as soon as the caret moves."""
        start = time.time()
        self._hide_tooltip_only(view)
        elapsed = time.time() - start
        if elapsed > 0.1:
            logger.warning("on_selection_modified SLOW: %.3fs view_id=%s", elapsed, view.id())

    def on_close(self, view):
        """Forget the closing view's phantoms, issues, selection and popup state."""
        start = time.time()
        view_id = view.id()

        if view_id in KodiDevKit._phantom_sets:
            self._clear_phantoms(view)

        KodiDevKit._validation_issues.pop(view_id, None)

        self._prev_selections.pop(view_id, None)

        try:
            s = view.settings()
            if s.has("kodidevkit.popup_kind"):
                s.erase("kodidevkit.popup_kind")
        except Exception:
            pass

        elapsed = time.time() - start
        if elapsed > 0.1:
            logger.warning("on_close SLOW: %.3fs view_id=%s", elapsed, view_id)

    def _cleanup_orphaned_phantoms(self):
        """Drop phantom sets and stored issues for views that have closed."""
        current_time = time.time()
        if current_time - self._last_phantom_cleanup < 300:
            return

        self._last_phantom_cleanup = current_time
        valid_view_ids = {v.id() for w in sublime.windows() for v in w.views()}
        orphaned = set(KodiDevKit._phantom_sets.keys()) - valid_view_ids
        for view_id in orphaned:
            KodiDevKit._phantom_sets.pop(view_id, None)
            KodiDevKit._validation_issues.pop(view_id, None)
    

    def on_load_async(self, view):
        """Refresh the parse for a newly loaded file."""
        self.check_status()

    def on_load_project_async(self, window):
        """Load the project's folder as the add-on."""
        _sync_project(window)

    def on_query_context(self, view, key, operator, operand, match_all):
        """Answer the `kodidevkit_project` key binding context: a Kodi addon is loaded."""
        if key != "kodidevkit_project":
            return None
        loaded = bool(INFOS.addon)
        if operator == sublime.OP_EQUAL:
            return loaded == operand
        if operator == sublime.OP_NOT_EQUAL:
            return loaded != operand
        return None

    def on_new_window_async(self, window):
        """Load the new window's folder as the add-on."""
        _sync_project(window)

    def on_activated_async(self, view):
        """Reload outside edits, reparse the view and drop the phantoms of closed views."""
        _pick_up_disk_changes()
        self.check_status()
        self._cleanup_orphaned_phantoms()

    def on_deactivated_async(self, view):
        """Hide our tooltip and cancel any pending tooltip timer."""
        self._hide_tooltip_only(view)
        timer = getattr(self, "timer", None)
        if timer:
            try:
                timer.cancel()
            finally:
                self.timer = None

    def on_modified_async(self, view):
        """Track which xml files were edited so post-save knows what to reload."""
        addon = INFOS.addon
        if not addon or not addon.path:
            return

        fname = view.file_name()
        if not fname or not _in_addon(fname) or not fname.lower().endswith(".xml"):
            return

        self._modified_files.add(fname)

    def on_post_save_async(self, view):
        """On save: drop an image's media cache, reload po labels, reload and revalidate an xml."""
        save_start = time.time()

        addon = INFOS.addon
        if not addon:
            return None

        filename_full = view.file_name()
        if not filename_full or not _in_addon(filename_full):
            return None

        logger.debug("on_post_save_async START: file=%s", os.path.basename(filename_full))
        ext = os.path.splitext(filename_full)[1].lower()

        if ext in {'.png', '.jpg', '.jpeg', '.gif', '.webp'} and addon.media_path:
            self._drop_media_cache(addon, filename_full)

        if ext == ".xml":
            if not self._reload_saved_xml(view, addon, filename_full):
                return None
        elif ext == ".po":
            addon.update_labels()
            _remember_disk_state()

        save_duration = time.time() - save_start
        logger.debug("on_post_save_async COMPLETE: file=%s duration=%.3fs", os.path.basename(filename_full), save_duration)

        return None

    @staticmethod
    def _drop_media_cache(addon, path):
        """Drop the cached media completions when the saved image sits in the media folder."""
        try:
            if path.startswith(addon.media_path):
                cache_key = addon.media_path
                if cache_key in KodiDevKit._media_cache:
                    logger.debug(f"Media file saved, invalidating cache for {cache_key}")
                    del KodiDevKit._media_cache[cache_key]
                    del KodiDevKit._media_cache_timestamp[cache_key]
        except Exception as e:
            logger.debug(f"Error invalidating media cache: {e}")

    def _reload_saved_xml(self, view, addon, filename_full):
        """Reload xml and Kodi's skin if set, revalidate; False if unedited, broken or excluded."""
        if filename_full not in self._modified_files:
            return False
        self._modified_files.discard(filename_full)

        addon.update_xml_files()

        folder = addon.xml_folder_of(filename_full)
        filename = os.path.relpath(filename_full, os.path.join(addon.path, folder))

        addon.reload(filename_full)
        _remember_disk_state()

        self.root = get_root_from_file(filename_full)
        if self.root is None:
            issues = [parse_error_issue(filename_full)]
            sublime.set_timeout(lambda: self._show_parse_error(view, issues), 0)
            return False

        self.tree = ET.ElementTree(self.root)
        self._index_nodes()

        needs_reload = (
            folder == "colors"
            or (folder in addon.window_files and filename in addon.window_files[folder])
        )

        if self.settings.get("debug_mode", False):
            log = logging.getLogger("KodiDevKit.save")
            log.debug(
                "on_post_save: needs_reload=%s | auto_reload_skin=%s | auto_skin_check=%s | file=%s | view_id=%s",
                needs_reload,
                self.settings.get("auto_reload_skin", False),
                self.settings.get("auto_skin_check", True),
                (view.file_name() or "Untitled"),
                view.id(),
            )

        window = view.window()

        if needs_reload and window and self.settings.get("auto_reload_skin", False):
            window.run_command("kodidevkit_execute_builtin", {"builtin": "ReloadSkin()"})

        if not window or not self.settings.get("auto_skin_check", True):
            return True
        if _is_addon_settings(filename, filename_full, folder):
            return True
        return self._check_saved_file(view, addon, filename_full)

    def _show_parse_error(self, view, issues):
        """Show the parse error as a phantom and scroll to its line."""
        self._clear_phantoms(view)
        self._show_validation_phantoms(view, issues)
        line_num = issues[0]["line"]
        point = view.text_point(max(0, line_num - 1), 0)
        view.show_at_center(point)

    def _check_saved_file(self, view, addon, filename_full):
        """Check the saved file and show what it finds; False when the file is excluded."""
        all_issues = INFOS.check_file(filename_full)
        if all_issues is None:
            sublime.set_timeout(lambda: self._clear_phantoms(view), 0)
            return False
        issues = self._phantom_issues(all_issues, filename_full)
        sublime.set_timeout(lambda: self._show_check_result(view, addon, filename_full, issues), 0)
        return True

    def _phantom_issues(self, all_issues, filename_full):
        """Rows phantoms show: severe enough, unmuted, in the file, not a hidden include warning."""
        severity_rank = {"error": 0, "warning": 1}
        min_level = self.settings.get("phantom_severity_level", "warning")
        max_rank = severity_rank.get(min_level, 1)
        hide_include_warnings = self.settings.get("hide_include_warnings", True)
        return [
            i for i in all_issues
            if severity_rank.get(i.get("severity", "warning"), 1) <= max_rank
            and not i.get("muted")
            and self._issue_in_file(i, filename_full)
            and not (hide_include_warnings
                     and i.get("include_name")
                     and i.get("severity") != "error")
        ]

    def _show_check_result(self, view, addon, filename_full, issues):
        """Show the check's rows in place of the file's phantoms, or a popup when none."""
        self._clear_phantoms(view)

        try:
            rel = os.path.relpath(filename_full, addon.path) if addon.path else os.path.basename(filename_full)
        except Exception:
            rel = os.path.basename(filename_full)

        if issues:
            self._show_issues(view, issues, rel)
        else:
            self._show_no_issues(view, rel)

    def _show_issues(self, view, issues, rel):
        """Show the rows as phantoms, scroll to the first and count them in the status bar."""
        self._show_validation_phantoms(view, issues)
        first_line = min(issue.get("line", 1) for issue in issues)
        first_line_idx = max(0, first_line - 1)
        point = view.text_point(first_line_idx, 0)
        view.show_at_center(point)

        errors = sum(1 for i in issues if i.get("severity") == "error")
        warnings = len(issues) - errors
        parts = []
        if errors:
            parts.append(f"{errors}E")
        if warnings:
            parts.append(f"{warnings}W")
        breakdown = " ".join(parts) if parts else str(len(issues))
        sublime.status_message(f"⚠ {len(issues)} issue(s) in {rel} [{breakdown}]")

    @staticmethod
    def _show_no_issues(view, rel):
        """Show a popup saying the file has no issues, closing it after three seconds."""
        popup_html = f"""
            <body style="margin: 0; padding: 0.5rem 0.8rem;
                background-color: color(var(--greenish) alpha(0.1));
                border-left: 3px solid var(--greenish);">
                <div style="font-size: 1.1rem; color: var(--greenish);
                    font-weight: bold;">✓ No Issues Found</div>
                <div style="margin-top: 0.3rem; font-size: 0.9rem;
                    opacity: 0.9;">in {html.escape(rel)}</div>
            </body>
        """
        view.show_popup(
            popup_html,
            flags=sublime.HIDE_ON_MOUSE_MOVE_AWAY,
            location=-1,
            max_width=400
        )
        sublime.set_timeout(view.hide_popup, 3000)

    def check_status(self):
        """Check the active view: sync the project, reparse an add-on XML file, assign syntax."""
        start = time.time()
        window = sublime.active_window()
        if window is None:
            return
        _sync_project(window)
        view = window.active_view()
        if view is None:
            return

        self.filename = view.file_name()
        self.root = None
        self.tree = None
        if not self.filename:
            return

        ext = os.path.splitext(self.filename)[1].lower()

        if ext == ".xml":
            if _in_addon(self.filename):
                parse_start = time.time()
                self.root = get_root_from_file(self.filename)
                self.tree = ET.ElementTree(self.root)
                self._index_nodes()
                parse_elapsed = time.time() - parse_start
                if parse_elapsed > 0.5:
                    logger.warning("check_status XML parse SLOW: %.3fs file=%s", parse_elapsed, os.path.basename(self.filename))
                view.assign_syntax('Packages/KodiDevKit/KodiSkinXML.sublime-syntax')
        elif ext == ".po":
            view.assign_syntax('Packages/KodiDevKit/Gettext.sublime-syntax')
        elif ext == ".log":
            view.assign_syntax('Packages/KodiDevKit/KodiLog.sublime-syntax')

        total_elapsed = time.time() - start
        if total_elapsed > 1.0:
            logger.warning("check_status SLOW total: %.3fs file=%s", total_elapsed, self.filename)


