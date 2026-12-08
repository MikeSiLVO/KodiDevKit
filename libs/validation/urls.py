"""Checks runtime values in xsp filters and plugin URLs for the URL encoding they need."""

from __future__ import annotations

import re

from ..utils.expressions import bracket_body, builtin_calls
from ..utils.xml import get_root_from_file

_VALUE_KEY = re.compile(r'(?:%22|")value(?:%22|")\s*(?:%3A|:)', re.IGNORECASE)
_VALUE_END = re.compile(r'%5D|%7D|[\]}]', re.IGNORECASE)
_EXPRESSION = re.compile(r'\$(ESC)?(INFO|VAR)\[')
_PLUGIN_QUERY = re.compile(r'plugin://[^\s"\'?]*\?', re.IGNORECASE)
_URL_END = re.compile(r'["\',)]')
# an '&' that starts no key=value pair, or a '|', inside a value
_DATA_SEPARATOR = re.compile(r'&(?![\w.-]+=)|\|')
# a plugin reads these only to change the URL, never as data
_TOKEN_KEYS = {"reload"}
_ENCODER = re.compile(r'get_encoded_string\b.*?\bwindow_prop=([^&"\s,)]+)', re.IGNORECASE)
_PROPERTY = re.compile(r'window(?:\([^)]*\))?\.property\((.+)\)$', re.IGNORECASE)
_SKIN_STRING = re.compile(r'skin\.string\((.+)\)$', re.IGNORECASE)
_ITEM_PROPERTY = re.compile(r'container\((\d+)\)\.listitem\w*(?:\([^)]*\))?\.property\((.+)\)$', re.IGNORECASE)
_ITEM_LABEL = re.compile(r'container\((\d+)\)\.listitem\w*(?:\([^)]*\))?\.label$', re.IGNORECASE)
# script.skinvariables fills a list with one item per && path, its label URL-encoded
_ENCODER_LIST = re.compile(r'\binfo=get_encoded_string\b', re.IGNORECASE)
_ONLY_VAR = re.compile(r'\s*\$VAR\[([^\]]+)\]\s*$')
# an edit control's text as typed; no other control answers Index(1)
_TYPED = re.compile(r'control\.getlabel\(\s*\d+\s*\)\.index\(\s*1\s*\)$', re.IGNORECASE)
# characters a URL query or a JSON string cannot carry unencoded
_UNSAFE = set('&|+"\\')

_PLAIN_INFOS = frozenset({
    "content", "currentitem", "date", "dateadded", "dbid", "dbtype", "duration", "episode", "imdbnumber",
    "lastplayed", "numitems", "percentplayed", "playcount", "position", "premiered", "rating",
    "sortmethod", "sortorder",
    "season", "setid", "time", "top250", "tvshowdbid", "uniqueid", "userrating", "year",
})

RAW, TYPED, UNTRACED, SAFE = "raw", "typed", "untraced", "safe"
_RANK = {SAFE: 0, UNTRACED: 1, TYPED: 2, RAW: 3}


def _pair_key(span):
    """Key of the last pair the text opens, as in ?key= or &key=; None when it leaves none open."""
    equals = span.rfind("=")
    if equals < 0 or "&" in span[equals + 1:] or "?" in span[equals + 1:]:
        return None
    start = equals
    while start and (span[start - 1].isalnum() or span[start - 1] in "_.-"):
        start -= 1
    return span[start:equals]


def _key_after(key, *spans):
    """Query key open after the texts: the last pair one opens, None between pairs, else as is."""
    for span in spans:
        pair_key = _pair_key(span)
        if pair_key is not None:
            key = pair_key
        elif _between_pairs(span):
            key = None
    return key


def _between_pairs(span):
    """True when the text ends past an '&' or '?' with no '=' after it."""
    last = max(span.rfind("&"), span.rfind("?"))
    return last >= 0 and "=" not in span[last + 1:]


def _plain(name):
    """True when an info or property name holds a number, a date or a fixed word."""
    parts = [part for part in name.lower().split("(", 1)[0].split(".") if not part.isdigit()]
    last = parts[-1] if parts else ""
    return last in _PLAIN_INFOS or last.endswith(("_id", "dbid"))


def _url_end(text, pos):
    """Index where the URL starting before the position ends: a quote, comma or ')'."""
    found = _URL_END.search(text, pos)
    return found.start() if found else len(text)


def _worst(kinds):
    """The kind that matters most among those given; safe when there are none."""
    return max(kinds, key=_RANK.__getitem__, default=SAFE)


def value_sources(paths):
    """Each value the skin stores per property, skin string, static item property and list id."""
    sources = {}
    for path in paths:
        root = get_root_from_file(path)
        if root is None:
            continue
        for element in root.iter():
            if isinstance(element.tag, str):
                for key, value in _stored_values(element):
                    sources.setdefault(key, []).append(value)
    return sources


def _stored_values(element):
    """Yield (key, value) per value a tag stores: item property, static content, set calls."""
    item_key = _item_property_key(element)
    if item_key:
        yield item_key, element.text or ""
    parent = element.getparent()
    if element.tag == "content" and parent is not None and parent.tag == "control":
        control_id = parent.get("id") or ""
        if control_id.isdigit():
            yield f"content:{control_id}", (element.text or "").strip()
    for text in [element.text or ""] + list(element.attrib.values()):
        yield from _set_values(text)


def _item_property_key(element):
    """Key of a static list item's property, by list id and name; None for any other element."""
    if element.tag != "property" or not element.get("name") or element.getparent().tag != "item":
        return None
    control = next(element.iterancestors("control"), None)
    if control is None or not (control.get("id") or "").isdigit():
        return None
    return f"item:{control.get('id')}:{element.get('name').casefold()}"


def _set_values(text):
    """Yield (key, value) per property or skin string a set call or the encoder sets."""
    for name, args in builtin_calls(text, ("SetProperty", "Skin.SetString")):
        if not args or "$" in args[0]:
            continue
        if name.lower() == "setproperty":
            yield "property:" + args[0].casefold(), args[1] if len(args) > 1 else ""
        else:
            yield "skin:" + args[0].casefold(), args[1] if len(args) > 1 else "keyboard"
    for found in _ENCODER.finditer(text):
        yield "property:" + found.group(1).casefold(), "encoded"


class UrlValues:
    """Classifier of the runtime values a skin writes into xsp filters and plugin URLs."""

    def __init__(self, sources, variables):
        self.sources = sources
        self.variables = variables
        self._kinds = {}

    def xsp_faults(self, text):
        """Yield (expression, keyword, kind) per unsafe value in a filter's value lists."""
        for key in _VALUE_KEY.finditer(text):
            pos = key.end()
            while True:
                found = _EXPRESSION.search(text, pos)
                end = _VALUE_END.search(text, pos)
                if not found or (end and end.start() < found.start()):
                    break
                body = bracket_body(text[found.end() - 1:])
                if not body:
                    break
                pos = found.end() + len(body) + 1
                kind = self._expression_kind(found.group(2), body, frozenset())
                if kind != SAFE:
                    yield found.group(0) + body + "]", found.group(0)[:-1], kind

    def plugin_faults(self, text):
        """Yield (expression, keyword, kind, variable) per unsafe plugin query value."""
        for query in _PLUGIN_QUERY.finditer(text):
            # the encoder's own call takes the raw value it encodes
            if "get_encoded_string" not in text[query.start():_url_end(text, query.end())]:
                yield from self._query_faults(text, query.end(), None, None, frozenset())

    def _query_faults(self, text, pos, key, variable, seen):
        """Faults of query text from the position on: values after '=', pairs a $VAR holds."""
        while True:
            found = _EXPRESSION.search(text, pos)
            if not found or _URL_END.search(text, pos, found.start()):
                return
            body = bracket_body(text[found.end() - 1:])
            if not body:
                return
            # an $INFO prefix such as ,&query=, opens its own pair
            prefix = body.split(",")[1] if found.group(2) == "INFO" and "," in body else ""
            key = _key_after(key, text[pos:found.start()], prefix)
            pos = found.end() + len(body) + 1
            yield from self._expression_faults(found, body, key, variable, seen)

    def _expression_faults(self, found, body, key, variable, seen):
        """Faults of one $INFO[] or $VAR[] in query text, a $VAR[] followed into its values."""
        expression, keyword, name = found.group(0) + body + "]", found.group(0)[:-1], body.strip()
        if found.group(2) == "VAR" and name in self.variables and name not in seen:
            for value in self.variables[name]:
                if key and _DATA_SEPARATOR.search(value):
                    yield expression, keyword, RAW, variable
                yield from self._query_faults(value, 0, key, variable or expression, seen | {name})
        elif key and key.lower() not in _TOKEN_KEYS:
            kind = self._expression_kind(found.group(2), body, frozenset())
            if kind != SAFE:
                yield expression, keyword, kind, variable

    def _expression_kind(self, keyword, body, seen):
        """Kind of one $INFO[] or $VAR[] body: raw or typed text, an unseen source, or safe."""
        if keyword == "VAR":
            name = body.strip()
            if name in seen or name not in self.variables:
                return SAFE
            return _worst(self._text_kind(value, seen | {name}) for value in self.variables[name])
        info = body.split(",")[0].strip()
        if "$" in info:
            return SAFE
        key = self._stored_key(info)
        if key:
            return self._stored_kind(key, seen)
        found = re.search(r"\.property\((.+)\)$", info, re.IGNORECASE)
        if found:
            return SAFE if _plain(found.group(1)) else UNTRACED
        if _TYPED.search(info):
            return TYPED
        found = _ITEM_LABEL.search(info)
        if found and self._encoder_list(found.group(1)):
            return SAFE
        return SAFE if _plain(info.rsplit(".", 1)[-1]) else RAW

    def _stored_key(self, info):
        """Source key of an info: property, skin string or static item property; else None."""
        found = _PROPERTY.search(info)
        if found:
            return "property:" + found.group(1).strip().casefold()
        found = _SKIN_STRING.search(info)
        if found:
            return "skin:" + found.group(1).strip().casefold()
        found = _ITEM_PROPERTY.search(info)
        if found and f"item:{found.group(1)}:{found.group(2).strip().casefold()}" in self.sources:
            return f"item:{found.group(1)}:{found.group(2).strip().casefold()}"
        return None

    def _encoder_list(self, control_id):
        """True when lists with the id exist and the encoder fills each one."""
        paths = self.sources.get(f"content:{control_id}")
        return bool(paths) and all(self._encoder_path(path, frozenset()) for path in paths)

    def _encoder_path(self, text, seen):
        """True when a list path calls the encoder, or is only a $VAR whose every value does."""
        if _ENCODER_LIST.search(text):
            return True
        found = _ONLY_VAR.match(text)
        name = found.group(1).strip() if found else ""
        values = self.variables.get(name) if name not in seen else None
        return bool(values) and all(self._encoder_path(value, seen | {name}) for value in values)

    def _stored_kind(self, key, seen):
        """Kind of a property, skin string or static item property, from every value it holds."""
        if key in seen:
            return SAFE
        values = self.sources.get(key)
        # an encoder that sets NAME also sets NAME.0, NAME.1 and on
        if not values and key.rsplit(".", 1)[-1].isdigit():
            values = [v for v in self.sources.get(key.rsplit(".", 1)[0], []) if v == "encoded"]
        if not values:
            name = key.split(":", 1)[1]
            return SAFE if "encoded" in name or _plain(name) else UNTRACED
        kinds = []
        for value in values:
            if value == "encoded":
                kinds.append(SAFE)
            elif value == "keyboard":
                kinds.append(RAW)
            else:
                kinds.append(self._text_kind(value, seen | {key}))
        return _worst(kinds)

    def _text_kind(self, text, seen):
        """Kind of a stored or variable value, from its runtime parts and its literal characters."""
        key = (text, seen)
        if key not in self._kinds:
            kinds = []
            literal = text
            for found in _EXPRESSION.finditer(text):
                body = bracket_body(text[found.end() - 1:])
                if body:
                    kinds.append(self._expression_kind(found.group(2), body, seen))
                    literal = literal.replace(found.group(0) + body + "]", "")
            if _UNSAFE & set(literal):
                kinds.append(RAW)
            self._kinds[key] = _worst(kinds)
        return self._kinds[key]
