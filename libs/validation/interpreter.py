"""Checks element placement, values and conditions in a resolved skin tree."""

from __future__ import annotations

import itertools
import logging
import re

from .hierarchy import (
    WINDOW_CHILDREN,
    CONTROLS_CHILDREN,
    COORDINATES_CHILDREN,
    GROUP_TYPES,
    NEVER_FOCUSABLE,
    CONTAINER_TYPES,
    STANDARD_LAYOUT_TAGS,
    EPG_LAYOUT_TAGS,
    ALL_LAYOUT_TAGS,
    LAYOUT_CHILDREN,
    CONTENT_CHILDREN,
    INCLUDES_CHILDREN,
    FONTS_CHILDREN,
    FONTSET_CHILDREN,
    FONT_CHILDREN,
    VARIABLE_CHILDREN,
    MAP_CHILDREN,
)
from .constants import (
    SEVERITY_ERROR,
    SEVERITY_WARNING,
    SEVERITY_HINT,
    BRACKET_TAGS,
    CONTROL_ACTION_TAGS,
    WINDOW_ACTION_TAGS,
    CONDITION_TAGS,
    LITERAL_TAGS,
    NOOP_TAGS,
    LABEL_READ_TAGS,
    REPEATABLE_TAGS,
    is_read_once_copy,
    attribute_bool_problem,
    bracket_problem,
    enum_problem,
    viewtype_problem,
    ALLOWED_MULTI,
    ALLOWED_VALUES,
    INCLUDE_DEFINITION_TAGS,
    PARAM_TEXT,
)

from ..utils.expressions import (
    is_dynamic_expression as _is_dynamic,
    contains_dynamic_expression as _contains_dynamic,
    RUNTIME_PREFIXES,
    is_number as _is_number,
    expression_names,
    expression_references,
    extract_number_value,
    flatten_expressions,
    info_blocks,
    unclosed_label_block,
)
from ..skin.generated import Generated
from ..skin.include import SkinInclude
from ..utils.xml import check_brackets as _check_brackets
from ..utils.infobool import (
    STATE_INVALID,
    check_condition,
    is_known_info,
    static_value,
    miscounted_string_tests,
    unknown_info_arguments,
    unknown_infos,
)
from ..utils.colors import is_kodi_hex as _is_kodi_hex
from .skinmap import extract_map_args
from .urls import TYPED, UNTRACED, UrlValues

logger = logging.getLogger(__name__)



_LABEL_ENDING = {"$INFO", "$ESCINFO", "$VAR", "$ESCVAR", "$MAP", "$ESCMAP"}

_URL_TARGETS = {
    "xsp": ("this xsp filter", "empties the list",
            ("xml.xsp-typed-text", "xml.xsp-untraced", "xml.xsp-unencoded")),
    "plugin": ("this plugin URL", "reaches the add-on cut short",
               ("xml.plugin-typed-text", "xml.plugin-untraced", "xml.plugin-unencoded")),
}


def _window_controls(scope):
    """Every <control> below the scope that the window owns, leaving out item layouts."""
    for child in scope:
        if child.tag in ALL_LAYOUT_TAGS:
            continue
        if child.tag == "control":
            yield child
        yield from _window_controls(child)


def _can_focus(control) -> bool:
    """Whether any state of the control lets it take focus (CanFocus overrides in guilib)."""
    kind = (control.get("type") or "").lower()
    if kind in NEVER_FOCUSABLE:
        return False
    if kind in GROUP_TYPES:
        children = list(_window_controls(control))
        # an empty group is one Kodi or an addon fills at runtime
        return not children or any(_can_focus(c) for c in children)
    return True


def _same_value(a, b) -> bool:
    """Whether two elements have the same text and the same authored attributes."""
    def attrs(el):
        return {k: v for k, v in el.attrib.items() if not k.startswith("_kdk_")}
    return (a.text or "").strip() == (b.text or "").strip() and attrs(a) == attrs(b)


def _leaf_copies(control):
    """Leaf children Kodi reads once, grouped by tag in document order; posx and posy left out."""
    copies = {}
    for child in control:
        if not isinstance(child.tag, str) or len(child) or child.tag.lower() in REPEATABLE_TAGS:
            continue
        # without its own posx/posy the control gains the default's left/top family
        if child.tag not in ("posx", "posy"):
            copies.setdefault(child.tag, []).append(child)
    return copies


def _url_faults(node, urls: UrlValues):
    """Yield issue args per unsafe URL value in the element's authored text, once per target."""
    reported = set()
    for text in [node.text or ""] + [v for k, v in node.attrib.items() if not k.startswith("_kdk_")]:
        if "$" not in text:
            continue
        xsp = ((expression, keyword, kind, "xsp", None) for expression, keyword, kind in urls.xsp_faults(text))
        plugin = ((expression, keyword, kind, "plugin", variable)
                  for expression, keyword, kind, variable in urls.plugin_faults(text))
        for expression, keyword, kind, target, variable in itertools.chain(xsp, plugin):
            if (target, expression) not in reported:
                reported.add((target, expression))
                yield expression, keyword, kind, target, variable


def _unknown_info(name: str, names: dict) -> bool:
    """True when the name holds no macro and is an info Kodi does not know."""
    return bool(name) and "$" not in name and not is_known_info(name, names)


def _unknown_block_shows(prefix: str, action: bool) -> str:
    """What an $INFO[] block naming an unknown info shows in a label or an action."""
    if action:
        return "is empty when the action runs"
    return "shows only its prefix" if prefix else "shows nothing"


def _map_infos(text: str):
    """Yield the info name and the call as written per $MAP[] or $ESCMAP[] in the text."""
    for found in re.finditer(r"\$(?:ESC)?MAP\[", text):
        args = extract_map_args(text[found.start():]) or []
        yield (args[1].strip() if len(args) > 1 else ""), f"{found.group(0)}{','.join(args)}]"


def _name_problems(text: str, names: dict) -> list[tuple[str, str, str, str]]:
    """Severity, message, rule and subject per unknown info, miscounted test or unknown argument."""
    found = [(SEVERITY_ERROR, f"Kodi has no info '{operand}', it always reads false", "xml.unknown-info", operand)
             for operand in unknown_infos(text, names)]
    for operand, test, count in miscounted_string_tests(text, names):
        found.append((SEVERITY_ERROR, f"Kodi reads {test} only with two arguments; with {count} it has no "
                                      f"info and always reads false", "xml.unknown-info", operand))
    for test, arg in unknown_info_arguments(text, names):
        effect = ("always reads true" if test.lower().endswith(".isempty")
                  else "reads it as 0" if test.lower().startswith("integer.") else "reads it as empty text")
        found.append((SEVERITY_ERROR, f"Kodi has no info '{arg}', so {test} {effect}",
                      "xml.unknown-info-argument", arg))
    return found


# control children read by the loader itself rather than listed per type in controls.xml
STRUCTURAL_TAGS = frozenset({"control", "include", "content"}) | ALL_LAYOUT_TAGS | INCLUDE_DEFINITION_TAGS

# label parsing alone expands $LOCALIZE[] and $NUMBER[]
_LITERAL_PREFIXES = RUNTIME_PREFIXES + ("$localize[", "$number[")
# controls that read <info> as one name; the others read it as $INFO[name,prefix,postfix]
_SINGLE_INFO_CONTROLS = frozenset({"slider", "sliderex", "progress", "ranges"})


class XmlInterpreter:
    """Walker over a resolved tree with one walk per element level."""

    def __init__(
        self,
        template_attribs: dict | None = None,
        template_values: dict | None = None,
        file_path: str = "",
        color_labels: set | None = None,
        generated: Generated | None = None,
        constants: set | frozenset = frozenset(),
        info_names: dict | None = None,
        expressions: dict | None = None,
        settled_defaults: dict | None = None,
        urls: UrlValues | None = None,
        theme_colors: set | frozenset = frozenset(),
    ):
        self.template_attribs = template_attribs or {}
        self.template_values = template_values or {}
        self.file_path = file_path
        self.color_labels = color_labels or set()
        self.theme_colors = theme_colors
        self.generated = generated
        self.constants = constants
        self.info_names = info_names
        self.expressions = expressions or {}
        self._expression_texts = {name: entry[0] for name, entry in self.expressions.items()}
        self.settled_defaults = settled_defaults or {}
        self.urls = urls
        self._condition_cache: dict[str, list[tuple[str, str, str, str]]] = {}
        self.issues: list[dict] = []

    def interpret(self, root) -> list[dict]:
        """Interpret the tree from its root tag, returning the issues found."""
        if root is None:
            return []

        self.issues = []

        tag = root.tag
        if tag == "window":
            self._walk_window(root)
            self._validate_window_conditions(root)
        elif tag == "includes":
            self._walk_includes(root)
        elif tag == "fonts":
            self._walk_fonts(root)
        else:
            pass
        if self.urls and tag in ("window", "includes"):
            self._validate_url_values(root, self.urls)

        return self.issues

    def _walk_window(self, node):
        """Walk the children of <window> and check its defaultcontrols."""
        for child in node:
            tag = child.tag
            if tag == "controls":
                self._walk_controls(child)
            elif tag == "coordinates":
                self._walk_coordinates(child)
            elif tag == "include":
                # an unresolved include here is reported by the unexpanded pass
                pass
            elif tag in WINDOW_ACTION_TAGS:
                self._validate_label_infos(child, action=True)
            elif tag not in WINDOW_CHILDREN:
                self._add_issue(
                    child, SEVERITY_WARNING,
                    f"<{tag}> is not a valid child of <window>", rule="xml.invalid-tag",
                )
        self._check_default_control(node)
        for group in node.iter("control"):
            if (group.get("type") or "").lower() in GROUP_TYPES:
                self._check_default_control(group)

    def _check_default_control(self, scope):
        """Report a <defaultcontrol> whose every control with that id can never take focus."""
        default = scope.find("defaultcontrol")
        target = (default.text or "").strip() if default is not None else ""
        if not target.isdigit():
            return
        matches = [c for c in _window_controls(scope) if (c.get("id") or "").strip() == target]
        if matches and not any(_can_focus(c) for c in matches):
            kind = (matches[0].get("type") or "").lower()
            why = ("a group with no control that can take focus" if kind in GROUP_TYPES
                   else f"a {kind}, which can never take focus")
            self._add_issue(default, SEVERITY_ERROR, f"defaultcontrol {target} is {why}", rule="xml.unfocusable-default", subject=target)

    def _walk_controls(self, node):
        """Walk the children of <controls>."""
        for child in node:
            tag = child.tag
            if tag == "control":
                self._walk_control(child)
            elif tag == "include":
                pass
            elif tag not in CONTROLS_CHILDREN:
                self._add_issue(
                    child, SEVERITY_WARNING,
                    f"<{tag}> is not valid inside <controls> (only <control>)", rule="xml.invalid-tag",
                )

    def _walk_coordinates(self, node):
        """Walk the children of <coordinates>."""
        for child in node:
            if child.tag not in COORDINATES_CHILDREN:
                self._add_issue(
                    child, SEVERITY_WARNING,
                    f"<{child.tag}> is not valid inside <coordinates>", rule="xml.invalid-tag",
                )

    def _walk_control(self, node):
        """Walk a <control> as a group, container or plain control, by its type."""
        written = (node.attrib.get("type") or "").strip()
        control_type = written.lower()
        if written != control_type and "$" not in written:
            self._add_issue(node, SEVERITY_WARNING, f'type="{written}" should be lowercase; Kodi accepts it, '
                                                    f'but a <default> only matches the exact string', rule="xml.type-case", subject=written)

        if control_type in GROUP_TYPES:
            self._walk_group_control(node, control_type)
        elif control_type in CONTAINER_TYPES:
            self._walk_container(node, control_type)
        elif control_type:
            self._validate_control_children(node, control_type)
        # no type attribute: skip, the unexpanded pass reports an invalid type

    def _walk_group_control(self, node, control_type: str):
        """Walk a group control and the child controls the window loads with it."""
        self._validate_control_children(node, control_type)
        for child in node:
            if child.tag == "control":
                self._walk_control(child)

    def _walk_container(self, node, control_type: str):
        """Walk a container control and its layouts and static content."""
        self._validate_control_children(node, control_type)

        valid_layouts = EPG_LAYOUT_TAGS if control_type == "epggrid" else STANDARD_LAYOUT_TAGS

        for child in node:
            tag = child.tag
            if tag in ALL_LAYOUT_TAGS:
                if tag not in valid_layouts:
                    self._add_issue(
                        child, SEVERITY_WARNING,
                        f"<{tag}> is not valid for <control type=\"{control_type}\">", rule="xml.invalid-tag",
                    )
                else:
                    self._walk_layout(child)
            elif tag == "content":
                self._walk_content(child)


    def _walk_layout(self, node):
        """Walk the children of a layout."""
        for child in node:
            tag = child.tag
            if tag == "control":
                self._walk_control(child)
            elif tag == "include":
                pass
            elif tag not in LAYOUT_CHILDREN:
                self._add_issue(
                    child, SEVERITY_WARNING,
                    f"<{tag}> is not valid inside <{node.tag}> (only <control>)", rule="xml.invalid-tag",
                )

    def _walk_content(self, node):
        """Walk the children of a static <content> list."""
        for child in node:
            if child.tag not in CONTENT_CHILDREN:
                self._add_issue(
                    child, SEVERITY_WARNING,
                    f"<{child.tag}> is not valid inside <content> (only <item>)", rule="xml.invalid-tag",
                )
                continue
            for part in child:
                if part.tag in ("label", "label2", "thumb", "icon", "property"):
                    self._validate_label_infos(part)
                elif part.tag == "onclick":
                    self._validate_label_infos(part, action=True)

    def _validate_control_children(self, node, control_type: str):
        """Validate each child against the template; flag duplicates and copies of the default."""
        subnodes = self.template_attribs.get(control_type)
        if subnodes is None:
            return

        values = self.template_values.get(control_type, {})
        allowed_multi = ALLOWED_MULTI.get((node.tag.lower(), control_type), set())
        first_singletons = {}
        label = f"{node.tag} type={control_type}"
        for child in self._template_children(node, control_type, subnodes):
            tag_low = child.tag.lower()
            self._validate_typed_text(child, values.get(child.tag))
            self._validate_expression_text(child)
            if is_read_once_copy(child, allowed_multi):
                first = first_singletons.get(tag_low)
                if first is not None:
                    self._report_duplicate(node, first, child)
                elif child.get("_kdk_inc_cond") != "1":
                    # a conditional copy may be absent; only an unconditional one is sure to win
                    first_singletons[tag_low] = child
            self._validate_child_attrs(child, label, subnodes[child.tag])

        self._report_default_repeats(node, control_type)

    def _template_children(self, node, control_type: str, subnodes):
        """Yield each own child the template covers, reporting nested controls and unknown tags."""
        for child in node:
            tag = child.tag
            # checked at source by _walk_default, else one Defaults.xml error repeats per control
            if (child.get("_kdk_inc_name") or "").startswith("default type="):
                continue
            if tag in STRUCTURAL_TAGS:
                if tag == "control" and control_type not in GROUP_TYPES:
                    self._add_issue(child, SEVERITY_WARNING, f"<control> inside <control "
                                    f"type={control_type}> is ignored; only groups hold controls", rule="xml.nested-control", subject=control_type)
                continue
            if tag not in subnodes:
                self._add_issue(
                    child, SEVERITY_WARNING,
                    f"invalid tag for <{node.tag} type={control_type}>: <{tag}>", rule="xml.invalid-tag",
                )
                continue
            yield child

    def _validate_typed_text(self, child, value_type):
        """Validate a tag's text by its template type, and runtime text in a literal tag."""
        tag = child.tag
        if tag in LITERAL_TAGS and _contains_dynamic(child.text or "", prefixes=_LITERAL_PREFIXES):
            found = next(p for p in _LITERAL_PREFIXES if p in child.text.casefold())
            self._add_issue(child, SEVERITY_ERROR, f"<{tag}> takes its text as written: Kodi does "
                                                   f"not expand {found.upper()}] in it, and this copy "
                                                   f"still overrides any <default> value", rule="xml.literal-tag")
        if not child.text or not value_type:
            return
        if value_type in ("int", "position"):
            self._validate_number(child, tag, False, child.text, value_type)
        elif value_type == "color":
            if not _contains_dynamic(child.text):
                self._validate_color(child, f"<{tag}>", tag, child.text.strip(), PARAM_TEXT)
        else:
            self._validate_enum_value(child, child.text, value_type)

    def _validate_expression_text(self, child):
        """Validate an action, condition, label or info tag: empty, unbalanced, unknown infos."""
        tag = child.tag
        text = (child.text or "").strip()
        if tag in NOOP_TAGS:
            if not text and len(child) == 0 and static_value(child.get("condition") or "") is not False:
                self._add_issue(
                    child, SEVERITY_ERROR,
                    f"Use 'noop' for an empty <{tag}>", rule="xml.empty-action",
                )
        if tag in BRACKET_TAGS and (text or tag not in NOOP_TAGS):
            self._validate_brackets(child, text)
        tag_low = tag.lower()
        if tag_low in LABEL_READ_TAGS or tag_low in ("label2", "altlabel"):
            self._validate_label_brackets(child)
            self._validate_label_infos(child)
        elif tag_low in CONTROL_ACTION_TAGS:
            self._validate_label_infos(child, action=True)
        if tag_low in ("info", "info2"):
            self._validate_info_tag(child)

    def _validate_child_attrs(self, child, label: str, allowed):
        """Validate a tag's attributes: any the control ignores, then each typed value."""
        for attr_name, attr_value in child.attrib.items():
            if attr_name == "description" or attr_name.startswith("_kdk_"):
                continue
            if attr_name not in allowed:
                self._add_issue(
                    child, SEVERITY_WARNING,
                    f"invalid attribute for <{child.tag}>: {attr_name}, which <{label}> ignores",
                    rule="xml.invalid-attr", subject=attr_name,
                )
                continue
            if _contains_dynamic(attr_value):
                continue
            value_type = allowed.get(attr_name)
            if value_type:
                self._validate_typed_attr(child, attr_name, attr_value, value_type)

    def _report_default_repeats(self, control, control_type: str):
        """Report own tags that set what the control type's <default> supplies in every state."""
        settled = self.settled_defaults.get(control.get("type"))
        for tag, found in _leaf_copies(control).items():
            defaults = [c for c in found if (c.get("_kdk_inc_name") or "").startswith("default type=")]
            others = [c for c in found if c not in defaults]
            if not defaults or len(others) != 1 or others[0].get("_kdk_inc_name") is not None:
                continue
            if settled is not None and tag not in settled:
                continue
            if _same_value(others[0], defaults[0]):
                self._add_issue(others[0], SEVERITY_HINT,
                                f"Redundant <{tag}>: same value as <default type=\"{control_type}\">", rule="xml.redundant")

    def _report_duplicate(self, control, first, later):
        """Report a copy of a read-once tag that Kodi drops because an earlier copy wins."""
        message = f"Invalid multiple tags for {control.tag}: <{later.tag}>"
        first_inc = first.get("_kdk_inc_name")
        later_inc = later.get("_kdk_inc_name")
        if later_inc is not None:
            # own value beating an include's is an intended override, like a <default>
            if first_inc is not None or later.get("_kdk_inc_cond") == "1":
                self._add_issue(later, SEVERITY_WARNING, f"{message}, this copy is never read",
                                rule="xml.include-duplicate-tag")
        elif first_inc is None:
            self._add_issue(later, SEVERITY_ERROR, message, rule="xml.duplicate-tag")
        elif (later.text or "").strip() == (first.text or "").strip():
            self._add_issue(later, SEVERITY_WARNING, f"<{later.tag}> repeats the value include '{first_inc}' already "
                                                     f"sets; to override the include, put this tag above it",
                            rule="xml.include-duplicate-tag")
        else:
            self._add_issue(later, SEVERITY_ERROR, f"<{later.tag}> is ignored because include '{first_inc}' sets it "
                                                   f"first; to override the include, put this tag above it",
                            rule="xml.duplicate-tag")

    def _validate_enum_value(self, node, value: str, value_type: str, part: str = PARAM_TEXT):
        """Validate an enum value against ALLOWED_VALUES, reporting a miss."""
        if value_type not in ALLOWED_VALUES or _is_dynamic(value):
            return
        if value_type == "viewtype":
            problem = viewtype_problem(value)
            if problem:
                self._add_issue(node, SEVERITY_WARNING, problem, rule="xml.unknown-viewtype", subject=value,
                                part=part)
            return
        location, subject = (node.tag, None) if part == PARAM_TEXT else (f"{part} attribute", part)
        problem = enum_problem(value, value_type, location)
        if problem:
            self._add_issue(node, *problem, rule="xml.invalid-value", subject=subject, part=part)

    def _validate_label_brackets(self, node):
        """Report a label block whose ']' is missing."""
        prefix = unclosed_label_block(node.text or "")
        if prefix:
            effect = ("Kodi drops the rest of the label" if prefix.rstrip("[") in _LABEL_ENDING
                      else "Kodi shows it as plain text")
            self._add_issue(node, SEVERITY_ERROR, f"Missing ']' after {prefix} in <{node.tag}>: {effect}", rule="xml.unclosed-label")

    def _validate_label_infos(self, node, *, action: bool = False):
        """Report an $INFO[] block or $MAP[] argument naming an info Kodi does not know."""
        if not self.info_names:
            return
        text = node.text or ""
        for keyword, name, prefix in info_blocks(text):
            if _unknown_info(name, self.info_names):
                self._add_issue(node, SEVERITY_ERROR, f"Kodi has no info '{name}', so {keyword}[{name}] "
                                f"{_unknown_block_shows(prefix, action)}", rule="xml.unknown-infolabel", subject=name)
        for name, call in _map_infos(text):
            if _unknown_info(name, self.info_names):
                self._add_issue(node, SEVERITY_ERROR, f"Kodi has no info '{name}', so {call} maps an empty value",
                                rule="xml.unknown-infolabel", subject=name)

    def _validate_info_tag(self, node):
        """Report an <info> or <info2> naming an info Kodi does not know, which reads as nothing."""
        name = (node.text or "").strip()
        parent = node.getparent()
        if parent is None or parent.get("type") not in _SINGLE_INFO_CONTROLS:
            name = name.split(",")[0].strip()
        if self.info_names and _unknown_info(name, self.info_names):
            self._add_issue(node, SEVERITY_ERROR, f"Kodi has no info '{name}', so <{node.tag}> reads nothing; a label "
                            f"shows its <label> instead", rule="xml.unknown-infolabel", subject=name)

    def _validate_url_values(self, root, urls: UrlValues):
        """Report xsp and plugin URL values that lack, or may lack, the URL encoding they need."""
        for node in root.iter():
            if not isinstance(node.tag, str):
                continue
            for fault in _url_faults(node, urls):
                self._add_url_issue(node, *fault)

    def _add_url_issue(self, node, expression: str, keyword: str, kind: str, target: str, variable: str | None = None):
        """Add the error or warning for one runtime value in an xsp filter or a plugin URL."""
        where, harm, (typed_rule, untraced_rule, unencoded_rule) = _URL_TARGETS[target]
        if variable:
            where = f"{where}, through {variable},"
        escaped = keyword.startswith("$ESC")
        if kind == TYPED and not escaped:
            self._add_issue(node, SEVERITY_WARNING, f"Value {expression} in {where} is the text typed into an edit "
                            f"control, which no skin label can URL-encode, so typing 'Law & Order' {harm} and + "
                            f"turns into a space; only a helper add-on that encodes it as it is typed avoids that",
                            rule=typed_rule, subject=expression)
            return
        if kind == UNTRACED:
            self._add_issue(node, SEVERITY_WARNING, f"Value {expression} in {where} comes from outside the skin, so "
                            f"whether it is URL-encoded is unknown; if it is not, a value such as 'Law & Order' {harm}",
                            rule=untraced_rule, subject=expression)
            return
        if target == "xsp":
            note = f" ({keyword} only escapes quotes)" if escaped else ""
            also = "|" if escaped else "| or a quote"
        else:
            note = f" ({keyword} adds quotes the add-on receives as part of the value)" if escaped else ""
            also = "|"
        self._add_issue(node, SEVERITY_ERROR, f"Value {expression} in {where} is not URL-encoded{note}, so a value "
                        f"such as 'Law & Order' {harm}, as does one holding {also}, and + turns into a space; "
                        f"URL-encode it first, for example into a window property through a helper script",
                        rule=unencoded_rule, subject=expression)

    def _validate_brackets(self, node, text: str):
        """Validate bracket matching in a condition or action, and report an empty one."""
        problem = bracket_problem(node.tag, text)
        if problem:
            severity, message, rule, subject = problem
            self._add_issue(node, severity, message, rule=rule, subject=subject)

    def _validate_window_conditions(self, root):
        """Validate each condition tag and attribute Kodi reads in a resolved window."""
        for node in root.iter():
            if not isinstance(node.tag, str) or self._never_read(node):
                continue
            if node.tag in CONDITION_TAGS and node.text and node.text.strip():
                self._validate_condition(node, node.text, resolved=True)
            elif node.tag == "autoscroll" and node.text:
                self._validate_unexpanded_condition(node, node.text, "<autoscroll>")
            condition = node.get("condition")
            if condition:
                self._validate_condition(node, condition, resolved=True)
            if node.tag == "visible" and node.get("allowhiddenfocus"):
                self._validate_unexpanded_condition(node, node.get("allowhiddenfocus"), "allowhiddenfocus")
            if node.tag == "include" and condition is not None:
                self._validate_call_condition(node, condition)

    def _never_read(self, node) -> bool:
        """True when the control's type does not take the tag; Kodi never reads its conditions."""
        parent = node.getparent()
        if parent is None or parent.tag != "control":
            return False
        taken = self.template_attribs.get((parent.get("type") or "").lower())
        return taken is not None and node.tag not in taken and node.tag not in STRUCTURAL_TAGS

    def _validate_call_condition(self, node, condition: str):
        """Report an include call whose condition is written empty, which Kodi never splices."""
        # a param emptying the condition lets a call opt out; written empty, the call is dead
        if condition.strip() or "condition" in node.get("_kdk_param_parts", "").split():
            return
        name = (node.get("content") or node.text or "").strip()
        self._add_issue(node, SEVERITY_ERROR, f"Include call '{name}' has an empty condition, so Kodi "
                                              f"never splices it", rule="xml.empty-condition", subject=name)

    def _validate_unexpanded_condition(self, node, condition: str, where: str):
        """Validate a condition Kodi registers without expanding $EXP; any $EXP is a fault."""
        text = condition.strip()
        if not text or "$PARAM" in text.upper():
            return
        if "$EXP[" in text:
            short = text if len(text) <= 60 else text[:60] + "..."
            self._add_issue(node, SEVERITY_ERROR, f"Kodi does not expand $EXP[] in {where}, so it cannot parse "
                                                  f"this condition and it always reads false: {short}",
                            rule="xml.unparseable-condition", subject=text)
            return
        for severity, message, rule, subject in self._condition_problems(text):
            self._add_issue(node, severity, message, rule, subject)

    def _validate_condition(self, node, condition: str, *, resolved: bool):
        """Report unparseable conditions and unknown infos, $EXP faults at their definition."""
        text = condition.strip()
        if not text or "$PARAM" in text.upper():
            return
        names = (node.get("_kdk_exp") or "").split("\t")
        if not resolved and "$EXP[" in text:
            names = list(expression_names(text))
            text = flatten_expressions(text, self._expression_texts)[0]
        found = self._condition_problems(text)
        for name in names if found else []:
            if name not in self.expressions:
                continue
            exp_text, exp_file, exp_line = self.expressions[name]
            exp_found = self._condition_problems(exp_text)
            for severity, message, rule, subject in exp_found:
                self._add_issue_at(exp_file, exp_line, "expression", severity, message, rule, subject)
            if any(f[1].startswith("Kodi cannot parse") for f in exp_found):
                found = [f for f in found if not f[1].startswith("Kodi cannot parse")]
            found = [f for f in found if f not in exp_found]
        for severity, message, rule, subject in found:
            self._add_issue(node, severity, message, rule, subject)

    def _condition_problems(self, text: str) -> list[tuple[str, str, str, str]]:
        """Severity, message, rule and subject per fault in a balanced condition, cached."""
        if text not in self._condition_cache:
            self._condition_cache[text] = self._read_condition(text)
        return self._condition_cache[text]

    def _read_condition(self, text: str) -> list[tuple[str, str, str, str]]:
        """Read the faults of a balanced condition as severity, message, rule and subject."""
        # unbalanced brackets are already reported by the bracket check
        if not _check_brackets(text):
            return []
        problem = check_condition(self._with_generated(text))
        if problem and problem[0] == STATE_INVALID:
            return [self._parse_problem(text, problem[1])]
        if not self.info_names:
            return []
        return _name_problems(text, self.info_names)

    def _with_generated(self, text: str) -> str:
        """The condition with a stand-in for each $EXP a file an add-on writes defines."""
        if self.generated:
            for start, end, name in reversed(list(expression_references(text))):
                if self.generated.defines("expression", name):
                    text = f"{text[:start]}[True]{text[end:]}"
        return text

    def _parse_problem(self, text: str, reason: str) -> tuple[str, str, str, str]:
        """Severity, message, rule and subject for an unparseable condition or undefined $EXP."""
        short = text if len(text) <= 60 else text[:60] + "..."
        undefined = reason.startswith("unknown expression")
        rule, subject = ("xml.undefined-expression", reason.split()[-1]) if undefined else (
            "xml.unparseable-condition", text)
        if undefined and text.strip() == f"$EXP[{subject}]":
            return (SEVERITY_ERROR, f"Kodi drops the undefined expression {subject}, so this condition is "
                                    f"empty, as if none were written: {short}", rule, subject)
        return SEVERITY_ERROR, f"Kodi cannot parse this condition ({reason}), it always reads false: {short}", rule, subject

    def _validate_number(self, node, name: str, is_attr: bool, value: str, value_type: str):
        """Validate a number field, reporting a leftover name or non-numeric attribute text."""
        text = value.strip()
        if not text or _is_number(text.rstrip("%r") if value_type == "position" else text):
            return
        if _contains_dynamic(text):
            return
        if not is_attr and name in ("width", "height") and text.lower().startswith("auto"):
            return
        if not self._looks_like_unresolved(text):
            # tag text also takes %, r and comma lists that the value types do not describe
            if is_attr:
                message = (f'Kodi expands $NUMBER[] only in labels, so {name}="{text}" is not a number'
                           if extract_number_value(text) else f"invalid integer value for {name}: {text}")
                self._add_issue(node, SEVERITY_ERROR, message, rule="xml.invalid-value", subject=name, part=name)
            return
        problem = self._constant_problem(node, name, is_attr, value)
        if problem:
            severity, message, rule = problem
            self._add_issue(node, severity, message, rule=rule, subject=text, part=name if is_attr else PARAM_TEXT)

    def _constant_problem(self, node, name: str, is_attr: bool, value: str):
        """Severity, message and rule for a name in a number field, None if Kodi substitutes it."""
        text = value.strip()
        where = name if is_attr else f"<{name}>"
        if name not in (SkinInclude.constant_attribs if is_attr else SkinInclude.constant_nodes):
            return (SEVERITY_ERROR, f"{where} value {text}: Kodi does not substitute constants in {where}",
                    "xml.constant-not-substituted")
        if is_attr and SkinInclude.text_takes_constants(node):
            return (SEVERITY_ERROR, f'<{node.tag}> has text, so Kodi substitutes constants there and not in '
                    f'{where}; {where}="{text}" reads as 0', "xml.constant-not-substituted")
        if text in self.constants and text != value:
            return (SEVERITY_ERROR, f"{where} value '{text}' has spaces or line breaks around it; Kodi keeps them, "
                    f"so it substitutes no constant and reads 0", "xml.undefined-constant")
        # a file walked without resolving still carries the name Kodi substitutes
        if text in self.constants or (self.generated and self.generated.defines("constant", text)):
            return None
        return SEVERITY_ERROR, f"{where} value {text} is not a number or a defined constant", "xml.undefined-constant"

    @staticmethod
    def _looks_like_unresolved(value: str) -> bool:
        """True when the value reads as a constant name: a letter first, then word characters."""
        return re.match(r"^[A-Za-z_][\w.-]*$", value) is not None and value.lower() != "auto"

    def _validate_color(self, node, where: str, name: str, value: str, part: str):
        """Validate a color, reporting one that is no hex value, default theme color or info."""
        if (_is_kodi_hex(value) or value in self.color_labels
                or (self.info_names and is_known_info(value, self.info_names))):
            return
        if value in self.theme_colors:
            self._add_issue(node, SEVERITY_WARNING, f"Color '{value}' for {where} is only in a theme's colors file, "
                                                    f"not colors/defaults.xml, so the default theme shows it "
                                                    f"transparent", rule="xml.theme-only-color", subject=value,
                            part=part)
        else:
            self._add_issue(node, SEVERITY_ERROR, f"Invalid color for {where}: {value}", rule="xml.invalid-color",
                            subject=name, part=part)

    def _validate_typed_attr(self, node, attr_name: str, value: str, value_type: str):
        """Validate typed attribute values (int, position, color, bool, enum)."""
        if not (value or "").strip():
            return

        if value_type in ("int", "position"):
            self._validate_number(node, attr_name, True, value, value_type)
        elif value_type == "color":
            self._validate_color(node, attr_name, attr_name, value, attr_name)
        elif value_type == "bool" and (problem := attribute_bool_problem(attr_name, value)):
            self._add_issue(node, SEVERITY_ERROR, problem, rule="xml.misread-bool", subject=attr_name,
                            part=attr_name)
        elif value_type in ALLOWED_VALUES:
            self._validate_enum_value(node, value, value_type, attr_name)

    def _walk_includes(self, node):
        """Walk the children of <includes>."""
        for child in node:
            if child.tag not in INCLUDES_CHILDREN:
                self._add_issue(
                    child, SEVERITY_WARNING,
                    f"<{child.tag}> is not valid inside <includes>", rule="xml.invalid-tag",
                )
            elif child.tag == "variable":
                self._walk_variable(child)
            elif child.tag == "map":
                self._walk_map(child)
            elif child.tag == "default":
                self._walk_default(child)
            elif child.tag == "include":
                self._walk_include_definition(child)

    def _walk_include_definition(self, node):
        """Walk an include, reporting text beside its <definition> that Kodi drops."""
        children = list(node)
        if not any(c.tag == "definition" for c in children):
            return
        texts = [(node.text, children[0])]
        texts += [(c.tail, children[i + 1] if i + 1 < len(children) else c) for i, c in enumerate(children)]
        for text, anchor in texts:
            if text and text.strip():
                self._add_issue(
                    anchor, SEVERITY_WARNING,
                    f"Text outside <definition> in include '{node.get('name')}' is ignored: {text.strip()[:40]}", rule="xml.text-outside-definition", subject=node.get("name") or "",
                )

    def _walk_default(self, node):
        """Walk a <default> block as a control of its type, reporting at the block itself."""
        written = (node.attrib.get("type") or "").strip()
        control_type = written.lower()
        # controls match their type in any case, but a default is looked up by the exact string
        if written != control_type and "$" not in written:
            self._add_issue(node, SEVERITY_WARNING, f'<default type="{written}"> applies only to controls '
                                                    f'written type="{written}"; Kodi matches it exactly', rule="xml.default-type-case", subject=written)
        if control_type in self.template_attribs:
            self._validate_control_children(node, control_type)

    def _walk_variable(self, node):
        """Walk the children of <variable>."""
        for child in node:
            if child.tag not in VARIABLE_CHILDREN:
                self._add_issue(
                    child, SEVERITY_WARNING,
                    f"<{child.tag}> is not valid inside <variable> (only <value>)", rule="xml.invalid-tag",
                )
            else:
                self._validate_label_brackets(child)
                self._validate_label_infos(child)
                condition = child.get("condition")
                if condition:
                    self._validate_condition(child, condition, resolved=False)

    def _walk_map(self, node):
        """Walk the children of <map>."""
        for child in node:
            if child.tag not in MAP_CHILDREN:
                self._add_issue(
                    child, SEVERITY_WARNING,
                    f"<{child.tag}> is not valid inside <map> (only <entry>)", rule="xml.invalid-tag",
                )

    def _walk_fonts(self, node):
        """Walk the children of <fonts>."""
        for child in node:
            if child.tag == "fontset":
                self._walk_fontset(child)
            elif child.tag not in FONTS_CHILDREN:
                self._add_issue(
                    child, SEVERITY_WARNING,
                    f"<{child.tag}> is not valid inside <fonts> (only <fontset>)", rule="xml.invalid-tag",
                )

    def _walk_fontset(self, node):
        """Walk the children of <fontset>."""
        for child in node:
            if child.tag == "font":
                self._walk_font(child)
            elif child.tag not in FONTSET_CHILDREN:
                self._add_issue(
                    child, SEVERITY_WARNING,
                    f"<{child.tag}> is not valid inside <fontset> (only <font>)", rule="xml.invalid-tag",
                )

    def _walk_font(self, node):
        """Walk the children of <font>."""
        for child in node:
            if child.tag not in FONT_CHILDREN:
                self._add_issue(
                    child, SEVERITY_WARNING,
                    f"<{child.tag}> is not valid inside <font>", rule="xml.invalid-tag",
                )

    def _add_issue(self, node, severity: str, message: str, rule: str, subject: str | None = None,
                   part: str | None = None):
        """Add an issue, with call site, source line and param origin for one from an include."""
        call_line = node.get("_kdk_call_line")
        inc_name = node.get("_kdk_inc_name")
        inc_file = node.get("_kdk_inc_file")

        if call_line is not None:
            line = int(call_line)
            message = f"{message} (from include '{inc_name}')" if inc_name else message
        else:
            line = node.sourceline or 0

        issue = {
            "line": line,
            "type": node.tag,
            "identifier": node.tag,
            "message": message,
            "severity": severity,
            "rule": rule,
            "subject": node.tag if subject is None else subject,
        }

        # so the report can link to the line to fix
        if inc_name:
            issue["include_name"] = inc_name
            issue["include_line"] = node.sourceline or 0
            if inc_file:
                issue["include_file"] = inc_file
            if part is not None:
                issue["from_param"] = part in node.get("_kdk_param_parts", "").split()

        call_file = node.get("_kdk_call_file") or ""
        if call_file:
            issue["call_file"] = call_file

        self.issues.append(issue)

    def _add_issue_at(self, file: str, line: int, tag: str, severity: str, message: str, rule: str,
                      subject: str):
        """Add an issue at a line in another file, once however many usages lead to it."""
        issue = {"file": file, "line": line, "type": tag, "identifier": tag,
                 "message": message, "severity": severity, "rule": rule, "subject": subject}
        if issue not in self.issues:
            self.issues.append(issue)


__all__ = [
    "XmlInterpreter",
]
