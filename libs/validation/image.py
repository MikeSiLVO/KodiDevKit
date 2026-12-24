"""Checks image references against the index's findings, one issue per usage site."""

from __future__ import annotations

import logging
import os

from ..skin.index import is_custom_window_file
from .constants import SEVERITY_ERROR, SEVERITY_WARNING

logger = logging.getLogger(__name__)


def _as_written(rel):
    """A skin-relative path as a skin writes it: bare under media/, else via special://skin/."""
    return rel[len("media/"):] if rel.startswith("media/") else "special://skin/" + rel


def _unavailable(message):
    """The one row of a check that cannot run."""
    return [{"message": message, "file": "", "line": 0, "rule": "images.unavailable", "subject": ""}]


def _bundle_issues(index):
    """Rows for bundles shipped beside the loose images and for bundles Kodi cannot read."""
    issues = []
    for path in index.get('xbt_beside_sources', []):
        issues.append({
            "message": f"Kodi repo: {os.path.basename(path)} ships beside the source images in media/",
            "file": path,
            "line": 0,
            "severity": SEVERITY_WARNING,
            "rule": "images.bundle-beside-sources",
            "subject": "",
        })
    for path in index.get('xbt_unreadable', []):
        issues.append({
            "message": f"{os.path.basename(path)} is not a texture bundle Kodi can read",
            "file": path,
            "line": 0,
            "severity": SEVERITY_ERROR,
            "rule": "images.bundle-unreadable",
            "subject": "",
        })
    return issues


def _fallback_note(usage):
    """Note on whether a fallback image shows once the value is empty; blank for an attribute."""
    if usage.get('attr'):
        return ""
    if usage.get('tag') == 'value':
        return ". A fallback image, if set, shows either way"
    return ". A fallback image, if set, no longer shows once the tag is empty"


def _finding(status, image_path, usage, detail):
    """Severity, rule and message for one image use, by its file check result; None if it passes."""
    attr_suffix = f" in @{usage['attr']}" if usage.get('attr') else ""
    if status == 'placeholder':
        return (SEVERITY_ERROR, "images.not-empty",
                f"'{image_path}'{attr_suffix} is not an empty texture in Kodi; leave the value empty"
                f"{_fallback_note(usage)}")
    if status == 'missing':
        return SEVERITY_ERROR, "images.missing", f"Missing image '{image_path}'{attr_suffix}"
    if status == 'packed_only':
        return (SEVERITY_WARNING, "images.not-in-sources",
                f"'{image_path}'{attr_suffix} is only in Textures.xbt, not among the "
                f"loose images. Kodi finds it, but the Kodi repo expects loose images "
                f"and packs Textures.xbt itself, so a repo build drops it")
    if status == 'case_mismatch':
        return (SEVERITY_WARNING, "images.case-mismatch",
                f"Case mismatch for '{image_path}'{attr_suffix} (actual '{_as_written(detail)}'). A repo "
                f"install reads it from Textures.xbt, which ignores case, so only loose "
                f"images fail, where file names are case-sensitive, such as Linux")
    if status == 'repo_packed':
        return (SEVERITY_ERROR, "images.special-skin-media",
                f"'{image_path}'{attr_suffix} is read from disk, but the Kodi repo packs "
                f"media/ into Textures.xbt, so a repo install finds no file; write it as "
                f"'{detail}'")
    if status == 'double_slash':
        return (SEVERITY_ERROR, "images.double-slash",
                f"'{image_path}'{attr_suffix} has a doubled slash. The Kodi repo packs media/ into "
                f"Textures.xbt, where that path matches nothing, so a repo install finds no image; "
                f"drop the extra slash: '{_as_written(detail)}'")
    if status == 'case_mismatch_unbundled':
        return (SEVERITY_ERROR, "images.unbundled-case-mismatch",
                f"Case mismatch for '{image_path}'{attr_suffix} (actual '{_as_written(detail)}'); this "
                f"path skips Textures.xbt, so it fails where file names are case-sensitive, "
                f"such as Linux")
    if status == 'wrong_path' and detail:
        found = detail[:5] if isinstance(detail, list) else [detail]
        hint = ", ".join(f"'{_as_written(rel)}'" for rel in found)
        return (SEVERITY_WARNING, "images.wrong-path",
                f"Wrong path '{image_path}'{attr_suffix}: no image there; one with "
                f"that name is at {hint}")
    return None


class ValidationImage:
    """Checker for missing, miscased and misplaced images, and for texture bundles."""

    def __init__(self, addon, validation_index=None, window_filenames=()):
        self.addon = addon
        self._validation_index = validation_index
        self._kodi_files = {name.lower() for name in window_filenames if name}

    def _in_addon_window(self, file_path, folder):
        """True for a window file an addon opens, which also searches the addon's own media."""
        name = os.path.relpath(file_path, os.path.join(self.addon.path, folder)).lower()
        if not self._kodi_files or name in self._kodi_files or is_custom_window_file(name):
            return False
        index = self._validation_index or {}
        shared = {n.lower() for folder in index.get('include_files', {}).values() for n in folder}
        shared |= {n.lower() for folder in index.get('non_window_files', {}).values() for n in folder}
        return name not in shared

    def check(self, progress_callback=None):
        """Check bundles and image usages, a row per bad one, or one saying the check cannot run."""
        if not self.addon:
            return _unavailable("Image checker unavailable (no addon)")
        index = self._validation_index
        if not index or 'image_files_checked' not in index:
            return _unavailable("Image validation unavailable (no index)")

        issues = _bundle_issues(index)
        if progress_callback:
            progress_callback("Checking images using cached data...")

        images_referenced = index.get('images_referenced', {})
        checked = [(folder, image_path, result)
                   for folder, images in index.get('image_files_checked', {}).items()
                   for image_path, result in images.items()]
        for count, (folder, image_path, result) in enumerate(checked, 1):
            if progress_callback and len(checked) > 100 and count % 50 == 0:
                progress_callback(f"Validating images... ({count}/{len(checked)})")
            usages = images_referenced.get(folder, {}).get(image_path, [])
            if usages:
                issues += self._usage_issues(folder, image_path, result, usages)

        if progress_callback:
            progress_callback(f"Complete: {len(issues)} issues found")
        return issues

    def _usage_issues(self, folder, image_path, result, usages):
        """Rows for each use of one image path, by the status its file check gave it."""
        status, detail = result.get('status'), result.get('detail')
        if status == 'external':
            return []
        if status == 'missing' and image_path.strip().lower() in ("-", "noop", "none"):
            status = 'placeholder'
        issues = []
        for usage in usages:
            file_path = usage.get('file', '')
            if status == 'missing' and self._in_addon_window(file_path, folder):
                continue
            found = _finding(status, image_path, usage, detail)
            if found:
                severity, rule, message = found
                issues.append({"message": message, "file": file_path, "line": usage.get('line', 0),
                               "severity": severity, "rule": rule, "subject": image_path})
        return issues
