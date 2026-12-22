"""Checks a skin's font definitions, their files, and where fonts are used."""

from __future__ import annotations

import os
import logging
import re

from ..utils.files import folder_entries, miscased_name, xml_folder_paths
from ..utils.xml import file_needs_expansion, get_root_from_file
from ..utils.validation import (CallContexts, deduplicate_issues, resolve_param_in_name, skinshortcuts_files,
                                stage_progress)
from ..utils.expressions import is_dynamic_expression
from ..skin.generated import SHORTCUTS_INCLUDES
from .constants import SEVERITY_ERROR, SEVERITY_HINT, SEVERITY_WARNING

logger = logging.getLogger(__name__)

# Kodi's fallback fonts, which count as used
REQUIRED_FONTS = {"font13"}

# the font files every Kodi install ships in its own media/Fonts
KODI_FONTS = {"arial.ttf", "teletext.ttf"}


def _row(message, file_path="", line=0, severity=SEVERITY_ERROR, *, rule, subject=""):
    """Issue row of the font check, an error unless given another severity."""
    return {"message": message, "file": file_path, "line": line, "severity": severity,
            "rule": rule, "subject": subject}


def _undefined_font_issue(name, defined, folded, file, line, unloaded=(), idless=()):
    """Issue for a used font name not defined exactly or never loaded, or None when it is fine."""
    if name.casefold() in unloaded:
        rule, message = "fonts.uses-not-loaded", f"Font '{name}' is never loaded: Kodi only loads .ttf fonts"
    elif name in defined:
        return None
    elif name.casefold() in idless:
        rule, message = "fonts.uses-not-loaded", (f"Font '{name}' is never loaded: it is only in a <fontset> "
                                                  f"without an id, which Kodi never loads")
    elif name.lower() in ("-", "noop"):
        rule, message = "fonts.not-empty", f"'{name}' is not an empty font in Kodi; leave the tag out"
    elif name.casefold() in folded:
        # Kodi matches font names case-insensitively, repo review requires the exact name
        rule = "fonts.name-case-mismatch"
        message = f"Case mismatch in font name '{name}' (defined as '{folded[name.casefold()]}')"
    else:
        rule, message = "fonts.undefined", f"Font '{name}' is used but not defined in Font.xml"
    return _row(message, file, line, rule=rule, subject=name)


def _core_name(base, core_maps):
    """On-disk name of the file in Kodi's font folders, matched ignoring case; None if absent."""
    for folder, names in core_maps:
        actual = names.get(base.casefold())
        if actual and os.path.isfile(os.path.join(folder, actual)):
            return actual
    return None


def _idless_names(fontsets):
    """Casefolded names of the fonts in fontsets without an id, which Kodi never loads."""
    return {f["name"].casefold() for fs in fontsets if not fs["id"] for f in fs["fonts"] if f["name"]}


def _fontset_issues(fontsets):
    """Issues for a folder's fontsets: unloaded ones, loaded ones' attributes, fonts and font13."""
    issues = [_row("<fontset> has no id, so Kodi never loads it or its fonts", fs["file"], fs["line"],
                   rule="fonts.not-loaded", subject="fontset") for fs in fontsets if not fs["id"]]
    loaded = [fs for fs in fontsets if fs["id"]]
    if not loaded:
        return issues
    issues += [_row(f"Obsolete unicode attribute on fontset '{fs['id']}', Kodi ignores it", fs["file"],
                    fs["line"], SEVERITY_HINT, rule="fonts.obsolete-unicode", subject=fs["id"])
               for fs in loaded if fs["unicode"]]
    issues += _font13_issues(loaded)
    for fs in loaded:
        for font in fs["fonts"]:
            issues += _font_field_issues(font)
        issues += _duplicate_issues(fs)
    return issues + _inconsistent_issues(loaded)


def _font13_issues(fontsets):
    """Issues for a folder with no font13 at all, else for each fontset without one."""
    lacking = [fs for fs in fontsets if not any(f["name"] == "font13" for f in fs["fonts"])]
    if len(lacking) == len(fontsets):
        return [_row("Missing required default font 'font13'", fontsets[0]["file"], fontsets[0]["line"],
                     rule="fonts.missing-font13", subject="font13")]
    return [_row(f"Fontset '{fs['id']}' has no font13, which Kodi uses for any font name the fontset lacks",
                 fs["file"], fs["line"], SEVERITY_WARNING, rule="fonts.fontset-missing-font13", subject=fs["id"])
            for fs in lacking]


def _font_field_issues(font):
    """Issues for a <font> missing its name or filename, or with a size Kodi misreads."""
    name, filename = font["name"], font["filename"]
    issues = []
    if not name:
        issues.append(_row("Missing <name> in <font>", font["file"], font["line"],
                           rule="fonts.missing-name", subject=filename))
    if not filename:
        issues.append(_row(f"Missing <filename> for font '{name or '?'}'", font["file"], font["line"],
                           rule="fonts.missing-filename", subject=name))
    size_issue = _size_issue(font)
    if size_issue:
        issues.append(size_issue)
    return issues


def _size_issue(font):
    """Issue for a static <size> Kodi cannot read, reads as negative, or cuts to a whole number."""
    size, name = font["size"], font["name"]
    if not size or is_dynamic_expression(size):
        return None
    # Kodi takes the whole number the size starts with and ignores the rest
    lead = re.match(r"\s*[+-]?\d+", size)
    if not lead:
        return _row(f"Invalid font size '{size}' for '{name or '?'}'", font["file"], font["line"],
                    rule="fonts.invalid-size", subject=name)
    if int(lead.group()) < 0:
        return _row(f"Font size must not be negative, got {size}", font["file"], font["line"],
                    rule="fonts.negative-size", subject=name)
    if lead.group().strip() != size.strip():
        return _row(f"Font size '{size}' for '{name or '?'}' is read as {int(lead.group())}; Kodi uses whole "
                    f"sizes only, so write a whole number", font["file"], font["line"], SEVERITY_WARNING,
                    rule="fonts.invalid-size", subject=name)
    return None


def _duplicate_issues(fontset):
    """Issues for each later copy of a font name in the fontset, which Kodi skips."""
    copies_by_name = {}
    for font in fontset["fonts"]:
        if font["name"]:
            copies_by_name.setdefault(font["name"], []).append(font)
    issues = []
    for name, copies in copies_by_name.items():
        # a conditional copy may be absent
        first = next((i for i, f in enumerate(copies) if not f["conditional"]), len(copies))
        if len(copies) - first <= 1:
            continue
        kept = copies[first]
        # a conditional copy ahead of it may load first when its condition holds
        used = (f"the first definition ({os.path.basename(kept['file'])}:{kept['line']})"
                if first == 0 else "an earlier definition")
        issues += [_row(f"Duplicate font name '{name}' within fontset '{fontset['id']}': Kodi uses {used}",
                        f["file"], f["line"], SEVERITY_WARNING, rule="fonts.duplicate", subject=name)
                   for f in copies[first + 1:]]
    return issues


def _inconsistent_issues(fontsets):
    """Issues for font names a fontset lacks or adds against the folder's first fontset."""
    base = fontsets[0]
    base_names = {f["name"] for f in base["fonts"] if f["name"]}
    issues = []
    for fs in fontsets[1:]:
        names = {f["name"] for f in fs["fonts"] if f["name"]}
        issues += [_row(f"fontset '{fs['id']}' missing font '{n}' compared to '{base['id']}'", fs["file"],
                        fs["line"], SEVERITY_WARNING, rule="fonts.inconsistent-missing", subject=n)
                   for n in sorted(base_names - names)]
        issues += [_row(f"fontset '{fs['id']}' has extra font '{n}' not in '{base['id']}'", fs["file"],
                        fs["line"], SEVERITY_WARNING, rule="fonts.inconsistent-extra", subject=n)
                   for n in sorted(names - base_names)]
    return issues


def _closing_message(issues):
    """Progress line ending the check: how many issues of which kind, or that there are none."""
    if not issues:
        return "Complete: No font issues found"
    missing = sum("Missing font file" in i.get("message", "") for i in issues)
    undefined = sum("not defined in Font.xml" in i.get("message", "") for i in issues)
    return f"Complete: {len(issues)} issues ({missing} missing files, {undefined} undefined)"


class ValidationFont:
    """Checker for font definitions, their files, their fontsets and where fonts are used."""

    def __init__(self, addon, resolve_include_fn=None, validation_index=None):
        self.addon = addon
        self._resolve_include = resolve_include_fn
        self._validation_index = validation_index or {}

    def _resolve_font_path(self, base_dir, rel):
        """Resolve the path to its on-disk spelling, ignoring case; None when absent."""
        current = base_dir
        parts = []
        for part in rel.split("/"):
            match = next((e for e in folder_entries(current) if e.casefold() == part.casefold()), None)
            if match is None:
                return None
            parts.append(match)
            current = os.path.join(current, match)
        return "/".join(parts) if os.path.isfile(current) else None

    def check(self, progress_callback=None):
        """Check the fonts, a row per bad font, file, fontset or use, or one for a bad Kodi path."""
        kodi_path = (self.addon.settings.get("kodi_path") or "").strip()
        if kodi_path and not os.path.isdir(kodi_path):
            return [_row(f"Kodi path not found: {kodi_path}", rule="fonts.kodi-path-missing", subject=kodi_path)]

        issues = self._font_xml_name_issues()
        issues += self._definition_issues(kodi_path, progress_callback)
        idless = {}
        for folder in self.addon.xml_folders:
            if progress_callback:
                progress_callback(f"Checking the fontsets in {folder or 'the skin root'}...")
            fontsets = self._parse_fontsets(folder)
            idless[folder] = _idless_names(fontsets)
            issues += _fontset_issues(fontsets)
        if self.addon.fonts and self._validation_index:
            issues += self._use_issues(idless, progress_callback)

        # an include pulled into several fontsets reports each of its fonts once per set
        issues = deduplicate_issues(issues)
        if progress_callback:
            progress_callback(_closing_message(issues))
        return issues

    def _font_xml_name_issues(self):
        """Issues for a Font.xml named in another case, which Kodi does not load on Linux."""
        issues = []
        for folder in self.addon.xml_folders:
            folder_path = os.path.join(self.addon.path, folder)
            actual = miscased_name(folder_path, "Font.xml")
            if actual:
                issues.append(_row(f"{actual} must be named Font.xml; Kodi does not load it on Linux",
                                   os.path.join(folder_path, actual), 1, rule="fonts.misnamed-font-xml",
                                   subject=actual))
        return issues

    def _definition_issues(self, kodi_path, progress_callback):
        """Issues for every definition's font file, found in the skin or Kodi's font folders."""
        fonts = [font for items in (self.addon.fonts or {}).values() for font in items]
        if progress_callback:
            progress_callback(f"Checking {len(fonts)} font definitions in {len(self.addon.xml_folders)} folders...")
        core_dirs = [os.path.join(kodi_path, "media", "Fonts"),
                     os.path.join(kodi_path, "media", "fonts")] if kodi_path else []
        core_maps = [(d, {f.casefold(): f for f in folder_entries(d)}) for d in core_dirs]
        font_addons = self._font_addons()
        report = stage_progress(progress_callback, "Checking font definitions")
        issues = []
        for checked, font in enumerate(fonts, 1):
            if report:
                report(checked, len(fonts))
            issues += self._font_file_issues(font, core_maps, font_addons)
        return issues

    def _font_addons(self):
        """Font add-ons the skin imports, which Kodi installs and asks for font files."""
        return sorted({i.get("addon") for i in self.addon.root.iter("import")
                       if (i.get("addon") or "").startswith("resource.font.")})

    def _skin_location(self, filename):
        """Skin folder and tidied path for a font file; None for an empty, full or runtime path."""
        if not filename or is_dynamic_expression(filename):
            return None
        rel = filename.replace("\\", "/").strip()
        base_dir = os.path.join(self.addon.path, "fonts")
        if rel.startswith("special://skin/"):
            base_dir, rel = self.addon.path, rel[len("special://skin/"):]
        elif "://" in rel or rel.startswith("/") or rel[1:3] == ":/":
            return None
        return base_dir, "/".join(p for p in rel.split("/") if p and p != ".")

    def _font_file_issues(self, font, core_maps, font_addons):
        """Issues for a definition's file: miscased, missing or not .ttf; none for a full path."""
        filename, name, file_src = font["filename"], font["name"], font["file"]
        located = self._skin_location(filename)
        if located is None:
            return []
        base_dir, rel = located
        base = os.path.basename(rel)
        line = font["filename_line"] or font["line"] or 0
        issues = []
        actual = self._resolve_font_path(base_dir, rel)
        if actual is not None and actual != rel:
            issues.append(_row(f"Case mismatch in font filename '{filename}' (actual '{actual}'), Kodi still "
                               f"loads it", file_src, line, SEVERITY_WARNING, rule="fonts.file-case-mismatch",
                               subject=filename))
        core = _core_name(base, core_maps) if actual is None else None
        if core is not None and core != base:
            issues.append(_row(f"Case mismatch in core font filename '{filename}' (actual '{core}'), Kodi "
                               f"still loads it", file_src, line, SEVERITY_WARNING,
                               rule="fonts.core-file-case-mismatch", subject=filename))
        missing = actual is None and core is None and base.lower() not in KODI_FONTS
        if missing and font_addons:
            issues.append(_row(f"Font file '{filename}' for '{name or '?'}' is not in the skin; Kodi looks "
                               f"for it in {', '.join(font_addons)}", file_src, line, SEVERITY_WARNING,
                               rule="fonts.missing-file", subject=filename))
        elif missing:
            issues.append(_row(f"Missing font file '{filename}' for '{name or '?'}'", file_src, line,
                               rule="fonts.missing-file", subject=filename))
        if not base.lower().endswith(".ttf"):
            issues.append(_row(f"Kodi only loads .ttf fonts, so '{name or '?'}' ({filename}) is never "
                               f"loaded", file_src, line, rule="fonts.not-loaded", subject=name))
        return issues

    def _use_issues(self, idless, progress_callback):
        """Issues from each folder's use check, with a progress line per folder."""
        issues = []
        for folder in self.addon.xml_folders:
            if progress_callback:
                progress_callback(f"Checking the fonts used in {folder or 'the skin root'}...")
            issues += self._folder_use_issues(folder, idless.get(folder, ()))
        return issues

    def _folder_use_issues(self, folder, idless):
        """Issues for one folder: uses not exactly naming a loaded font, unused definitions."""
        defined = self._validation_index.get("fonts_defined", {}).get(folder, {})
        folded = {n.casefold(): n for n in defined}
        uses = list(self._font_uses(folder))
        unloaded = self._unloaded_fonts(folder)
        issues = []
        for name, usage in uses:
            if is_dynamic_expression(name):
                continue
            issue = _undefined_font_issue(name, defined, folded, usage.get("file", ""), usage.get("line", 0),
                                          unloaded, idless)
            if issue:
                issues.append(issue)
        used = self._shortcut_font_names(folder)
        used.update(name if name in defined else folded.get(name.casefold(), name) for name, _ in uses)
        issues += [_row(f"Unused font definition: '{name}'", info.get("file", ""), info.get("line", 0),
                        SEVERITY_WARNING, rule="fonts.unused", subject=name)
                   for name, info in defined.items() if name not in used and name not in REQUIRED_FONTS]
        return issues

    def _font_uses(self, folder):
        """Yield each font name looked up with its usage; for $PARAM, each value the calls give."""
        calls = None
        for font_name, usages in self._validation_index.get("fonts_used", {}).get(folder, {}).items():
            inside = [u for u in usages if u.get("include")]
            if "$PARAM[" not in font_name or not inside:
                yield font_name, usages[0] if usages else {}
                continue
            calls = calls or CallContexts(self.addon, folder)
            outside = [u for u in usages if not u.get("include")]
            if outside:
                yield font_name, outside[0]
            for usage in inside:
                for name in sorted({resolve_param_in_name(font_name, context)
                                    for context in calls.for_include(usage["include"])}):
                    yield name, usage

    def _shortcut_font_names(self, folder):
        """Font names the shortcuts files use, and the includes file the script builds from them."""
        generated = os.path.join(self.addon.path, folder, SHORTCUTS_INCLUDES)
        names = set()
        for path in skinshortcuts_files(self.addon.path) + [generated]:
            root = get_root_from_file(path) if os.path.isfile(path) else None
            if root is not None:
                names.update((n.text or "").strip() for n in root.iter("font", "monofont"))
        return names

    def _unloaded_fonts(self, folder):
        """Casefolded names whose every definition names a file Kodi will not load, as not .ttf."""
        loads, skips = set(), set()
        for font in (self.addon.fonts or {}).get(folder, []) or []:
            name = (font.get("name") or "").strip().casefold()
            filename = (font.get("filename") or "").strip()
            if not name or not filename or is_dynamic_expression(filename):
                continue
            # Kodi compares the extension of the lowercased name
            (loads if filename.lower().endswith(".ttf") else skips).add(name)
        return skips - loads

    def _parse_fontsets(self, folder):
        """Parse the folder's fontsets with their fonts, include-supplied ones too."""
        out = []
        candidates = xml_folder_paths(self.addon.path, folder, self.addon.default_xml_folder,
                                      "Font.xml", "font.xml")
        path = next((p for p in candidates if os.path.isfile(p)), None)
        if not path:
            return out

        root = get_root_from_file(path)
        if root is None:
            return out

        if self._resolve_include and file_needs_expansion(path):
            root = self._resolve_include(root, folder=folder)

        def add_font_from_node(fnode, src_file):
            nm = (fnode.findtext("name") or "").strip()
            fn = (fnode.findtext("filename") or "").strip()
            sz = (fnode.findtext("size") or "").strip()
            ln = getattr(fnode, "sourceline", 0) or 0
            src_file = fnode.get("_kdk_inc_file") or src_file
            return {"name": nm, "filename": fn, "size": sz, "file": src_file, "line": ln,
                    "conditional": fnode.get("_kdk_inc_cond") == "1"}

        for fs in root.findall("fontset"):
            fs_id = fs.get("id") or ""
            unicode_flag = "unicode" in fs.attrib
            fs_line = getattr(fs, "sourceline", 0) or 0

            fonts = [add_font_from_node(f, path) for f in fs.findall("font")]

            out.append({"id": fs_id, "unicode": unicode_flag, "file": path, "line": fs_line, "fonts": fonts})
        return out
