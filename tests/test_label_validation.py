"""Tests for the label check's translation validation."""

import os
import sys
import tempfile
import shutil
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.base import ValidationTestCase, LabelCheck
from libs.infoprovider.provider import InfoProvider


class TestLabelValidation(ValidationTestCase):
    """Test label translation validation."""

    def setUp(self):
        """Create a temporary skin for each test, with kodi_path set when a portable Kodi exists."""
        self.test_dir = tempfile.mkdtemp()
        self.provider = InfoProvider()

        portable_kodi = r"C:\Kodi - Piers"
        if os.path.exists(portable_kodi):
            self.provider.settings = {"kodi_path": portable_kodi}
        else:
            self.provider.settings = {}

        os.makedirs(os.path.join(self.test_dir, "16x9"))

        addon_xml = """<?xml version="1.0" encoding="UTF-8"?>
<addon id="skin.test" version="1.0.0" name="Test Skin" provider-name="test">
    <requires>
        <import addon="xbmc.gui" version="5.16.0"/>
    </requires>
    <extension point="xbmc.gui.skin" defaultthemename="Textures.xbt" debugging="false">
        <res width="1920" height="1080" aspect="16x9" default="true" folder="16x9" />
    </extension>
</addon>"""
        with open(os.path.join(self.test_dir, "addon.xml"), "w", encoding="utf-8") as f:
            f.write(addon_xml)

        self.provider.init_addon(self.test_dir)

    def tearDown(self):
        """Clean up temporary directory."""
        if os.path.exists(self.test_dir):
            shutil.rmtree(self.test_dir)

    def test_language_folder_found_whatever_its_case(self):
        """Skin strings in a resource.language.en_GB folder are read, as Kodi finds it on Linux."""
        po_dir = os.path.join(self.test_dir, "language", "resource.language.en_GB")
        os.makedirs(po_dir)
        with open(os.path.join(po_dir, "strings.po"), "w", encoding="utf-8") as f:
            f.write('msgid ""\nmsgstr ""\n\nmsgctxt "#31000"\nmsgid "Hello"\nmsgstr ""\n')
        with open(os.path.join(self.test_dir, "16x9", "Home.xml"), "w", encoding="utf-8") as f:
            f.write('<window><controls><control type="label"><label>31000</label></control></controls></window>')
        self.provider.init_addon(self.test_dir)
        undefined = [i for i in self.provider.check_labels() if i.get("rule") == "labels.undefined"]
        self.assertEqual(undefined, [])

    def test_label_id_with_surrounding_whitespace(self):
        """A string id with whitespace around it is still an id."""
        po_dir = os.path.join(self.test_dir, "language", "resource.language.en_gb")
        os.makedirs(po_dir)
        with open(os.path.join(po_dir, "strings.po"), "w", encoding="utf-8") as f:
            f.write('msgid ""\nmsgstr ""\n\nmsgctxt "#31000"\nmsgid "Hello"\nmsgstr ""\n')
        with open(os.path.join(self.test_dir, "16x9", "Home.xml"), "w", encoding="utf-8") as f:
            f.write('<window><controls><control type="label"><label>\n\t31000\n</label></control>'
                    '<control type="label"><label>\n\t31005\n</label></control></controls></window>')
        self.provider.init_addon(self.test_dir)
        undefined = [i["subject"] for i in self.provider.check_labels() if i.get("rule") == "labels.undefined"]
        self.assertEqual(undefined, ["31005"])

    def test_english_entry_with_empty_msgid_is_undefined(self):
        """An en_gb entry with an empty msgid defines nothing."""
        po_dir = os.path.join(self.test_dir, "language", "resource.language.en_gb")
        os.makedirs(po_dir)
        with open(os.path.join(po_dir, "strings.po"), "w", encoding="utf-8") as f:
            f.write('msgid ""\nmsgstr ""\n\nmsgctxt "#31000"\nmsgid "Hello"\nmsgstr ""\n\n'
                    'msgctxt "#31001"\nmsgid ""\nmsgstr ""\n')
        with open(os.path.join(self.test_dir, "16x9", "Home.xml"), "w", encoding="utf-8") as f:
            f.write('<window><controls><control type="label"><label>31000</label></control>'
                    '<control type="label"><label>31001</label></control></controls></window>')
        self.provider.init_addon(self.test_dir)
        undefined = [i["subject"] for i in self.provider.check_labels() if i.get("rule") == "labels.undefined"]
        self.assertEqual(undefined, ["31001"])

    def _po_rows(self, po_text):
        """Undefined and broken-string rows for a skin using 31000 and 31001 with the strings.po."""
        po_dir = os.path.join(self.test_dir, "language", "resource.language.en_gb")
        os.makedirs(po_dir)
        with open(os.path.join(po_dir, "strings.po"), "w", encoding="utf-8") as f:
            f.write(po_text)
        with open(os.path.join(self.test_dir, "16x9", "Home.xml"), "w", encoding="utf-8") as f:
            f.write('<window><controls><control type="label"><label>31000</label></control>'
                    '<control type="label"><label>31001</label></control></controls></window>')
        self.provider.init_addon(self.test_dir)
        return sorted((i["rule"], i["subject"]) for i in self.provider.check_labels()
                      if i.get("rule") in ("labels.undefined", "labels.broken-string"))

    def test_entries_without_an_empty_line_between(self):
        """A second string in one entry, even past a line of spaces, is never loaded."""
        rows = self._po_rows('msgid ""\nmsgstr ""\n\nmsgctxt "#31000"\nmsgid "A"\nmsgstr ""\n  \n'
                             'msgctxt "#31001"\nmsgid "B"\nmsgstr ""\n')
        self.assertEqual(rows, [("labels.broken-string", "31001"), ("labels.undefined", "31001")])

    def test_strings_before_the_header(self):
        """A file whose first entry is a string is refused whole, every id in it undefined."""
        rows = self._po_rows('msgctxt "#31000"\nmsgid "A"\nmsgstr ""\n\nmsgctxt "#31001"\nmsgid "B"\nmsgstr ""\n')
        self.assertEqual(rows, [("labels.broken-string", "resource.language.en_gb"),
                                ("labels.undefined", "31000"), ("labels.undefined", "31001")])

    def test_non_ascii_digit_label_is_text(self):
        """A label of a non-ASCII digit is text, not a string id."""
        with open(os.path.join(self.test_dir, "16x9", "Home.xml"), "w", encoding="utf-8") as f:
            f.write('<window><controls><control type="label"><label>²</label></control>'
                    '<control type="label"><label fallback="³">$INFO[ListItem.Label]</label></control>'
                    '</controls></window>')
        self.provider.init_addon(self.test_dir)
        undefined = [i["subject"] for i in self.provider.check_labels() if i.get("rule") == "labels.undefined"]
        self.assertEqual(undefined, [])

    def test_untranslated_label_detected(self):
        """Test detection of untranslated (hardcoded) label text."""
        home_xml = """<?xml version="1.0" encoding="UTF-8"?>
<window>
    <controls>
        <control type="button" id="100">
            <label>Untranslated Button Text</label>
        </control>
    </controls>
</window>"""
        xml_path = os.path.join(self.test_dir, "16x9", "Home.xml")
        with open(xml_path, "w", encoding="utf-8") as f:
            f.write(home_xml)

        self.provider.init_addon(self.test_dir)
        checker = LabelCheck(self.provider.addon, self.provider.get_po_files, validation_index=self.provider.get_validation_index())
        issues = checker.check()

        untranslated_issues = [i for i in issues if "not translated" in i.get("message", "").lower()]
        self.assertTrue(len(untranslated_issues) > 0, "Should detect untranslated label text")
        self.assertIn("Untranslated Button Text", untranslated_issues[0]["message"])

    def test_every_addon_type_id_read_as_an_addon_id(self):
        """An id of any add-on type, repository included, gets the add-on id message."""
        home_xml = """<?xml version="1.0" encoding="UTF-8"?>
<window>
    <controls>
        <control type="label" id="100">
            <label>screensaver.arctic.mirage</label>
        </control>
        <control type="label" id="101">
            <label>repository.xbmc.org</label>
        </control>
    </controls>
</window>"""
        xml_path = os.path.join(self.test_dir, "16x9", "Home.xml")
        with open(xml_path, "w", encoding="utf-8") as f:
            f.write(home_xml)

        self.provider.init_addon(self.test_dir)
        checker = LabelCheck(self.provider.addon, self.provider.get_po_files, validation_index=self.provider.get_validation_index())
        messages = [i.get("message", "") for i in checker.check()]

        for addon_id in ("screensaver.arctic.mirage", "repository.xbmc.org"):
            self.assertIn(f"Possible addon ID: {addon_id}.", " ".join(messages))
        self.assertFalse([m for m in messages if "not translated" in m.lower()])

    def test_hex_color_passes_and_a_bare_info_asks_for_its_wrapper(self):
        """A hex color is not untranslated text; a bare info Kodi knows asks for its $INFO[]."""
        with open(os.path.join(self.test_dir, "16x9", "Home.xml"), "w", encoding="utf-8") as f:
            f.write('<window><controls><control type="label"><label>FF00ff00</label></control>'
                    '<control type="label"><label>Player.Title</label></control>'
                    '<control type="label"><label>Hello.World</label></control></controls></window>')
        self.provider.init_addon(self.test_dir)
        messages = sorted(i["message"] for i in self.provider.check_labels() if i.get("file"))
        self.assertEqual(len(messages), 2)
        self.assertIn("not translated: Hello.World", messages[0])
        self.assertTrue(messages[1].startswith("Possible missing $INFO[] wrapper: Player.Title."))

    def test_image_name_an_action_takes_is_not_untranslated(self):
        """An image name passes only when an action of its own item takes that exact name."""
        passing = [
            ("hevc.png", "Skin.SetString($VAR[Target],hevc.png)"),
            ("divx 4.PNG", 'SetProperty(Flag,"divx 4.PNG",Home)'),
            ("flag (1).jpg", "RunScript(script.flags, flag (1).jpg)"),
        ]
        reported = [
            ("alone.png", "noop"),
            ("other.png", "Skin.SetString(Flag,another.png)"),
            ("part.png", "Skin.SetString(Flag,flags/part.png)"),
            ("Pick sentence.png", "Skin.SetString(Flag,sentence.png)"),
            ("Dolby Vision", "Skin.SetString(Flag,Dolby Vision)"),
            ("neighbor.png", "Skin.SetString(Flag,hevc.png)"),
        ]
        items = "".join(f"<item><label>{label}</label><onclick>{action}</onclick></item>"
                        for label, action in passing + reported)
        with open(os.path.join(self.test_dir, "16x9", "Home.xml"), "w", encoding="utf-8") as f:
            f.write(f'<window><controls><control type="list" id="50"><onclick>SetProperty(a,neighbor.png)</onclick>'
                    f'<content>{items}</content></control></controls></window>')
        self.provider.init_addon(self.test_dir)
        subjects = [i["subject"] for i in self.provider.check_labels() if i["rule"] == "labels.not-translated"]
        self.assertEqual(subjects, [label for label, _action in reported])

    def test_numeric_label_no_untranslated_warning(self):
        """Test that numeric labels don't trigger untranslated warnings."""
        home_xml = """<?xml version="1.0" encoding="UTF-8"?>
<window>
    <controls>
        <control type="button" id="100">
            <label>31001</label>
        </control>
    </controls>
</window>"""
        xml_path = os.path.join(self.test_dir, "16x9", "Home.xml")
        with open(xml_path, "w", encoding="utf-8") as f:
            f.write(home_xml)

        self.provider.init_addon(self.test_dir)
        checker = LabelCheck(self.provider.addon, self.provider.get_po_files, validation_index=self.provider.get_validation_index())
        issues = checker.check()

        untranslated_issues = [i for i in issues if "not translated" in i.get("message", "").lower()]
        self.assertEqual(len(untranslated_issues), 0, "Should not report numeric labels as untranslated")

    def test_localize_expression_no_untranslated_warning(self):
        """Test that $LOCALIZE expressions don't trigger untranslated warnings."""
        home_xml = """<?xml version="1.0" encoding="UTF-8"?>
<window>
    <controls>
        <control type="button" id="100">
            <label>$LOCALIZE[31001]</label>
        </control>
    </controls>
</window>"""
        xml_path = os.path.join(self.test_dir, "16x9", "Home.xml")
        with open(xml_path, "w", encoding="utf-8") as f:
            f.write(home_xml)

        self.provider.init_addon(self.test_dir)
        checker = LabelCheck(self.provider.addon, self.provider.get_po_files, validation_index=self.provider.get_validation_index())
        issues = checker.check()

        untranslated_issues = [i for i in issues if "not translated" in i.get("message", "").lower()]
        self.assertEqual(len(untranslated_issues), 0, "Should not report $LOCALIZE expressions as untranslated")

    def test_empty_label_ignored(self):
        """Test that empty labels are ignored."""
        home_xml = """<?xml version="1.0" encoding="UTF-8"?>
<window>
    <controls>
        <control type="button" id="100">
            <label></label>
        </control>
    </controls>
</window>"""
        xml_path = os.path.join(self.test_dir, "16x9", "Home.xml")
        with open(xml_path, "w", encoding="utf-8") as f:
            f.write(home_xml)

        self.provider.init_addon(self.test_dir)
        checker = LabelCheck(self.provider.addon, self.provider.get_po_files, validation_index=self.provider.get_validation_index())
        issues = checker.check()

        self.assertIsInstance(issues, list)

    def test_xml_filename_in_label_ignored(self):
        """Test that XML filenames in labels are not flagged as untranslated."""
        home_xml = """<?xml version="1.0" encoding="UTF-8"?>
<window>
    <controls>
        <control type="button" id="100">
            <label>SomeInclude.xml</label>
        </control>
    </controls>
</window>"""
        xml_path = os.path.join(self.test_dir, "16x9", "Home.xml")
        with open(xml_path, "w", encoding="utf-8") as f:
            f.write(home_xml)

        self.provider.init_addon(self.test_dir)
        checker = LabelCheck(self.provider.addon, self.provider.get_po_files, validation_index=self.provider.get_validation_index())
        issues = checker.check()

        untranslated_issues = [i for i in issues if "not translated" in i.get("message", "").lower()]
        self.assertEqual(len(untranslated_issues), 0, "Should not report .xml filenames as untranslated")

    def test_single_character_label_ignored(self):
        """Test that single-character labels are ignored."""
        home_xml = """<?xml version="1.0" encoding="UTF-8"?>
<window>
    <controls>
        <control type="button" id="100">
            <label>X</label>
        </control>
    </controls>
</window>"""
        xml_path = os.path.join(self.test_dir, "16x9", "Home.xml")
        with open(xml_path, "w", encoding="utf-8") as f:
            f.write(home_xml)

        self.provider.init_addon(self.test_dir)
        checker = LabelCheck(self.provider.addon, self.provider.get_po_files, validation_index=self.provider.get_validation_index())
        issues = checker.check()

        untranslated_issues = [i for i in issues if "not translated" in i.get("message", "").lower() and "'X'" in i.get("message", "")]
        self.assertEqual(len(untranslated_issues), 0, "Should not report single-character labels as untranslated")

    def test_skinshortcuts_includes_ignored(self):
        """Test that script-skinshortcuts-includes.xml is ignored (user-entered labels)."""
        home_xml = """<?xml version="1.0" encoding="UTF-8"?>
<window>
    <controls>
        <control type="button" id="100">
            <label>Normal Untranslated</label>
        </control>
    </controls>
</window>"""
        xml_path = os.path.join(self.test_dir, "16x9", "Home.xml")
        with open(xml_path, "w", encoding="utf-8") as f:
            f.write(home_xml)

        shortcuts_xml = """<?xml version="1.0" encoding="UTF-8"?>
<includes>
    <include name="skinshortcuts-template-music">
        <control type="button" id="200">
            <label>User Entered Music Label</label>
        </control>
    </include>
</includes>"""
        shortcuts_path = os.path.join(self.test_dir, "16x9", "script-skinshortcuts-includes.xml")
        with open(shortcuts_path, "w", encoding="utf-8") as f:
            f.write(shortcuts_xml)

        self.add_import(self.test_dir, "script.skinshortcuts")
        self.provider.init_addon(self.test_dir)
        checker = LabelCheck(self.provider.addon, self.provider.get_po_files, validation_index=self.provider.get_validation_index())
        issues = checker.check()

        normal_issues = [i for i in issues if "Normal Untranslated" in i.get("message", "")]
        self.assertTrue(len(normal_issues) > 0, "Should flag untranslated labels in normal windows")

        skinshortcuts_issues = [i for i in issues if "User Entered Music Label" in i.get("message", "")]
        self.assertEqual(len(skinshortcuts_issues), 0, "Should ignore labels in script-skinshortcuts-includes.xml")

    def test_kodi_core_labels_recognized(self):
        """Test that Kodi core labels are recognized."""
        if not self.provider.settings.get("kodi_path"):
            self.skipTest("Kodi installation path not configured - cannot test core labels")

        core_labels_xml = """<?xml version="1.0" encoding="UTF-8"?>
<window>
    <controls>
        <control type="label" id="1"><label>24998</label></control>
        <control type="label" id="2"><label>24004</label></control>
        <control type="label" id="3"><label>24043</label></control>
        <control type="label" id="4"><label>24996</label></control>
        <control type="label" id="5"><label>23054</label></control>
        <control type="label" id="6"><label>24001</label></control>
        <control type="label" id="7"><label>137</label></control>
        <control type="label" id="8"><label>849</label></control>
        <control type="label" id="9"><label>1000</label></control>
    </controls>
</window>"""
        xml_path = os.path.join(self.test_dir, "16x9", "Test.xml")
        with open(xml_path, "w", encoding="utf-8") as f:
            f.write(core_labels_xml)

        self.provider.init_addon(self.test_dir)
        issues = self.provider.check_labels()

        undefined_issues = [
            i for i in issues
            if "not defined" in i.get("message", "").lower()
        ]

        undefined_label_ids = [i.get("name") for i in undefined_issues]
        core_label_ids = ["24998", "24004", "24043", "24996", "23054", "24001", "137", "849", "1000"]

        for label_id in core_label_ids:
            self.assertNotIn(
                label_id,
                undefined_label_ids,
                f"Core Kodi label {label_id} should not be flagged as undefined"
            )

    def test_localize_format_with_core_labels(self):
        """A $LOCALIZE[] of a Kodi core label id is not reported as undefined."""
        if not self.provider.settings.get("kodi_path"):
            self.skipTest("Kodi installation path not configured - cannot test core labels")

        localize_xml = """<?xml version="1.0" encoding="UTF-8"?>
<window>
    <controls>
        <control type="label" id="1"><label>$LOCALIZE[137]</label></control>
        <control type="label" id="2"><label>$LOCALIZE[24998]</label></control>
        <control type="label" id="3"><label>$LOCALIZE[849]</label></control>
    </controls>
</window>"""
        xml_path = os.path.join(self.test_dir, "16x9", "Localize.xml")
        with open(xml_path, "w", encoding="utf-8") as f:
            f.write(localize_xml)

        self.provider.init_addon(self.test_dir)
        issues = self.provider.check_labels()

        undefined_issues = [
            i for i in issues
            if "not defined" in i.get("message", "").lower()
        ]

        undefined_label_ids = [i.get("name") for i in undefined_issues]
        localize_label_ids = ["137", "24998", "849"]

        for label_id in localize_label_ids:
            self.assertNotIn(
                label_id,
                undefined_label_ids,
                f"$LOCALIZE[{label_id}] should not be flagged as undefined"
            )


if __name__ == "__main__":
    unittest.main()
