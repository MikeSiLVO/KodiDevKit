"""Issue building, id normalizing, and the lookups the checks share."""

import os
import re
import logging
from functools import lru_cache
from typing import Any, Callable

from .expressions import PARAM_PATTERN, resolve_params_in_text
from .xml import get_root_from_file

logger = logging.getLogger(__name__)
if not logger.handlers:
    logger.addHandler(logging.NullHandler())
logger.propagate = True


def is_runtime_generated_file(file_path):
    """True when the file is one an addon writes at runtime, so its contents are not the skin's."""
    if not file_path:
        return False

    filename = os.path.basename(file_path).lower()

    return filename.startswith('script-skinvariables-')


def normalize_control_id(control_id):
    """Strip leading zeros from a numeric id, since Kodi reads ids as ints; others pass through."""
    if not control_id or not isinstance(control_id, str):
        return control_id

    if not control_id.isdigit():
        return control_id

    normalized = control_id.lstrip('0') or '0'
    return normalized


def create_issue(message, file="", line=0, **kwargs):
    """Create an issue dict with the standard fields plus any extras."""
    issue = {
        "message": message,
        "file": file,
        "line": line,
    }
    issue.update(kwargs)
    return issue


def resolve_param_in_name(name, param_context=None, cache=None):
    """Resolve $PARAM in a name from the context, emptying unknown ones."""
    if not name or "$PARAM[" not in name:
        return name

    cache_key = None
    if cache is not None:
        cache_key = (name, frozenset(param_context.items()) if param_context else frozenset())
        if cache_key in cache:
            return cache[cache_key]

    def replace_param(match):
        param_name = match.group(1)
        if param_context and param_name in param_context:
            return param_context[param_name]
        return ''

    resolved = PARAM_PATTERN.sub(replace_param, name)

    if cache is not None and cache_key is not None:
        cache[cache_key] = resolved

    return resolved


def _forwarded(params, outer):
    """A call's params with $PARAM filled from the outer param set, a lone undefined one dropped."""
    if not any("$PARAM[" in value for value in params.values()):
        return params
    # a lone undefined $PARAM drops the <param>, leaving the include's default
    return {k: resolve_param_in_name(v, outer) for k, v in params.items()
            if resolve_params_in_text(v, outer)[1] != "SINGLE_UNDEFINED"}


class CallContexts:
    """Param sets each include of the folder is called with, through forwards and built names."""

    def __init__(self, addon, folder):
        if not addon._include_usages_built:
            addon.index_builder.build_include_usages()
        self.usages = addon.include_usages.get(folder, {})
        self._includes = getattr(addon, "include_map", {}).get(folder, {})
        self.contexts = {}
        self._fill()

    def for_include(self, name):
        """Param sets the include is called with, its defaults applied; empty when never called."""
        return list(self.contexts.get(name, {}).values())

    def _add(self, name, params):
        """Add the param set a call gives the include, its defaults under it; True when new."""
        filled = {**self._includes[name][1], **params} if name in self._includes else dict(params)
        key = frozenset(filled.items())
        bucket = self.contexts.setdefault(name, {})
        if key in bucket:
            return False
        bucket[key] = filled
        return True

    def _fill(self):
        """Fill each include's param sets from its calls, outer sets filling forwards and names."""
        self._add_outer_calls()
        inner = [(raw, usage) for raw, usages in self.usages.items() for usage in usages
                 if usage.get("enclosing")]
        read = [0] * len(inner)
        for _ in range(_FILL_PASSES):
            added = False
            for i, (raw, usage) in enumerate(inner):
                # only the param sets the outer include gained since the last pass are new here
                gained = list(self.contexts.get(usage["enclosing"], {}).values())[read[i]:]
                read[i] += len(gained)
                added |= self._add_forwarded(raw, usage["params"], gained)
            if not added:
                break
        # a call in an include nothing calls still names what it would pass
        for raw, usage in inner:
            if not self.contexts.get(usage["enclosing"]):
                self._add(raw, usage["params"])

    def _add_outer_calls(self):
        """Add the param set of each call that sits outside any include."""
        for raw, usages in self.usages.items():
            for usage in usages:
                if not usage.get("enclosing"):
                    # no param is defined outside an include; every $PARAM there is empty
                    self._add(resolve_param_in_name(raw), usage["params"])

    def _add_forwarded(self, raw, params, outers):
        """Add the param set a call in an include passes per outer set; True when any is new."""
        added = False
        for outer in outers:
            added |= self._add(resolve_param_in_name(raw, outer), _forwarded(params, outer))
        return added


def get_all_parameter_contexts(addon, folder):
    """Get every param set the folder's includes take, defaults applied, forwards filled."""
    seen = set()
    all_contexts = []
    for contexts in CallContexts(addon, folder).contexts.values():
        for key, context in contexts.items():
            if key not in seen:
                seen.add(key)
                all_contexts.append(context)
    all_contexts.append({})
    return all_contexts


# a call that keeps growing a value through its own include never settles
_FILL_PASSES = 25


_GENERATED_INCLUDE_FILE = re.compile(r'^script-.*-includes\.xml$', re.I)


def _kept_location(addon, folder, kind, name):
    """File and line of the definition Kodi kept for the name, or None."""
    if kind == "include":
        node, _params, path = addon.include_map[folder][name]
    elif kind in ("variable", "default"):
        table = addon.variable_map if kind == "variable" else addon.default_map
        node, path = table[folder][name]
    else:
        table = addon.constant_source_map if kind == "constant" else addon.expression_source_map
        return table[folder].get(name)
    return path, getattr(node, "sourceline", 0) or 0


# the Includes check reports the constants, expressions and defaults it loads beside includes
_SHADOWED_RULES = {
    "include": "includes.duplicate",
    "include without definition": "includes.no-definition",
    "variable": "variables.duplicate",
    "constant": "includes.duplicate-constant",
    "expression": "includes.duplicate-expression",
    "default": "includes.duplicate-default",
}


_REFERENCE_RULES = {
    "include": ("includes.undefined", "includes.unused"),
    "variable": ("variables.undefined", "variables.unused"),
}


def shadowed_issues(addon, folder, kinds):
    """Issues for the definitions Kodi drops: later duplicates, bodiless includes."""
    issues = []
    optional = getattr(addon, "conditional_files", {}).get(folder, set())
    for entry in getattr(addon, "shadowed_defs", {}).get(folder, []):
        kind, name = entry["kind"], entry["name"]
        if kind not in kinds:
            continue
        if kind == "include without definition":
            message = f"Include '{name}' has <param> but no <definition>, so Kodi ignores it"
        else:
            message = _duplicate_message(addon, folder, entry, optional)
            if message is None:
                continue
        issues.append(create_issue(message, file=entry["file"], line=entry["line"], type=kind, name=name,
                                   severity="error", rule=_SHADOWED_RULES[kind], subject=name))
    return issues


def _duplicate_message(addon, folder, entry, optional):
    """Message for a dropped duplicate; None when either file is conditional or generated."""
    kind, name = entry["kind"], entry["name"]
    kept = _kept_location(addon, folder, kind, name)
    sources = [entry["file"]] + ([kept[0]] if kept else [])
    if any(p in optional or _GENERATED_INCLUDE_FILE.match(os.path.basename(p)) for p in sources):
        return None
    where = f" ({os.path.basename(kept[0])}:{kept[1]})" if kept else ""
    return f"Duplicate {kind} '{name}': Kodi uses the first definition{where}"


def reference_issues(addon, folder, kind, refs, definitions, defined=(), skip=None):
    """Issues for references to undefined names and for definitions nothing references."""
    cache = {}
    contexts = None

    def param_names(raw):
        nonlocal contexts
        if "$PARAM[" not in raw:
            return []
        if contexts is None:
            contexts = get_all_parameter_contexts(addon, folder)
        return [resolve_param_in_name(raw, context, cache) for context in contexts]

    known = {d["name"] for d in definitions} | set(defined)
    referenced = set()
    issues = []
    for ref in refs:
        name = ref["name"]
        raw = ref.get("raw_name", name)
        resolved = param_names(raw)
        referenced.update(n for n in resolved if n)
        if skip and skip(name):
            continue
        referenced.add(name)
        if name in known or any(n in known for n in resolved):
            continue
        issues.append(_undefined_issue(ref, kind, raw, resolved))
    return issues + _unused_issues(kind, definitions, referenced, skip)


def _undefined_issue(ref, kind, raw, resolved):
    """Error row for a reference to an undefined name; a note when its $PARAM has call contexts."""
    label = kind.capitalize()
    message = f"{label} not defined: {raw}"
    if resolved:
        message += (
            f" -> Note: {label} contains $PARAM but doesn't resolve to any defined {kind} "
            f"in any usage context. Check {kind} definitions and parameter names.")
    return create_issue(message, file=ref["file"], line=ref["line"], name=ref["name"], type=kind,
                        severity="error", rule=_REFERENCE_RULES[kind][0], subject=raw)


def _unused_issues(kind, definitions, referenced, skip):
    """Error rows for the definitions no reference reached, skipped names left out."""
    issues = []
    for definition in definitions:
        name = definition["name"]
        if name in referenced or (skip and skip(name)):
            continue
        issues.append(create_issue(f"Unused {kind}: {name}", file=definition["file"],
                                   line=definition["line"], name=name, type=kind,
                                   severity="error", rule=_REFERENCE_RULES[kind][1], subject=name))
    return issues


def should_report_progress(count, total):
    """True when this count should be reported: the first ten, then every tenth or third."""
    if count <= 10:
        return True
    if total > 100:
        return count % 10 == 0
    return count % 3 == 0


def stage_progress(progress_callback, stage):
    """Callback reporting a count as "Checking fonts (3/40)...", None without a callback."""
    if not progress_callback:
        return None
    return lambda count, total: progress_callback(f"{stage} ({count}/{total})...")


def scanned(progress_callback, items, label: Callable[[Any], str] = str):
    """Yield each item, first reporting "Scanning Home.xml (3/40)..." at the counts to show."""
    for count, item in enumerate(items, 1):
        if progress_callback and should_report_progress(count, len(items)):
            progress_callback(f"Scanning {label(item)} ({count}/{len(items)})...")
        yield item


def reference_summary(issues):
    """Progress line ending a reference check: its issues, how many undefined, how many unused."""
    undefined = len([i for i in issues if "not defined" in i.get("message", "")])
    unused = len([i for i in issues if "Unused" in i.get("message", "")])
    return f"Complete: {len(issues)} issues ({undefined} undefined, {unused} unused)"


def deduplicate_issues(issues):
    """Deduplicate issues on file, line and message, keeping the first of each."""
    seen = set()
    result = []
    for issue in issues:
        key = (issue['file'], issue['line'], issue['message'])
        if key not in seen:
            seen.add(key)
            result.append(issue)
    return result


_FROM_INCLUDE = re.compile(r" \(from include '[^']*'\)$")
_EMPTY_ACTION = re.compile(r"Use 'noop' for an empty <(\w+)>$")


def merge_include_issues(issues):
    """Merge an include fault's per-call rows into one at its line, except a $PARAM a call fills."""
    sources = {}
    merged = {}
    result = []
    for issue in issues:
        message = _merged_message(issue, issue.pop("from_param", None), sources)
        if message is None:
            result.append(issue)
            continue
        key = (issue["include_file"], issue["include_line"], message)
        if key not in merged:
            merged[key] = (_merged_row(issue, *key), set())
            result.append(merged[key][0])
        group, calls = merged[key]
        calls.add((issue.get("call_file") or issue.get("file"), issue.get("line")))
        if issue.get("severity") == "error":
            group["severity"] = "error"
    return _counted_groups(result, merged)


def _source_line(sources, path, line):
    """Text of the file's line, empty past its end; each file read once into the cache."""
    if path not in sources:
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                sources[path] = f.read().splitlines()
        except OSError:
            sources[path] = []
    text = sources[path]
    return text[line - 1] if 0 < line <= len(text) else ""


def _merged_message(issue, from_param, sources):
    """Message an include fault's row merges under; None for a row that stays at its call."""
    inc_file, inc_line = issue.get("include_file"), issue.get("include_line")
    message = _FROM_INCLUDE.sub("", issue["message"])
    empty_action = _EMPTY_ACTION.match(message)
    line_text = _source_line(sources, inc_file, inc_line) if inc_file and inc_line else ""
    # an empty action's $PARAM is the one in its text, not one in its condition
    param = PARAM_PATTERN.search(line_text.split(">", 1)[-1] if empty_action else line_text)
    if from_param is None:
        # a check that names no part of the element goes by any $PARAM on its line
        from_param = bool(param) and not empty_action
    # a $PARAM value is written at the call site, the line to fix, unless no call passes one
    if not (inc_file and inc_line) or from_param:
        return None
    if param and empty_action:
        return (f"<{empty_action.group(1)}> is empty where a call passes no {param.group(1)}; "
                f"give the {param.group(1)} param a default of noop")
    return message


def _merged_row(issue, inc_file, inc_line, message):
    """Row for a fault at the include's line, keeping the call it came from."""
    row = {k: v for k, v in issue.items() if k not in ("include_file", "include_line")}
    row.update(file=inc_file, filename=os.path.basename(inc_file), line=inc_line, message=message,
               call_file=issue.get("call_file") or issue.get("file"), call_line=issue.get("line"))
    return row


def _counted_groups(result, merged):
    """Rows minus merged ones a direct row repeats; each other merged row names its window count."""
    direct = {(i["file"], i["line"], i["message"]) for i in result if "call_line" not in i}
    dropped = set()
    for key, (group, calls) in merged.items():
        if key in direct:
            dropped.add(id(group))
            continue
        count = len({path for path, _line in calls})
        group["message"] = (f"{group['message']} (include '{group['include_name']}', "
                            f"in {count} window{'' if count == 1 else 's'})")
    return [issue for issue in result if id(issue) not in dropped]



def resolve_include_content(inc, resolve_callback=None):
    """Resolve the include body with its own default params substituted."""
    if resolve_callback:
        return resolve_callback(inc)

    content = inc.get("content") or ""
    if not content:
        return ""

    params = getattr(inc, "params", None) or {}
    try:
        resolved_text, _ = resolve_params_in_text(content, params, escape=True)
        return resolved_text
    except Exception:
        logger.debug("Failed to resolve params for include %s", getattr(inc, "name", "<unknown>"))
        return content


@lru_cache(maxsize=128)
def _get_font_name_pattern(font_name):
    """Cached regex matching a <name> element holding that font name."""
    return re.compile(r"<name>\s*%s\s*</name>" % re.escape(font_name), re.I)


def find_font_line_in_include(inc, font_name):
    """Line of the <font> block defining that font, or the include's own line if not found."""
    path = (inc.get("file") or "").strip()
    if not path or not os.path.isfile(path):
        return int(inc.get("line") or 1)

    try:
        with open(path, encoding="utf8", errors="ignore") as f:
            lines = list(f)
        start = max(int(inc.get("line") or 1) - 1, 0)
        found = _font_block_line(lines, start, _get_font_name_pattern(font_name))
        if found is not None:
            return found
    except Exception:
        pass

    return int(inc.get("line") or 1)


def _font_block_line(lines, start, pattern):
    """Line of the <font> opening above the first matching line, else of that line; None if none."""
    for i in range(start, len(lines)):
        if pattern.search(lines[i]):
            j = i
            while j >= 0 and "<font" not in lines[j].lower():
                j -= 1
            return (j if j >= 0 else i) + 1
    return None


def is_runtime_placeholder(text):
    """True when the text holds a placeholder only the running addon can fill in."""
    upper = text.upper()
    return "$SKINSHORTCUTS" in upper or "$PROPERTY[" in upper


# Kodi 22 and newer get Skin Shortcuts 3 from the Kodi repo, older releases version 2
SKINSHORTCUTS_3_SINCE_RELEASE = "piers"
_NOT_IN_NAME = re.compile(r"[^\w.-]+")


def skinshortcuts_mismatch(addon):
    """Import line and message when the release's Skin Shortcuts cannot serve the skin, or None."""
    node = addon.root.find("requires/import[@addon='script.skinshortcuts']")
    if node is None:
        return None
    release = addon.release_label(addon.api_version)
    names = {os.path.basename(path) for path in skinshortcuts_files(addon.path)}
    if addon.targets_release(SKINSHORTCUTS_3_SINCE_RELEASE):
        if names & {"menus.xml", "views.xml"}:
            return None
        return node.sourceline, (f"{release} gets Skin Shortcuts 3, which builds no menus or widgets for this skin: "
                                 f"shortcuts/ has neither menus.xml nor views.xml")
    version = node.get("version")
    if (addon._safe_version_tuple(version) or ()) >= (3,):
        problem = f"so the import of version {version} cannot be met and the skin does not install"
    elif _only_skinshortcuts_3_files(names):
        problem = "which reads none of the skin's shortcuts files; they are all for version 3"
    else:
        return None
    newer = next(item for item in addon.RELEASES if item["name"] == SKINSHORTCUTS_3_SINCE_RELEASE)
    return node.sourceline, (f"{release} gets Skin Shortcuts 2, {problem}. A skin only for {newer['label']} or newer "
                             f"should import xbmc.gui {newer['gui_version']}")


def _only_skinshortcuts_3_files(names):
    """True when the shortcuts file names hold version 3 files and none version 2 reads."""
    old = {name for name in names if name in ("template.xml", "overrides.xml") or name.endswith(".DATA.xml")}
    return bool(names & {"menus.xml", "views.xml", "templates.xml"}) and not old


def _template_names(addon):
    """File names of the Skin Shortcuts template the release reads, then the one it does not."""
    newer = addon.targets_release(SKINSHORTCUTS_3_SINCE_RELEASE)
    return ("templates.xml", "template.xml") if newer else ("template.xml", "templates.xml")


def skinshortcuts_templates(addon):
    """Paths of the templates that count: the one the release reads, or all on a mismatch."""
    names = _template_names(addon)
    paths = [os.path.join(addon.path, "shortcuts", name)
             for name in (names if skinshortcuts_mismatch(addon) else names[:1])]
    return [path for path in paths if os.path.isfile(path)]


def unread_template_uses(addon, names):
    """Why a use in the template the release does not read is lost, per given name used there."""
    read, unread = _template_names(addon)
    path = os.path.join(addon.path, "shortcuts", unread)
    root = None if path in skinshortcuts_templates(addon) else _shortcuts_root(path)
    if root is None:
        return {}
    texts = root.xpath(".//text() | .//@content | .//@include")
    words = {word for text in texts if not is_runtime_placeholder(text) for word in _NOT_IN_NAME.split(text)}
    version = 3 if read == "templates.xml" else 2
    return dict.fromkeys(words & names, f"shortcuts/{unread} names it, but {addon.release_label(addon.api_version)} "
                                        f"gets Skin Shortcuts {version}, which reads {read} instead")


def skinshortcuts_files(addon_path):
    """Every xml file in the shortcuts folder, all of which feed the generated includes."""
    folder = os.path.join(addon_path, "shortcuts")
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return []
    return [os.path.join(folder, name) for name in names if name.lower().endswith(".xml")]


def _shortcuts_root(path):
    """Root of a shortcuts file, or None when it is missing or cannot be parsed."""
    return get_root_from_file(path) if os.path.isfile(path) else None


def find_includes_in_skinshortcuts_template(template_path, known_include_names):
    """Known include names in the shortcuts template's text or content and include attributes."""
    root = _shortcuts_root(template_path)
    if root is None:
        return set()

    referenced = set()
    try:
        for text in root.xpath(".//text()"):
            stripped = text.strip()
            if stripped and not is_runtime_placeholder(stripped):
                referenced.update(name for name in known_include_names if name in stripped)
        for attr in ("content", "include"):
            values = (elem.get(attr, "") for elem in root.xpath(f".//*[@{attr}]"))
            referenced.update(value for value in values
                              if value and not is_runtime_placeholder(value) and value in known_include_names)
    except Exception:
        logger.exception("Error parsing SkinShortcuts template at %s", template_path)

    return referenced


_VAR_NAME = re.compile(r"\$(?:ESC)?VAR\[(.*?)\]", re.IGNORECASE)


def _known_variables(text, known_variable_names):
    """Yield each known name a $VAR or $ESCVAR uses, placeholders left out."""
    for match in _VAR_NAME.finditer(text):
        name = match.group(1).split(",")[0]
        if not is_runtime_placeholder(name) and name in known_variable_names:
            yield name


def find_variables_in_skinshortcuts_file(path, known_variable_names):
    """Known variable names a shortcuts file refers to, in text or in an attribute."""
    root = _shortcuts_root(path)
    if root is None:
        return set()

    referenced = set()
    try:
        for text in root.xpath(".//text()"):
            referenced.update(_known_variables(text.strip(), known_variable_names))
        for elem in root.iter():
            for value in elem.attrib.values():
                referenced.update(_known_variables(value, known_variable_names))
    except Exception:
        logger.exception("Error parsing SkinShortcuts file for variables at %s", path)

    return referenced


def find_variable_definitions_in_skinshortcuts_template(template_path):
    """Variable names the shortcuts template declares, which count as defined for the skin."""
    root = _shortcuts_root(template_path)
    if root is None:
        return set()

    defined = set()
    try:
        for var_elem in root.iter("variable"):
            name = var_elem.get("name", "").strip()
            if name and not is_runtime_placeholder(name):
                defined.add(name)
    except Exception:
        logger.exception("Error scanning variable definitions in %s", template_path)

    return defined
