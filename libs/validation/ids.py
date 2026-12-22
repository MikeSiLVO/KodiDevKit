"""Checks every control and window id a skin refers to against the ids it defines."""

from __future__ import annotations

import os
import logging

from ..skin.index import is_custom_window_file
from ..utils.validation import deduplicate_issues
from .constants import SEVERITY_ERROR, SEVERITY_WARNING

logger = logging.getLogger(__name__)


def _in_ranges(ref_id, ranges):
    """True when the id falls in one of the window's runtime id ranges."""
    if not ref_id.isdigit():
        return False
    number = int(ref_id)
    return any(low <= number and (high is None or number <= high) for low, high in ranges)


def _issue(found, ref_id, file, line):
    """Issue row for a rule and message about the id; the use-name rule is the one warning."""
    rule, message = found
    return {"message": message, "file": file, "line": line,
            "severity": SEVERITY_WARNING if rule == "ids.use-name" else SEVERITY_ERROR,
            "rule": rule, "subject": ref_id}


class _ControlScope:
    """Scope for the control ids one xml folder's window files refer to."""

    def __init__(self, index, folder, window_controls, modeless, dialogs):
        self.window_controls = window_controls
        self.modeless = modeless
        self.dialogs = dialogs
        self.builtin_controls = index.get('builtin_controls', {})
        self.builtin_ranges = index.get('builtin_ranges', {})
        self.builtin_files = index.get('builtin_filename_map', {})
        self.defined = set(index.get('ids_defined', {}).get(folder, {}))
        for ids in window_controls.values():
            self.defined |= ids
        for ids in self.builtin_controls.values():
            self.defined |= set(ids)
        self.view_ids = {view_id for views in index.get('view_ids', {}).values() for view_id in views}
        # shared files, non-window roots and unexpanded windows have no control scope of their own
        self.unscoped = (set(index.get('include_files', {}).get(folder, []))
                         | index.get('non_window_files', {}).get(folder, set())
                         | index.get('unexpanded_files', {}).get(folder, set()))

    def finding(self, ref_id, usage, name):
        """Rule and message for a control id the window file cannot reach; None when it can."""
        if self._reaches(ref_id, usage, name):
            return None
        if ref_id not in self.defined:
            return "ids.undefined-control", f"Control ID {ref_id} not defined"
        # a dialog leaves the stack before its onunload runs
        unload_below = usage.get('unload') and name in self.dialogs
        if (usage.get('context') != 'navigation'
                and (name in self.modeless or usage.get('after_switch') or unload_below)):
            # Kodi resolves it in the topmost modal dialog or the active window
            return None
        return "ids.out-of-scope", f"Control ID {ref_id} not defined in {name}'s scope"

    def _reaches(self, ref_id, usage, name):
        """True when file is unscoped, or its window, Kodi or an IsVisible/HasFocus view has it."""
        window = self.builtin_files.get(name.lower())
        return (name in self.unscoped
                or ref_id in self.window_controls.get(name, set())
                or ref_id in self.builtin_controls.get(window, ())
                or _in_ranges(ref_id, self.builtin_ranges.get(window, ()))
                or (usage.get('context') in ('Control.IsVisible', 'Control.HasFocus')
                    and ref_id in self.view_ids))


class ValidationIds:
    """Checker for undefined ids, core window ids used by number, and windows Kodi will not load."""

    def __init__(self, addon, window_ids, window_names, validation_index=None,
                 window_filenames=(), modeless_ids=(), dialog_ids=()):
        self.addon = addon
        self.window_ids = window_ids
        self.window_names = window_names
        self.window_filenames = window_filenames
        self.modeless_ids = modeless_ids
        self.dialog_ids = dialog_ids
        self._validation_index = validation_index

    def _window_ref_message(self, ref_id, window_ids_in_skin, usage_file):
        """Rule and message for a bad window id reference, or None for a fine one."""
        if ref_id in window_ids_in_skin:
            return None
        # Kodi reads any id up to 9999 as an offset from the home window
        full_id = str(int(ref_id) + 10000) if ref_id.isdigit() and int(ref_id) <= 9999 else ref_id
        if full_id in window_ids_in_skin:
            return None
        if full_id not in self.window_ids:
            # an addon window can open the active skin's own windows
            return None if self.addon.type == "python" else (
                "ids.undefined-window", f"Window ID not defined: {ref_id}")
        name = self.window_names[self.window_ids.index(full_id)]
        if not name or "script-skinshortcuts-includes.xml" in usage_file.replace("\\", "/").lower():
            return None
        return "ids.use-name", f"Window id {ref_id} works, but its name {name} is preferred"

    def _custom_window_issues(self, folder, custom_windows):
        """Custom windows Kodi refuses to load, or whose id sits outside the reviewed range."""
        issues = []
        by_id = {}
        for window_file, window_id in sorted(custom_windows.items()):
            path = os.path.join(self.addon.path, folder, window_file)
            if window_id is None or window_id.startswith("root:"):
                if window_id is None:
                    issues.append((path, "Custom window has no id, so Kodi does not load it", SEVERITY_ERROR,
                                   "ids.custom-window-no-id", ""))
                else:
                    issues.append((path, f"Custom window root is <{window_id[5:]}>, not <window>, so Kodi does "
                                         f"not load it", SEVERITY_ERROR, "ids.custom-window-root", window_id[5:]))
                continue
            by_id.setdefault(window_id, []).append(window_file)
            full_id = str(int(window_id) + 10000)
            if full_id in self.window_ids:
                name = self.window_names[self.window_ids.index(full_id)] or full_id
                issues.append((path, f"Custom window id {window_id} is Kodi's {name} window, so Kodi "
                                     f"does not load it", SEVERITY_ERROR, "ids.custom-window-taken", window_id))
            elif not 1100 <= int(window_id) <= 1199:
                issues.append((path, f"Custom window id {window_id} is outside 1100-1199", SEVERITY_WARNING,
                               "ids.custom-window-range", window_id))
        for window_id, files in by_id.items():
            for window_file in files if len(files) > 1 else ():
                others = ", ".join(f for f in files if f != window_file)
                issues.append((os.path.join(self.addon.path, folder, window_file),
                               f"Custom window id {window_id} is also used by {others}; Kodi loads one",
                               SEVERITY_ERROR, "ids.custom-window-shared", window_id))
        return [{"message": m, "file": p, "line": 1, "severity": sev, "rule": rule, "subject": subject}
                for p, m, sev, rule, subject in issues]

    def _window_name_message(self, name):
        """Rule and message for a window name Kodi does not know, or None when it does."""
        key = name.lower()
        if key.endswith(".xml"):
            key = key[:-4]
        if len(key) > 6 and key.startswith("window"):
            key = key[6:]
        if key.startswith("my"):
            key = key[2:]
        if key.isdigit() or key in {n.lower() for n in self.window_names if n}:
            return None
        return "ids.unknown-window-name", f"Window name not recognized by Kodi: {name}"

    def _modeless_files(self, custom, window_files):
        """Window files Kodi may open modeless; addon windows count, since their type is unknown."""
        kodi_names = {name.lower() for name in self.window_filenames if name}
        modeless_names = {name.lower() for name, wid in zip(self.window_filenames, self.window_ids)
                          if name and wid in self.modeless_ids}
        return {f for f in window_files
                if f in custom or f.lower() in modeless_names
                or (f.lower() not in kodi_names and not is_custom_window_file(f))}

    def check(self, progress_callback=None):
        """Check id references, window names and custom windows, one issue row per problem."""
        index = self._validation_index
        if not index:
            return []
        total_ids = sum(len(ids) for ids in index.get('ids_defined', {}).values())
        total_files = sum(len(files) for files in index.get('window_includes', {}).values())

        if progress_callback:
            progress_callback(f"Checking {total_ids} control/window IDs in {total_files} files...")

        listitems = []
        for folder in self.addon.xml_folders:
            listitems.extend(self._custom_window_issues(folder, index.get('custom_windows', {}).get(folder, {})))
            listitems.extend(self._reference_issues(index, folder))
        return deduplicate_issues(listitems)

    def _reference_issues(self, index, folder):
        """Rows for the folder's bad window, window name and control id references."""
        skin_windows = index.get('window_ids', {}).get(folder, [])
        scope = self._control_scope(index, folder)
        folder_path = os.path.join(self.addon.path, folder)
        rows = []
        for ref_id, usages in index.get('ids_referenced', {}).get(folder, {}).items():
            for usage in usages:
                usage_file = usage.get('file', '')
                if usage['type'] == 'window':
                    found = self._window_ref_message(ref_id, skin_windows, usage_file)
                elif usage['type'] == 'window_name':
                    found = self._window_name_message(ref_id)
                elif not ref_id:
                    continue
                else:
                    found = scope.finding(ref_id, usage, os.path.relpath(usage_file, folder_path))
                if found:
                    rows.append(_issue(found, ref_id, usage_file, usage.get('line', 0)))
        return rows

    def _control_scope(self, index, folder):
        """Control ids each window of the folder holds, and which open modeless or as dialogs."""
        expanded = index.get('window_expanded_ids', {}).get(folder, {})
        base = index.get('window_base_ids', {}).get(folder, {})
        window_controls = {f: set(expanded.get(f, set()) or base.get(f, set())) for f in expanded}
        modeless = self._modeless_files(
            index.get('custom_modeless_files', {}).get(folder, set()), window_controls)
        dialog_names = {name.lower() for name, wid in zip(self.window_filenames, self.window_ids)
                        if name and wid in self.dialog_ids}
        dialogs = modeless | {f for f in window_controls if f.lower() in dialog_names} | set(
            index.get('custom_dialog_files', {}).get(folder, set()))
        return _ControlScope(index, folder, window_controls, modeless, dialogs)
