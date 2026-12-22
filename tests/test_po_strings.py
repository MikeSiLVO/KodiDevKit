"""Broken strings in strings.po: what Kodi reads of them and which check reports them."""

import os
import sys
import tempfile
import unittest
from unittest import mock

package_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if package_dir not in sys.path:
    sys.path.insert(0, package_dir)

from libs.addon import addon, translations
from libs.addon.addon import Addon
from libs.addon.translations import broken_strings, header_fault
from libs.infoprovider.provider import InfoProvider
from libs.skin.skin import Skin

HEADER = 'msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n\n'


def entry(string_id, *lines):
    """One strings.po entry for the id, from its msgid and msgstr lines."""
    return f'msgctxt "#{string_id}"\n' + "\n".join(lines) + "\n\n"


class TestBrokenStrings(unittest.TestCase):
    """Faults reported once per field, each with what Kodi shows for it."""

    def faults(self, text, source=True):
        """The faults in the text, line and string id dropped where they add nothing."""
        return [(problem, effect) for _line, _id, problem, effect in broken_strings(text, source)]

    def test_well_formed_file_has_none(self):
        text = HEADER + entry(31000, 'msgid ""', '"one "', '"two"', 'msgstr ""')
        self.assertEqual(self.faults(text), [])

    def test_strings_side_by_side_are_valid(self):
        self.assertEqual(self.faults(HEADER + entry(31000, 'msgid "a" "b"', 'msgstr ""')), [])

    def test_broken_header_counts_once_and_kodi_ignores_it(self):
        text = 'msgid ""\nmsgstr ""\n"Project-Id-Version: x\n"\n"Language: en_GB\n"\n\n'
        self.assertEqual(list(broken_strings(text, True)), [(3, None, "unclosed", None)])

    def test_source_msgid_reads_empty_or_cut(self):
        self.assertEqual(self.faults(entry(31000, 'msgid "Sort', '"', 'msgstr ""')), [("unclosed", "empty")])
        self.assertEqual(self.faults(entry(31000, 'msgid ""', '"Sort', '"', 'msgstr ""')),
                         [("unclosed", "empty")])
        self.assertEqual(self.faults(entry(31000, 'msgid ""', '"Sort "', '"by', 'msgstr ""')),
                         [("unclosed", "cut")])

    def test_source_msgstr_and_msgctxt_are_not_read(self):
        self.assertEqual(self.faults(entry(31000, 'msgid "Ok"', 'msgstr "x')), [("unclosed", None)])
        self.assertEqual(self.faults('msgctxt "#31000\nmsgid "Ok"\nmsgstr ""\n'), [("unclosed", None)])

    def test_translation_falls_back_to_english(self):
        self.assertEqual(self.faults(entry(31000, 'msgid "Ok"', 'msgstr "Gut'), source=False),
                         [("unclosed", "english")])
        self.assertEqual(self.faults(entry(31000, 'msgid ""', '"Ok "', '"x', 'msgstr "Gut"'), source=False),
                         [("unclosed", "english")])

    def test_translation_msgid_broken_on_its_first_line_keeps_the_translation(self):
        self.assertEqual(self.faults(entry(31000, 'msgid "Ok', 'msgstr "Gut"'), source=False),
                         [("unclosed", None)])

    def test_spaces_outside_the_quotes_only_matter_where_kodi_reads(self):
        self.assertEqual(self.faults(entry(31000, 'msgid "Ok" ', 'msgstr ""')), [("spaces", "empty")])
        self.assertEqual(self.faults(entry(31000, 'msgid  "Ok"', 'msgstr ""')), [("spaces", "empty")])
        self.assertEqual(self.faults(entry(31000, 'msgid "Ok"', 'msgstr "" ')), [])

    def test_unescaped_quote_is_read_whole_by_kodi(self):
        self.assertEqual(self.faults(entry(31000, 'msgid "Press "OK" now"', 'msgstr ""')), [("text", None)])

    def test_escaped_quote_at_the_end_is_read_whole_by_kodi(self):
        self.assertEqual(self.faults(entry(31000, 'msgid "Ok\\"', 'msgstr ""')), [("unclosed", None)])


class TestBrokenStringRows(unittest.TestCase):
    """Broken string rows: label errors where Kodi misreads, file integrity rows for the rest."""

    def test_rows(self):
        files = {
            "addon.xml": '<addon id="skin.t" version="1.0.0"><requires><import addon="xbmc.gui" '
                         'version="5.17.0"/></requires><extension point="xbmc.gui.skin">'
                         '<res folder="16x9" default="true"/></extension></addon>',
            "16x9/Home.xml": "<window><controls/></window>",
            "language/resource.language.en_gb/strings.po": (
                'msgid ""\nmsgstr ""\n"Language: en_GB\n"\n\n'
                + entry(31000, 'msgid "Sort', '"', 'msgstr ""')),
            "language/resource.language.de_de/strings.po": (
                HEADER + entry(31000, 'msgid "Sort"', 'msgstr "Nach "A" sortieren"')),
        }
        with tempfile.TemporaryDirectory() as path:
            for rel, text in files.items():
                os.makedirs(os.path.dirname(os.path.join(path, rel)), exist_ok=True)
                with open(os.path.join(path, rel), "w", encoding="utf-8") as f:
                    f.write(text)
            provider = InfoProvider()
            provider.settings = {}
            provider.init_addon(path)
            rows = provider.get_check_listitems("filecheck") + provider.get_check_listitems("label")
            found = sorted((r["rule"], r["severity"], os.path.basename(os.path.dirname(r["file"])), r["line"],
                            r["subject"]) for r in rows if r.get("rule", "").split(".")[-1] in (
                                "broken-string", "po-unclosed", "po-trailing-text"))
        self.assertEqual(found, [
            ("files.po-trailing-text", "warning", "resource.language.de_de", 7, "31000"),
            ("files.po-unclosed", "error", "resource.language.en_gb", 3, ""),
            ("labels.broken-string", "error", "resource.language.en_gb", 7, "31000"),
        ])


class TestLabelEdits(unittest.TestCase):
    """Label edits: the new lines land in the right place and the other bytes stay."""

    FIRST = ('# Skin strings\nmsgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n\n'
             '#. Menu item\n#: /1080i/Home.xml\n#: /1080i/Menu.xml\n#, fuzzy\nmsgctxt "#31000"\nmsgid "Movies"\n'
             'msgstr ""\n\n#empty string with id 31001\n\nmsgctxt "#31002"\nmsgid ""\n"One\\n"\n"two"\nmsgstr ""\n')

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addon = Addon.__new__(Skin)
        self.addon.path, self.addon.settings, self.addon.po_files = folder.name, {}, []
        self.path = os.path.join(folder.name, "language", "resource.language.en_gb", "strings.po")

    def load(self, data):
        """Write the bytes as the skin's strings.po and load it."""
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "wb") as f:
            f.write(data)
        self.addon.update_labels()

    def saved(self):
        """The bytes of strings.po as they are on disk."""
        with open(self.path, "rb") as f:
            return f.read()

    def assert_inserted(self, data, added, ahead_of):
        """Assert the file is the old bytes with the text ahead of the marker's last match."""
        at = data.rindex(ahead_of) if ahead_of else len(data)
        self.assertEqual(self.saved(), data[:at] + added + data[at:])

    def test_new_label_goes_after_the_id_before(self):
        """Comments, line ends and a missing final newline stay, whatever their style."""
        for nl in ("\n", "\r\n", "\r"):
            for tail in (nl, "", nl + nl):
                data = (self.FIRST.rstrip("\n").replace("\n", nl) + tail).encode()
                self.load(data)
                self.assertEqual(self.addon.create_new_label("Sort", "/1080i/A b.xml"), 31001)
                added = '\n\n#: /1080i/A b.xml\nmsgctxt "#31001"\nmsgid "Sort"\nmsgstr ""'.replace("\n", nl)
                self.assert_inserted(data, added.encode(), f"{nl}{nl}#empty".encode())
                po_file = self.addon.po_files[0]
                self.assertEqual([(e.msgctxt, e.msgid) for e in po_file],
                                 [("#31000", "Movies"), ("#31001", "Sort"), ("#31002", "One\ntwo")])
                self.assertEqual(self.addon.create_new_label('Say "hi"\\', "/x.xml"), 31003)
                self.assertEqual(self.addon.po_files[0][-1].msgid, 'Say "hi"\\')
                self.assertTrue(self.saved().endswith(b'msgstr ""' + tail.encode()))

    def test_new_label_splits_entries_with_no_empty_line_between(self):
        data = (HEADER + 'msgctxt "#31000"\nmsgid "a"\nmsgstr ""\nmsgctxt "#31002"\nmsgid "c"\nmsgstr ""\n').encode()
        self.load(data)
        self.addon.create_new_label("b", "/x.xml")
        self.assert_inserted(data, b'\n\n#: /x.xml\nmsgctxt "#31001"\nmsgid "b"\nmsgstr ""\n', b'\nmsgctxt "#31002"')
        self.assertEqual(list(broken_strings(self.saved().decode(), True)), [])

    def test_last_string_above_closing_comments_keeps_its_id(self):
        """The last string is read and kept when only comments follow it."""
        data = self.FIRST.replace("31002", "31001").encode() + b"\n#empty strings from id 31002 to 31099\n"
        self.load(data)
        self.assertEqual(self.addon.create_new_label("new", "/x.xml"), 31002)
        self.assert_inserted(data, b'\n\n#: /x.xml\nmsgctxt "#31002"\nmsgid "new"\nmsgstr ""', b"\n\n#empty strings")

    def test_first_label_goes_ahead_of_higher_ids(self):
        """With no id before it, a new label goes after entries that have no id or a lower one."""
        data = (HEADER + 'msgctxt "Addon Summary"\nmsgid "s"\nmsgstr ""\n\n' + entry(30000, 'msgid "a"', 'msgstr ""')
                + entry(31005, 'msgid "f"', 'msgstr ""')).encode()
        self.load(data)
        self.assertEqual(self.addon.create_new_label("new", "/x.xml"), 31000)
        self.assertEqual([e.msgctxt for e in self.addon.po_files[0]], ["Addon Summary", "#30000", "#31000", "#31005"])

    def test_file_changed_on_disk_since_loading(self):
        self.load(self.FIRST.encode())
        text = self.FIRST.replace("#empty string with id 31001\n", 'msgctxt "#31001"\nmsgid "Taken"\nmsgstr ""\n')
        with open(self.path, "wb") as f:
            f.write(text.encode())
        self.assertEqual(self.addon.create_new_label("New", "/x.xml"), 31003)
        self.assertIn(b"Taken", self.saved())

    def test_header_only_and_missing_files(self):
        """A file with only a header keeps it; a missing or empty one gets a new header."""
        self.load(HEADER.encode())
        self.addon.create_new_label("a", "/x.xml")
        self.assertEqual(self.saved(), (HEADER.rstrip("\n") + '\n\n#: /x.xml\nmsgctxt "#31000"\nmsgid "a"\n'
                                        'msgstr ""\n\n').encode())
        for data in (None, b""):
            self.load(b"")
            if data is None:
                os.remove(self.path)
                self.addon.update_labels()
            self.assertEqual(self.addon.create_new_label("a", "/x.xml"), 31000)
            self.assertNotIn(b"\r", self.saved())
            self.assertEqual([e.msgid for e in self.addon.po_files[0]], ["a"])
            self.assertIsNone(header_fault(self.saved().decode()))

    def test_occurrence_adds_one_line(self):
        """It goes below the entry's paths, else above its flags or id; a known path adds none."""
        for nl in ("\n", "\r\n"):
            data = self.FIRST.replace("\n", nl).encode()
            self.load(data)
            self.addon.attach_occurrence_to_label("31000", "/1080i/My Home.xml")
            self.assert_inserted(data, f"#: /1080i/My Home.xml{nl}".encode(), b"#, fuzzy")
            kept = self.saved()
            for path in ("/1080i/My Home.xml", "/1080i/Home.xml"):
                self.addon.attach_occurrence_to_label("31000", path)
            self.assertEqual(self.saved(), kept)
            self.addon.attach_occurrence_to_label("31002", "/x.xml")
            self.assert_inserted(kept, f"#: /x.xml{nl}".encode(), b'msgctxt "#31002"')
            self.assertEqual(self.addon.po_files[0][1].occurrences, [("/x.xml", "")])
        self.addon.attach_occurrence_to_label("99", "/x.xml")
        self.assertEqual(self.saved().count(b"/x.xml"), 1)

    def test_files_that_cannot_be_edited_stay_as_they_are(self):
        """A broken file, a locked one and one whose charset lacks the text keep their bytes."""
        ascii_only = self.FIRST.replace("UTF-8", "ascii").encode()
        for data, loads in ((b"\xef\xbb\xbf" + self.FIRST.encode(), False), (b'\xff\xfe' + self.FIRST.encode(), False),
                            (self.FIRST.replace('"Movies"', '"Mov"ies"').encode(), False), (ascii_only, True)):
            self.load(data)
            self.assertEqual(bool(self.addon.po_files), loads)
            with self.assertLogs(addon.logger, "CRITICAL"):
                self.assertIsNone(self.addon.create_new_label("Größe", "/x.xml"))
            self.assertEqual(self.saved(), data)
        self.load(self.FIRST.encode())
        with mock.patch.object(translations, "_write_lines", side_effect=PermissionError("locked")), \
                self.assertLogs(addon.logger, "CRITICAL"):
            self.assertIsNone(self.addon.create_new_label("a", "/x.xml"))
            self.addon.attach_occurrence_to_label("31000", "/x.xml")
        self.assertEqual(self.saved(), self.FIRST.encode())


if __name__ == "__main__":
    unittest.main()
