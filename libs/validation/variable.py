"""Checks the variables a skin uses and defines."""

import os
import re
from ..utils.validation import (
    find_skinshortcuts_template,
    find_variable_definitions_in_skinshortcuts_template,
    find_variables_in_skinshortcuts_file,
    reference_issues,
    reference_summary,
    resolve_param_in_name,
    scanned,
    shadowed_issues,
    skinshortcuts_files,
)
from ..utils.expressions import bracket_body, builtin_calls
from ..utils.xml import blank_xml_comments

VAR_START = re.compile(r"\$(?:ESC)?VAR\[")


class ValidationVariable:
    """Checker for undefined, unused and shadowed variables."""

    def __init__(self, addon):
        self.addon = addon

    def check(self, progress_callback=None):
        """Check for undefined, unused or shadowed variables."""
        total_vars = sum(len(vars) for vars in self.addon.variable_map.values()) if hasattr(self.addon, 'variable_map') else 0
        total_files = sum(len(self.addon.window_files.get(f, [])) for f in self.addon.xml_folders)

        if progress_callback:
            progress_callback(f"Scanning {total_files} files for {total_vars} variables...")

        listitems = []
        for folder in self.addon.xml_folders:
            listitems.extend(self._folder_issues(folder, progress_callback))

        if progress_callback:
            progress_callback(reference_summary(listitems))
        return listitems

    def _folder_issues(self, folder, progress_callback):
        """Undefined, unused and shadowed variable issues for one xml folder."""
        known = set(self.addon.variable_map.get(folder, {}).keys())
        refs = self._window_refs(folder, known, progress_callback) + self._shortcut_refs(known)
        issues = reference_issues(self.addon, folder, "variable", refs, self._definitions(folder),
                                  defined=self._template_defined())
        return issues + shadowed_issues(self.addon, folder, ("variable",))

    def _window_refs(self, folder, known, progress_callback):
        """References in the folder's window files: $VAR uses and known names a SetProperty sets."""
        refs = []
        for xml_file in scanned(progress_callback, self.addon.window_files[folder]):
            path = os.path.join(self.addon.path, folder, xml_file)
            with open(path, encoding="utf8", errors="ignore") as f:
                content = f.read()
            for number, line in enumerate(blank_xml_comments(content).splitlines(), 1):
                refs += _var_refs(line, number, path)
                refs += _property_refs(line, number, path, known)
        return refs

    def _shortcut_refs(self, known):
        """References to known variables in the skin's shortcuts files."""
        return [{"line": 0, "type": "variable", "file": path, "name": name}
                for path in skinshortcuts_files(self.addon.path)
                for name in find_variables_in_skinshortcuts_file(path, known)]

    def _definitions(self, folder):
        """Variables the folder defines, each with its file and line."""
        return [{"name": name, "type": "variable", "file": file_path,
                 "line": node.sourceline if hasattr(node, 'sourceline') else 0}
                for name, (node, file_path) in self.addon.variable_map.get(folder, {}).items()]

    def _template_defined(self):
        """Variables the shortcuts template declares, which exist only at runtime."""
        template_path = find_skinshortcuts_template(self.addon.path)
        if not template_path:
            return set()
        return find_variable_definitions_in_skinshortcuts_template(template_path)


def _var_refs(line, number, path):
    """References each $VAR or $ESCVAR on the line makes, the name's $PARAM resolved."""
    refs = []
    for match in VAR_START.finditer(line):
        raw_name = bracket_body(line[match.start():])
        if raw_name:
            raw_name = raw_name.split(",")[0]
            refs.append({"line": number, "type": "variable", "file": path,
                         "name": resolve_param_in_name(raw_name), "raw_name": raw_name})
    return refs


def _property_refs(line, number, path, known):
    """References a SetProperty on the line makes by naming a known variable in its value."""
    # add-ons read a variable named in a property value back as $VAR[name]
    return [{"line": number, "type": "variable", "file": path, "name": name.strip()}
            for _name, args in builtin_calls(line, ("SetProperty",))
            for name in (args[1].split("|") if len(args) > 1 else ())
            if name.strip() in known]
