"""Boolean-condition checks, offline against Kodi's condition grammar and live over JSON-RPC."""

from __future__ import annotations

import itertools
import re

from .expressions import expression_references, split_top_level_commas

STATE_TRUE = "true"
STATE_FALSE = "false"
STATE_INVALID = "invalid"
STATE_NEEDS_CONTEXT = "needs_context"
STATE_OFFLINE = "offline"

_OPERATORS = "[]!+|"

# answered by the JSON-RPC permission layer, not the condition
_PERMISSION_GATED = frozenset({
    "system.canshutdown",
    "system.canpowerdown",
    "system.cansuspend",
    "system.canhibernate",
    "system.canreboot",
})

# substituted before parsing, case-sensitively; `$Localize[` stays
_PRESUBSTITUTED = re.compile(r"\$(?:LOCALIZE|NUMBER)\[")

# label macros nothing expands in a condition; Kodi rejects the whole expression
_LABEL_MACRO = re.compile(r"\$(VAR|ESCVAR|INFO|ESCINFO|MAP|ESCMAP|ADDON)\[", re.IGNORECASE)

_PARAM = re.compile(r"\$PARAM\[", re.IGNORECASE)
_CASED_KEYWORD = re.compile(r"\$(?:localize|number)\[", re.IGNORECASE)


def _drop_presubstituted(text: str) -> tuple[str, bool]:
    """Swap `$LOCALIZE[..]` / `$NUMBER[..]` for an operand; also whether one is left unclosed."""
    out = []
    pos = 0
    unclosed = False
    while True:
        match = _PRESUBSTITUTED.search(text, pos)
        if not match:
            break
        depth = 1
        i = match.end()
        while i < len(text) and depth:
            if text[i] == "[":
                depth += 1
            elif text[i] == "]":
                depth -= 1
            i += 1
        if depth:
            unclosed = True
            break
        out.append(text[pos:match.start()])
        out.append("_")
        pos = i
    out.append(text[pos:])
    return "".join(out), unclosed


def _has_miscased_keyword(text: str) -> bool:
    """True when `$LOCALIZE[` / `$NUMBER[` appears in a case Kodi won't match."""
    return any(m.group(0) != m.group(0).upper() for m in _CASED_KEYWORD.finditer(text))


def _misplaced(char: str, condition: str) -> str:
    """Reason for an operator where Kodi takes none, naming a miscased keyword before a '['."""
    reason = f"misplaced '{char}'"
    if char == "[" and _has_miscased_keyword(condition):
        reason += " ($LOCALIZE / $NUMBER must be uppercase)"
    return reason


def check_syntax(condition: str) -> str | None:
    """Why Kodi cannot parse the condition, or None; names are unchecked."""
    text, unclosed = _drop_presubstituted(condition)
    if unclosed:
        return "missing ']' in $LOCALIZE / $NUMBER"
    text = text.strip()
    if not text:
        return "empty condition"

    after_binary = True
    brackets = 0
    for char in text:
        if char not in _OPERATORS:
            # whitespace only ever follows an operand or an operator, and changes neither
            after_binary = after_binary and char.isspace()
            continue
        if (not after_binary and char in "![") or (after_binary and char in "]+|"):
            return _misplaced(char, condition)
        if char == "[":
            brackets += 1
        elif char == "]":
            if brackets == 0:
                return "unmatched ']'"
            brackets -= 1
        if char in "+|":
            after_binary = True

    if brackets:
        return "unmatched '['"
    if after_binary:
        return "missing operand"
    return None


def check_condition(condition: str) -> tuple[str, str] | None:
    """The (state, reason) blocking the condition, or None; expects `$EXP` already flattened."""
    if _PARAM.search(condition):
        return STATE_NEEDS_CONTEXT, "unresolved $PARAM"

    unknown = next(expression_references(condition), None)
    if unknown:
        return STATE_INVALID, f"unknown expression {unknown[2]}"

    macro = _LABEL_MACRO.search(condition)
    if macro:
        return STATE_INVALID, f"${macro.group(1).upper()}[] is not valid inside a boolean condition"

    reason = check_syntax(condition)
    if reason:
        return STATE_INVALID, reason
    return None


def static_value(condition: str, kodi_version: int | None = None) -> bool | None:
    """True or False when the condition never changes, on the given Kodi or on any, else None."""
    tokens = _tokens(condition)
    if tokens is None:
        return None
    values = {} if kodi_version is None else {
        token: value for token in tokens if (value := _version_test(token, kodi_version)) is not None}
    return _value(tokens, values)


def version_rules_out(condition: str, kodi_version: int) -> bool:
    """True when tests of Kodi's version make the condition false on every build of that Kodi."""
    # a plain false is no version test; scripts write one for what a user has turned off
    return static_value(condition) is not False and static_value(condition, kodi_version) is False


def _version_test(operand: str, kodi_version: int) -> bool | None:
    """True or False when every build of that Kodi answers the version test alike, else None."""
    if "buildversion" not in operand.lower():
        return None
    parts = split_info(operand)
    if len(parts) != 2:
        return None
    (category, _), (test, params) = parts
    args = _arguments(params)
    if len(args) != 2:
        return None
    label, wanted = args[0].lower(), args[1].lower()
    majors = {"system.buildversion": [kodi_version], "system.buildversionshort": [kodi_version],
              # an alpha, beta or RC still carries the previous release's number here
              "system.buildversioncode": [kodi_version - 1, kodi_version]}.get(label, [])
    if category == "string":
        answers = {_text_test(test, f"{major}.", wanted) for major in majors}
    # Kodi reads a text with a colon as a time, and the full version text holds one
    elif category == "integer" and label != "system.buildversion" and re.fullmatch(r"\d+", wanted):
        answers = {_number_test(test, major, int(wanted)) for major in majors}
    else:
        return None
    return answers.pop() if len(answers) == 1 else None


def _text_test(test: str, start: str, wanted: str) -> bool | None:
    """A String test's answer on a text known only by its start, or None if that can't settle it."""
    if not wanted[:1].isdigit():
        return None
    if (test == "startswith" and start.startswith(wanted)) or (test == "contains" and wanted in start):
        return True
    if test in ("startswith", "isequal") and not wanted.startswith(start):
        return False
    return None


def _number_test(test: str, number: int, wanted: int) -> bool | None:
    """An Integer test's answer on the two numbers, or None for a test that takes one."""
    return {"isequal": number == wanted, "isgreater": number > wanted, "isgreaterorequal": number >= wanted,
            "isless": number < wanted, "islessorequal": number <= wanted}.get(test)


def condition_states(conditions: list[str], limit: int = 10) -> list[dict[str, bool]] | None:
    """Each condition's value per operand state; None if one won't parse or there are too many."""
    parsed = {}
    for condition in set(conditions):
        tokens = _tokens(condition)
        if tokens is None:
            return None
        parsed[condition] = tokens
    names = sorted({t for tokens in parsed.values() for t in tokens
                    if t not in _OPERATORS and t.lower() not in _LITERALS})
    if len(names) > limit:
        return None
    states = []
    for combo in itertools.product((False, True), repeat=len(names)):
        values = dict(zip(names, combo))
        state = {condition: _value(tokens, values) for condition, tokens in parsed.items()}
        if None in state.values():
            return None
        states.append(state)
    return states


def _tokens(condition: str) -> list[str] | None:
    """The condition cut into operands and operators, or None when Kodi cannot parse it."""
    text, unclosed = _drop_presubstituted(condition)
    if unclosed or check_syntax(condition):
        return None
    return [t.strip() for t in re.split(r"([\[\]!+|])", text) if t.strip()]


def _value(tokens: list[str], values: dict[str, bool]) -> bool | None:
    """True or False for the parsed condition with the operands given, None where it cannot tell."""
    return _Reader(tokens, values).any_of()


class _Reader:
    """Three-valued reader of a parsed condition's tokens, left to right; + binds before |."""

    def __init__(self, tokens: list[str], values: dict[str, bool]):
        self.tokens = tokens
        self.values = values
        self.pos = 0

    def any_of(self) -> bool | None:
        """Value of the | terms from here: True if one is, False if all are, else None."""
        values = [self.all_of()]
        while self._take("|"):
            values.append(self.all_of())
        return True if True in values else False if all(v is False for v in values) else None

    def all_of(self) -> bool | None:
        """Value of the + terms from here: False if one is, True if all are, else None."""
        values = [self.single()]
        while self._take("+"):
            values.append(self.single())
        return False if False in values else True if all(values) else None

    def single(self) -> bool | None:
        """Value of one operand, negation or bracketed group; None for an operand with no value."""
        token = self.tokens[self.pos]
        self.pos += 1
        if token == "!":
            value = self.single()
            return None if value is None else not value
        if token == "[":
            value = self.any_of()
            self.pos += 1
            return value
        return _LITERALS.get(token.lower(), self.values.get(token))

    def _take(self, operator: str) -> bool:
        """Take the next token when it matches, reporting whether it did."""
        if self.pos < len(self.tokens) and self.tokens[self.pos] == operator:
            self.pos += 1
            return True
        return False


_LITERALS = {"false": False, "no": False, "true": True, "yes": True}


def info_name_sets(raw: dict) -> dict:
    """An infonames.json table with its name lists as sets, the shape `is_known_info` reads."""
    return {**raw, "categories": {c: set(v) for c, v in raw["categories"].items()},
            "listitem_aliases": set(raw["listitem_aliases"]), "platforms": set(raw["platforms"]),
            "players": {p: set(v) for p, v in raw["players"].items()}}


def split_info(operand: str) -> list[tuple[str, str]]:
    """Split an operand into lowercased `(name, params)` parts at top-level dots."""
    parts = []
    name, params, depth = "", "", 0
    for char in operand:
        if char == "(":
            depth += 1
            if depth == 1:
                continue
        elif char == ")" and depth:
            depth -= 1
            if not depth:
                continue
        elif char == "." and not depth:
            if name:
                parts.append((name.lower(), params))
            name, params = "", ""
            continue
        if depth:
            params += char
        else:
            name += char
    if name:
        parts.append((name.lower(), params))
    return parts


def operands(condition: str) -> list[str]:
    """Trimmed operands of a condition, cut at every operator."""
    return [op.strip() for op in re.split(r"[\[\]!+|]", condition) if op.strip()]


def is_known_info(operand: str, names: dict) -> bool:
    """Whether Kodi gives the operand an info id, params unchecked."""
    parts = [name for name, _ in split_info(operand)]
    if len(parts) == 1:
        return parts[0] in ("true", "false", "yes", "no")
    categories = names["categories"]
    if len(parts) == 2:
        category = "listitem" if parts[0] in names["listitem_aliases"] else parts[0]
        return parts[1] in categories.get(category, ())
    if len(parts) in (3, 4):
        return _known_nested(parts, names)
    return False


def _known_nested(parts: list[str], names: dict) -> bool:
    """Whether Kodi knows a three- or four-part info by its first three parts."""
    first, second, third = parts[:3]
    categories = names["categories"]
    if first == "system" and second == "platform":
        return third in names["platforms"]
    if first in names["players"] and second in ("position", "offset"):
        return third in names["players"][first]
    if first == "container" and (second == "listitem" or second in names["listitem_aliases"]):
        return third in categories["listitem"]
    if first == "control":
        return second in categories["control"]
    return False


_MACRO = re.compile(r"\$[A-Za-z]+\[[^\[\]]*\]")


def _blank_macros(condition: str) -> str:
    """Blank each macro, nested ones included, down to a bare `$`."""
    while True:
        blanked = _MACRO.sub("$", condition)
        if blanked == condition:
            return condition
        condition = blanked


def unknown_infos(condition: str, names: dict) -> list[str]:
    """Operands Kodi registers as info 0, which always read false; macro ones are left alone."""
    return [op for op in operands(_blank_macros(condition)) if "$" not in op and not is_known_info(op, names)]


def unknown_info_arguments(condition: str, names: dict) -> list[tuple[str, str]]:
    """Test and argument per String or Integer argument Kodi reads as an info it does not know."""
    found = []
    for op in operands(_blank_macros(condition)):
        parts = split_info(op)
        if len(parts) != 2 or parts[1][0] not in names["categories"].get(parts[0][0], ()):
            continue
        (category, _), (test, params) = parts
        found += [(op.split("(", 1)[0].strip(), a) for a in _info_arguments(category, test, params)
                  if a and "$" not in a and not is_known_info(a, names)]
    return found


def _arguments(params: str) -> list[str]:
    """Arguments of a test, cut at top-level commas, quotes stripped."""
    return [a[1:-1] if len(a) > 1 and a[0] == a[-1] == '"' else a for a in split_top_level_commas(params)]


def _info_arguments(category: str, test: str, params: str) -> list[str]:
    """Arguments a String or Integer test reads as infos, quotes stripped; none for other tests."""
    args = _arguments(params)
    if category == "string":
        return args[:1] if test == "isempty" or len(args) == 2 else []
    if category == "integer" and test != "valueof":
        # a leading number is the value itself, anything else names an info
        return [a for a in args[:2] if not re.match(r"-?\d", a)]
    return []


def _param_count(params: str) -> int:
    """How many params Kodi splits the text into: commas outside quotes and parentheses."""
    if not params.strip():
        return 0
    count, depth, quoted, escaped = 1, 0, False, False
    for char in params:
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif quoted:
            quoted = char != '"'
        elif char == '"':
            quoted = True
        elif char == "(":
            depth += 1
        elif char == ")" and depth:
            depth -= 1
        elif char == "," and not depth:
            count += 1
    return count


def miscounted_string_tests(condition: str, names: dict) -> list[tuple[str, str, int]]:
    """Operand, test and count per two-param String test given another count; Kodi reads info 0."""
    found = []
    for op in operands(_blank_macros(condition)):
        parts = split_info(op)
        if "$" in op or len(parts) != 2 or parts[0][0] != "string":
            continue
        (_, _), (test, params) = parts
        if test == "isempty" or test not in names["categories"].get("string", ()):
            continue
        count = _param_count(params)
        if count != 2:
            found.append((op, op.split("(", 1)[0].strip(), count))
    return found


def negation_of(condition: str) -> str:
    """The bracketed negation Kodi evaluates alongside `condition`."""
    return f"![{condition}]"


def probe_booleans(condition: str) -> list[str]:
    """The pair to send as `XBMC.GetInfoBooleans` params for `condition`."""
    return [condition, negation_of(condition)]


def read_probe(result, condition: str) -> str:
    """Turn a probe response into one of the STATE_* verdicts."""
    # both halves false: Kodi replaced a parse failure with false
    values = (result or {}).get("result")
    if not isinstance(values, dict):
        return STATE_OFFLINE

    direct = values.get(condition)
    if direct is None:
        return STATE_OFFLINE

    # these can disagree with their negation; the direct value is the one to trust
    if condition.strip().lower() in _PERMISSION_GATED:
        return STATE_TRUE if direct else STATE_FALSE

    negated = values.get(negation_of(condition))
    if negated is None:
        return STATE_OFFLINE
    if direct:
        return STATE_TRUE
    return STATE_FALSE if negated else STATE_INVALID
