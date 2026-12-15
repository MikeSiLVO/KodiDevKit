"""Commands that reload language files and swap selected text for a label."""

from __future__ import annotations

import difflib
import logging

import sublime
import sublime_plugin

from .libs.infoprovider.provider import INFOS

logger = logging.getLogger("KodiDevKit.language")

SETTINGS_FILE = 'kodidevkit.sublime-settings'


class KodidevkitReloadKodiLanguageFilesCommand(sublime_plugin.WindowCommand):
    """Command reloading Kodi's and the add-on's language files on demand."""

    def run(self):
        """Reload the settings, then Kodi's language files and the add-on's."""
        from .libs.kodi.jsonrpc import kodi
        INFOS.load_settings(sublime.load_settings(SETTINGS_FILE))
        kodi.update_labels()
        if INFOS.addon:
            INFOS.addon.update_labels()


def _labels_by_text():
    """Label entries by lowercased text, each with its source: Skin, Add-on or Kodi."""
    addon = INFOS.addon
    own = {id(po) for po in addon.po_files} if addon else set()
    own_name = "Skin" if addon and addon.type == "skin" else "Add-on"
    by_text = {}
    for po_file in INFOS.get_po_files():
        source = own_name if id(po_file) in own else "Kodi"
        for entry in po_file:
            if entry.msgid:
                by_text.setdefault(entry.msgid.lower(), []).append((entry, source))
    return by_text


def _matching_labels(key, by_text):
    """Quick panel row per matching label id, exact matches first, then up to ten close texts."""
    similar = difflib.get_close_matches(key, list(by_text), n=10, cutoff=0.75)
    ranked = [(key, "exact")] + [(text, "similar") for text in similar if text != key]
    rows = {}
    for text, kind in ranked:
        for entry, source in by_text.get(text, []):
            rows.setdefault(entry.msgctxt, [entry.msgid, f"{source} {entry.msgctxt}, {kind}"])
    return rows


class KodidevkitMoveToLanguageFileCommand(sublime_plugin.TextCommand):
    """Command replacing the selected text with a matching label or a new one."""

    def is_visible(self):
        """True when text is selected in Kodi XML or Python and the add-on has language files."""
        scope_name = self.view.scope_name(self.view.sel()[0].b)
        addon = INFOS.addon
        if addon and addon.po_files:
            if "text.xml.kodi" in scope_name or "source.python" in scope_name:
                return self.view.sel()[0].b != self.view.sel()[0].a
        return False

    def run(self, edit):
        """Offer exact and close label matches, and a new label, in a quick panel."""
        region = self.view.sel()[0]
        if region.begin() == region.end():
            logger.critical("Please select the complete label")
            return False
        by_text = _labels_by_text()
        key = self.view.substr(region).lower()
        rows = _matching_labels(key, by_text)
        self.label_ids = list(rows)
        self.labels = list(rows.values())
        create_at = len(rows) if key in by_text else 0
        self.label_ids.insert(create_at, None)
        self.labels.insert(create_at, ["Create new label",
                                       "Add the selected text to the language file"])
        sublime.active_window().show_quick_panel(items=self.labels,
                                                 on_select=lambda s: self.on_done(s, region),
                                                 selected_index=0)

    def on_done(self, index, region):
        """Create the label or note this file on the picked one, then swap it in for the text."""
        if index == -1:
            return None
        addon = INFOS.addon
        if not addon or not addon.path:
            return None
        file_name = self.view.file_name()
        if not file_name:
            return None
        rel_path = file_name.replace(addon.path, "").replace("\\", "/")
        if self.label_ids[index] is None:
            label_id = addon.create_new_label(word=self.view.substr(region), filepath=rel_path)
            if label_id is None:
                return None
        else:
            label_id = self.label_ids[index][1:]
            addon.attach_occurrence_to_label(label_id, rel_path)
        self.view.run_command("kodidevkit_replace_text", {"label_id": label_id})


class KodidevkitReplaceTextCommand(sublime_plugin.TextCommand):
    """Command replacing the selected text with a label's localize expression."""

    def run(self, edit, label_id):
        """Replace each selection with the label's localize expression, shaped for its scope."""
        for region in self.view.sel():
            new = INFOS.build_translate_label(int(label_id), self.view)
            self.view.replace(edit, region, new)
