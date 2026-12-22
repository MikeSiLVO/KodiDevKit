"""Checks labels for undefined or out-of-range ids, broken strings and untranslated text."""

import os
import re
import logging

from ..addon.translations import strings_po_faults
from ..utils.colors import is_kodi_hex
from ..utils.infobool import is_known_info
from ..utils.validation import stage_progress
from .constants import SEVERITY_ERROR, SEVERITY_WARNING

logger = logging.getLogger(__name__)


# first part of every add-on id in the Kodi repo, plus repository
ADDON_ID_PREFIXES = (
    'audiodecoder', 'audioencoder', 'context', 'game', 'imagedecoder', 'inputstream', 'metadata',
    'peripheral', 'plugin', 'pvr', 'repository', 'resource', 'screensaver', 'script', 'service',
    'skin', 'vfs', 'visualization', 'weather', 'webinterface',
)

_ADDON_ID = re.compile(rf"^({'|'.join(ADDON_ID_PREFIXES)})\.[a-z0-9._-]+$")

_PO_PROBLEMS = {
    "unclosed": "does not close on this line",
    "text": "has text after its closing quote on this line",
    "spaces": "has spaces outside its quotes on this line",
    "merged": "follows the string above it with no empty line between them",
}
_PO_EFFECTS = {
    "empty": "reads it as empty and its labels show nothing",
    "cut": "shows only the text before this line",
    "english": "shows the English text in place of this translation",
}

# names that read the same in every language
BRAND_NAMES = {
    'imdb', 'tmdb', 'tvdb', 'trakt', 'youtube', 'netflix', 'spotify',
    'plex', 'emby', 'jellyfin', 'kodi', 'opensubtitles',
    'rotten tomatoes', 'metacritic', 'lastfm', 'last.fm',
    'fanart.tv', 'theaudiodb', 'themoviedb', 'thetvdb',
    'google', 'facebook', 'twitter', 'reddit', 'discord',
    'wikipedia', 'wiki',
    'libreelec', 'coreelec',
}

# terms and acronyms kept as-is in every language
TECHNICAL_TERMS = {
    'hdr', 'sdr',
    'pvr', 'dvr',
    'eotf',
    'iptv', 'rtsp', 'rtmp',
    'mpaa', 'bbfc',
    'atmos', 'dts', 'ac3',
    'hevc', 'h264', 'h265',
}


def _fault_issues(faults):
    """Rows for the strings.po faults Kodi misreads, a string before the header among them."""
    rows = []
    for path, line, string_id, problem, effect in faults:
        if problem == "header":
            rows.append({"message": "A string comes before any msgid \"\" header, so Kodi loads none "
                                    "of this strings.po", "file": path, "line": line,
                         "severity": SEVERITY_ERROR, "rule": "labels.broken-string",
                         "subject": os.path.basename(os.path.dirname(path))})
            continue
        message = f"String {string_id} {_PO_PROBLEMS[problem]}, so Kodi {_PO_EFFECTS[effect]}"
        if problem == "unclosed":
            message += "; Weblate cannot load the file either"
        rows.append({"message": message, "file": path, "line": line, "severity": SEVERITY_ERROR,
                     "rule": "labels.broken-string", "subject": string_id})
    return rows


class ValidationLabel:
    """Checker for undefined or out-of-range label ids, broken strings and untranslated text."""

    def __init__(self, addon, get_po_files_fn, validation_index=None, info_names=None):
        self.addon = addon
        self._get_po_files = get_po_files_fn
        self._validation_index = validation_index
        self._info_names = info_names or {}

    def _is_addon_id(self, text):
        """True when the text looks like an addon ID."""
        return bool(_ADDON_ID.match(text.strip().lower()))

    def _is_brand_name(self, text):
        """True when the text is a known brand name that needs no translation."""
        text = text.strip().lower()
        return text in BRAND_NAMES

    def _is_technical_term(self, text):
        """True when the text is a known technical term or acronym that needs no translation."""
        text = text.strip().lower()
        return text in TECHNICAL_TERMS

    def _is_bare_infolabel(self, text):
        """True when the text is an info Kodi knows, such as Player.Art(fanart), with no $INFO[]."""
        text = text.strip()
        if not self._info_names or " " in text or "." not in text:
            return False
        return is_known_info(text, self._info_names)

    def check(self, progress_callback=None):
        """Check labels, a row per bad id, broken string or file, or text looking untranslated."""
        index = self._validation_index
        if not index:
            return []
        if progress_callback:
            progress_callback("Initializing label validation...")
            progress_callback("Using cached validation index...")

        listitems = self._untranslated_issues(index)
        refs = self._label_refs(index)
        if progress_callback:
            progress_callback(f"Checking {len(refs)} label references against translation files...")

        po_progress = stage_progress(progress_callback, "Checking strings.po files")
        faults = [(path, line, string_id, problem, effect) for path, line, string_id, problem, effect
                  in strings_po_faults(self.addon.path, po_progress) if effect]
        listitems += self._reference_issues(refs, faults)
        listitems += _fault_issues(faults)

        if progress_callback:
            progress_callback(f"Complete: {len(listitems)} label issues found")
        return listitems

    def _untranslated_issues(self, index):
        """Rows for label text that looks untranslated, skipping colors, brands and tech terms."""
        rows = []
        for item in index.get('labels_untranslated', []):
            row = self._untranslated_issue(item)
            if row:
                rows.append(row)
        return rows

    def _untranslated_issue(self, item):
        """Row for one untranslated text: a bare info, an addon id or plain text; None if fine."""
        text = item.get('name', '') or item.get('identifier', '')
        if is_kodi_hex(text.strip()) or self._is_brand_name(text) or self._is_technical_term(text):
            return None
        message = None
        if self._is_bare_infolabel(text):
            rule = "labels.missing-info"
            message = (f"Possible missing $INFO[] wrapper: {text}. "
                       f"Use $INFO[{text}] or <info>{text}</info> if dynamic. "
                       f"Ignore if intentional descriptive text.")
        elif self._is_addon_id(text):
            rule = "labels.addon-id"
            message = f"Possible addon ID: {text}. Check if intentional descriptive text or needs translation."
        else:
            rule = "labels.not-translated"
        row = item.copy()
        if message:
            row['message'] = message
        row['severity'] = SEVERITY_WARNING
        row.update(rule=rule, subject=text)
        return row

    def _label_refs(self, index):
        """Each label id the skin uses, at its first use, as a row to fill in."""
        refs = []
        for folder in self.addon.xml_folders:
            for label_id, usages in index.get('labels_used', {}).get(folder, {}).items():
                if usages:
                    first = usages[0]
                    refs.append({'name': label_id, 'type': first.get('type', 'label'),
                                 'file': first.get('file', ''), 'line': first.get('line', 0)})
        return refs

    def _defined_ids(self, faults):
        """Ids, as #id, that the skin's strings.po files and Kodi's define and Kodi loads."""
        unloaded = {(os.path.normcase(os.path.abspath(path)), string_id) for path, _, string_id, _, effect
                    in faults if effect in ("empty", "unloaded")}
        skin_po = {id(po) for po in getattr(self.addon, "po_files", None) or []}
        skin_ids, core_ids = set(), set()
        for po_file in self._get_po_files():
            # Kodi stores no English entry whose msgid is empty
            english = getattr(po_file, "language", "").lower() == "resource.language.en_gb"
            fpath = os.path.normcase(os.path.abspath(po_file.fpath or ""))
            if (fpath, None) in unloaded:
                continue
            (skin_ids if id(po_file) in skin_po else core_ids).update(
                entry.msgctxt for entry in po_file
                if (entry.msgid or not english) and (fpath, entry.msgctxt.lstrip("#")) not in unloaded)
        return skin_ids, core_ids

    def _reference_issues(self, refs, faults):
        """Rows for undefined label ids, skin ids outside Kodi's range, add-on ids not in $ADDON."""
        if self.addon.type != "skin":
            return self._addon_reference_issues(refs, faults)
        skin_ids, core_ids = self._defined_ids(faults)
        defined = skin_ids | core_ids
        # from Kodi 22 on a skin's own strings are read only in 31000-31999
        skin_range_only = getattr(self.addon, "api_version", None) not in (None, "omega")
        rows = []
        for ref in refs:
            key = "#" + ref["name"]
            outside = ref["name"].isdigit() and not 31000 <= int(ref["name"]) <= 31999
            if key not in defined:
                ref["message"] = "Label not defined: %s" % ref["name"]
                ref["rule"] = "labels.undefined"
            elif skin_range_only and outside and key in skin_ids:
                effect = "Kodi's own string" if key in core_ids else "nothing"
                ref["message"] = (f"Skin string {ref['name']} is outside 31000-31999, so Kodi 22 and later "
                                  f"show {effect} for it")
                ref["rule"] = "labels.out-of-range"
            else:
                continue
            ref["severity"] = SEVERITY_ERROR
            ref["subject"] = ref["name"]
            rows.append(ref)
        return rows

    def _addon_reference_issues(self, refs, faults):
        """Rows for label ids in an add-on's windows that are not Kodi's nor the active skin's."""
        own_ids, core_ids = self._defined_ids(faults)
        rows = []
        for ref in refs:
            name = ref["name"]
            if "#" + name in core_ids or (name.isdigit() and 31000 <= int(name) <= 31999):
                continue
            message = f"Label not defined: {name}"
            if "#" + name in own_ids:
                message += (f". It is a string of this add-on, which its windows read only as "
                            f"$ADDON[{self.addon.name} {name}]")
            rows.append({**ref, "message": message, "rule": "labels.undefined", "severity": SEVERITY_ERROR,
                         "subject": name})
        return rows
