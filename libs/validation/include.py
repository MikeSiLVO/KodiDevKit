"""Checks the includes a skin calls and defines, and the include files it names."""

import os
import posixpath
import re

from ..utils.validation import (
    CallContexts,
    create_issue,
    deduplicate_issues,
    reference_issues,
    reference_summary,
    resolve_param_in_name,
    scanned,
    shadowed_issues,
    skinshortcuts_mismatch,
    skinshortcuts_templates,
    skinshortcuts_words,
    unread_template_uses,
)
from ..utils.files import folder_entries, is_inside, miscased_name
from ..utils.xml import get_params, get_root_from_file
from ..utils.expressions import resolve_params_in_text
from ..utils.infobool import static_value
from .constants import SEVERITY_ERROR

# what each script's names and files start with, to name it to a skin that does not import it
SCRIPT_NAMES = re.compile(r"(?:script-)?(skinshortcuts|skinvariables|skinviewtypes)-")


def resolve_include_file(addon, folder, filename):
    """Resolve the path an `<include file>` opens, and the real name when only its case differs."""
    # Kodi opens the joined path with no case fallback; case matters on Linux
    parts = posixpath.normpath(filename).split("/")
    default = getattr(addon, "default_xml_folder", None)
    ordered = [folder] + ([default] if default and default != folder else [])
    near = None
    for name in ordered:
        base = os.path.join(addon.path, name)
        actual = _case_walk(base, parts)
        if actual is None:
            continue
        if actual == parts:
            return os.path.join(base, *actual), None
        if near is None:
            near = "/".join(actual)
    return None, near


def _not_imported(addon, name):
    """Why a script's own name or file is missing when addon.xml does not import it, else empty."""
    found = SCRIPT_NAMES.match(name)
    script = "script.skinshortcuts" if found and found.group(1) == "skinshortcuts" else "script.skinvariables"
    if not found or addon.root.find(f"requires/import[@addon='{script}']") is not None:
        return ""
    return f"; {script} writes it, but addon.xml does not import that add-on"


def _resource_problem(addon, ref, called):
    """Why Kodi loads nothing from a resource file; None if it does or, with a notice, unknown."""
    if not called:
        return (f"Include file '{ref}' loads nothing under <includes>; Kodi takes resource:// only in an include "
                f"call, such as <include file=\"{ref}\">Name</include>")
    if not addon.targets_release("piers"):
        return f"Include file '{ref}' needs {addon.release_label('piers')}; {addon.release_label(addon.api_version)} loads nothing from it"
    path = addon.resource_file(ref)
    if path:
        return None if os.path.isfile(path) else f"Missing include file '{ref}'"
    addon.add_notice(f"{ref.split('/')[2]} is not installed beside the skin or under kodi_path or userdata_folder, "
                     f"so {ref} and the includes called from it were not checked")
    return None


def check_include_file_ref(addon, folder, ref, called=False):
    """Check an `<include file>`: an issue without a line if it can't load, a notice if unknown."""
    ref = (ref or "").strip()
    if not ref or "$" in ref:
        return None

    if ref.startswith("resource://"):
        problem = _resource_problem(addon, ref, called)
        return create_issue(problem, name=ref, identifier=ref, type="include", severity=SEVERITY_ERROR,
                            rule="xml.missing-include-file", subject=ref) if problem else None

    path, actual = resolve_include_file(addon, folder, ref)
    script = addon.generated.script_of(ref)
    if script and not path:
        addon.add_notice(f"{ref} is not in this copy of the skin; {script} writes it when Kodi runs, so its contents "
                         f"were not checked")
        return None
    if path:
        root = get_root_from_file(path)
        if root is None or root.tag.lower() == "includes":
            return None
        rule, message = ("xml.missing-include-file",
                         f"Include file '{ref}' has the root <{root.tag}>, not <includes>, so Kodi loads nothing from it")
    elif not is_inside(os.path.join(addon.path, folder, ref), addon.path):
        rule, message = "xml.include-file-outside", f"Include file '{ref}' is outside the skin folder, so it never ships with the skin"
    elif actual:
        rule, message = "xml.include-file-case-mismatch", f"Case mismatch for '{ref}' (actual '{actual}')"
    else:
        rule, message = "xml.missing-include-file", f"Missing include file '{ref}'{_not_imported(addon, ref)}"
    return {
        'name': ref,
        'identifier': ref,
        'type': 'include',
        'message': message,
        'severity': SEVERITY_ERROR,
        'rule': rule,
        'subject': ref,
    }


def _padded_name_issue(name, path, line):
    """Issue for an include call with spaces or line breaks around its name, or None."""
    if name == name.strip():
        return None
    return {
        'name': name.strip(), 'type': 'include', 'file': path, 'line': line,
        'message': f"Include '{name.strip()}' has spaces or line breaks around its name; "
                   f"Kodi keeps them and finds no include by that name",
        'severity': SEVERITY_ERROR, 'rule': "includes.undefined", 'subject': name.strip(),
    }


def _named_calls(nodes, path):
    """Include calls as (node, name) pairs, blank names skipped, padded ones as issues instead."""
    named, issues = [], []
    for node in nodes:
        name = node.get("content") or node.text or ""
        if not name.strip():
            continue
        padded = _padded_name_issue(name, path, node.sourceline)
        if padded:
            issues.append(padded)
        else:
            named.append((node, name))
    return named, issues


def _nested_call_name(inc_tag, params):
    """Name a nested call resolves to; None if padded, $INFO/$VAR or unresolved."""
    inc_name = inc_tag.text if (inc_tag.text or "").strip() else inc_tag.get("content")
    # a padded name is reported where the call is written
    if not inc_name or inc_name != inc_name.strip() or inc_name.startswith(("$INFO", "$VAR")):
        return None
    resolved_name, status = resolve_params_in_text(inc_name, params)
    if (status in ("ALL_RESOLVED", "NO_PARAMS") and resolved_name
            and not resolved_name.startswith("$") and "$PARAM[" not in resolved_name):
        return resolved_name
    return None


def _call_graph(includes):
    """Calls each include makes to another as (callee, line, file), minus ones that may not run."""
    calls = {}
    for name, (node, _params, file_path) in includes.items():
        body = node.find("definition")
        calls[name] = [
            (callee, call.sourceline or 0, file_path)
            for call in (body if body is not None else node).iter("include")
            for callee in [call.get("content") or call.text or ""]
            if callee in includes and "name" not in call.attrib
            # a param in the condition can leave it empty in the nested copy, ending the loop
            and "$PARAM[" not in (call.get("condition") or "")
            and static_value(call.get("condition") or "true") is not False]
    return calls


def _case_walk(base, parts):
    """On-disk names along a path, each exact else matched ignoring case; None if one is absent."""
    current, actual = base, []
    for part in parts:
        entries = folder_entries(current)
        match = part if part in entries else next((e for e in entries if e.lower() == part.lower()), None)
        if match is None:
            return None
        actual.append(match)
        current = os.path.join(current, match)
    return actual


class ValidationInclude:
    """Checker for include faults, a misnamed Includes.xml and an unfit Skin Shortcuts version."""

    def __init__(self, addon):
        self.addon = addon

    def _explain_undefined(self, issues):
        """Explain in each undefined script-written name's message why no script defines it."""
        for issue in issues:
            if issue["rule"] != "includes.undefined":
                continue
            reason = _not_imported(self.addon, issue["subject"])
            if not reason and issue["subject"].startswith("skinshortcuts-"):
                reason = "; no menu or template in shortcuts/ gives an include of that name"
            issue["message"] += reason

    def _cycle_issues(self, folder):
        """Issues for includes that reach themselves through calls, which Kodi expands forever."""
        includes = self.addon.include_map.get(folder, {})
        calls = _call_graph(includes)
        issues, seen, done = [], set(), set()

        def visit(name, path):
            for callee, line, file_path in calls[name]:
                if callee in path:
                    loop = path[path.index(callee):] + [callee]
                    if frozenset(loop) not in seen:
                        seen.add(frozenset(loop))
                        issues.append({
                            'name': callee, 'type': 'include', 'file': file_path, 'line': line,
                            'message': f"Include '{callee}' reaches itself ({' > '.join(loop)}), so Kodi "
                                       f"never finishes loading a window that uses it",
                            'severity': SEVERITY_ERROR, 'rule': "includes.cycle", 'subject': " > ".join(loop),
                        })
                elif callee not in done:
                    visit(callee, path + [callee])
            done.add(name)

        for name in includes:
            if name not in done:
                visit(name, [name])
        return issues

    def _misnamed_includes_xml(self, folder, default):
        """Issue for an Includes.xml written in another case outside the default folder, or None."""
        folder_path = os.path.join(self.addon.path, folder)
        actual = miscased_name(folder_path, "Includes.xml")
        # Kodi opens the default folder's copy whatever its case
        if not actual or folder == default:
            return None
        if default is None:
            effect = "Kodi does not load it on Linux"
        else:
            fallback = f"the {default} folder's" if default else "the add-on root's"
            effect = f"on Linux Kodi loads {fallback} Includes.xml in its place"
        return {
            'name': actual,
            'type': 'include',
            'file': os.path.join(folder_path, actual),
            'line': 1,
            'message': f"{actual} must be named Includes.xml; {effect}",
            'severity': SEVERITY_ERROR,
            'rule': "includes.misnamed-includes-xml",
            'subject': actual,
        }

    def _window_refs(self, folder, progress_callback):
        """References and padded-name issues for window include calls, nested ones included."""
        refs, issues = [], []
        for xml_file in scanned(progress_callback, self.addon.window_files[folder]):
            path = os.path.join(self.addon.path, folder, xml_file)
            root = get_root_from_file(path)
            if root is None:
                continue
            named, padded = _named_calls(root.xpath(".//include[not(@name)]"), path)
            issues += padded
            for node, name in named:
                resolved_name = resolve_param_in_name(name)
                # a name made only of $PARAM still counts its values as used
                if resolved_name.strip() or "$PARAM[" in name:
                    refs.append({"line": node.sourceline, "type": node.tag, "file": path,
                                 "name": resolved_name, "raw_name": name})
            for call in root.iter("include"):
                refs.extend(self._nested_refs(folder, call))
        return refs, issues

    def _nested_refs(self, folder, call):
        """References for the include calls in the body of the include a window's call names."""
        if "name" in call.attrib or "file" in call.attrib:
            return []
        include_name = call.get("content") or call.text or ""
        if not include_name or include_name.startswith("$"):
            return []
        entry = self.addon.include_map.get(folder, {}).get(resolve_param_in_name(include_name))
        if entry is None:
            return []
        node, params, file_path = entry
        definition = node.find("definition")
        body = definition if definition is not None else node
        call_params = get_params(call, "value") if "content" in call.attrib else {}
        merged_params = {**(params or {}), **call_params}
        refs = []
        for inc_tag in body.findall(".//include"):
            name = _nested_call_name(inc_tag, merged_params)
            if name:
                refs.append({"line": inc_tag.sourceline, "type": "include", "file": file_path, "name": name})
        return refs

    def _font_refs(self, folder, progress_callback):
        """References and padded-name issues for the include calls in the folder's Font.xml."""
        refs, issues = [], []
        for fname in ("Font.xml", "font.xml"):
            font_path = os.path.join(self.addon.path, folder, fname)
            if not os.path.isfile(font_path):
                continue
            if progress_callback:
                progress_callback(f"Checking fontsets in {fname}...")
            root = get_root_from_file(font_path)
            if root is None:
                continue
            named, padded = _named_calls(root.iter("include"), font_path)
            issues += padded
            refs += [{"line": node.sourceline, "type": "include", "file": font_path, "name": name}
                     for node, name in named]
        return refs, issues

    def _template_refs(self, folder, progress_callback):
        """References for the folder's includes named in the skinshortcuts templates that count."""
        templates = skinshortcuts_templates(self.addon)
        if templates and progress_callback:
            progress_callback("Checking SkinShortcuts template...")
        known_includes = set(self.addon.include_map.get(folder, {}).keys())
        return [{"line": 0, "type": "include", "file": path, "name": inc_name} for path in templates
                for inc_name in skinshortcuts_words(path) & known_includes]

    def _unread_param_uses(self, folder, names):
        """Why passing an include's name to a param nothing reads is lost, per given name passed."""
        includes = self.addon.include_map[folder]
        lost = {}
        for target, contexts in CallContexts(self.addon, folder).contexts.items():
            passed = {(param, value) for context in contexts.values() for param, value in context.items()
                      if value in names}
            if not passed or target not in includes:
                continue
            defaults = includes[target][1]
            read = {param for param, _default, direct, forwards in self.addon.include_params(folder, target)
                    if direct or forwards}
            for param, value in sorted(passed):
                if param not in read and defaults.get(param) != value:
                    lost.setdefault(value, f"it is passed as {param} to {target}, which never reads that param")
        return lost

    def _explain_unused(self, folder, issues):
        """Explain in each unused include's message the use that does not count, if there is one."""
        unused = {issue["name"]: issue for issue in issues if issue["rule"] == "includes.unused"}
        if not unused:
            return
        names = set(unused)
        reasons = {**unread_template_uses(self.addon, names), **self._unread_param_uses(folder, names)}
        for name, reason in reasons.items():
            unused[name]["message"] += f"; {reason}"

    def _skinshortcuts_issues(self):
        """Issue for a skin its release's Skin Shortcuts version cannot serve."""
        mismatch = skinshortcuts_mismatch(self.addon)
        if not mismatch:
            return []
        line, message = mismatch
        return [create_issue(message, file=self.addon.xml_file, line=line, type="include", name="script.skinshortcuts",
                             severity=SEVERITY_ERROR, rule="includes.skinshortcuts-version",
                             subject="script.skinshortcuts")]

    def _folder_issues(self, folder, default, progress_callback):
        """Issues for one folder: Includes.xml name, padded calls, references, shadows, loops."""
        issues = []
        misnamed = self._misnamed_includes_xml(folder, default)
        if misnamed:
            issues.append(misnamed)
        window_refs, window_padded = self._window_refs(folder, progress_callback)
        font_refs, font_padded = self._font_refs(folder, progress_callback)
        refs = window_refs + font_refs + self._template_refs(folder, progress_callback)
        issues += window_padded + font_padded
        include_definitions = [
            {"name": name, "type": "include", "file": file_path, "line": node.sourceline or 0}
            for name, (node, _params, file_path) in self.addon.include_map.get(folder, {}).items()
        ]
        issues.extend(reference_issues(
            self.addon, folder, "include", refs, include_definitions,
            skip=lambda name: not name.strip() or name.startswith("$") or name in self.addon.unloaded_names))
        self._explain_undefined(issues)
        self._explain_unused(folder, issues)
        issues.extend(shadowed_issues(
            self.addon, folder,
            ("include", "include without definition", "constant", "expression", "default")))
        issues.extend(self._cycle_issues(folder))
        return issues

    def check(self, progress_callback=None):
        """Check the includes' references, shadows and loops, Includes.xml and Skin Shortcuts."""
        total_includes = sum(len(self.addon.include_map.get(f, {})) for f in self.addon.xml_folders)
        total_files = sum(len(self.addon.window_files.get(f, [])) for f in self.addon.xml_folders)
        if progress_callback:
            progress_callback(f"Scanning {total_files} files for {total_includes} includes...")

        listitems = self._skinshortcuts_issues()
        default = getattr(self.addon, "default_xml_folder", None)
        for folder in self.addon.xml_folders:
            listitems.extend(self._folder_issues(folder, default, progress_callback))

        if progress_callback:
            progress_callback(reference_summary(listitems))
        return deduplicate_issues(listitems)
