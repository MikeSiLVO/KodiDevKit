"""Skin or plain add-on by the first non-metadata extension, and the checks of the latter."""

import os
import sys
import tempfile
import unittest

package_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if package_dir not in sys.path:
    sys.path.insert(0, package_dir)

from libs.addon.addon import Addon
from libs.infoprovider.provider import InfoProvider
from libs.skin.skin import Skin

SKIN_EXT = '<extension point="xbmc.gui.skin"><res folder="1080i" default="true"/></extension>'
SCRIPT_EXT = '<extension point="xbmc.python.script" library="default.py"/>'
META_EXT = '<extension point="xbmc.addon.metadata"><platform>all</platform></extension>'


class TestAddonType(unittest.TestCase):
    """Tests for which class Addon.by_project picks from the first non-metadata extension."""

    def _load(self, extensions):
        """Load an addon.xml importing xbmc.python and return the class by_project builds."""
        with tempfile.TemporaryDirectory() as path:
            os.makedirs(os.path.join(path, "1080i"))
            with open(os.path.join(path, "addon.xml"), "w", encoding="utf-8") as f:
                f.write('<addon id="x" version="1.0.0"><requires>'
                        '<import addon="xbmc.python" version="3.0.1"/></requires>'
                        f"{extensions}</addon>")
            return type(Addon.by_project(path, {}))

    def test_skin_that_ships_a_script_is_a_skin(self):
        """A skin importing xbmc.python for a bundled script still loads as a skin."""
        self.assertIs(self._load(META_EXT + SKIN_EXT + SCRIPT_EXT), Skin)

    def test_res_without_folder_reads_the_skin_root(self):
        """A <res> with no folder attribute loads, its xml read from the add-on root."""
        with tempfile.TemporaryDirectory() as path:
            with open(os.path.join(path, "addon.xml"), "w", encoding="utf-8") as f:
                f.write('<addon id="x" version="1.0.0"><extension point="xbmc.gui.skin">'
                        '<res width="1280" height="720" default="true"/></extension></addon>')
            with open(os.path.join(path, "Includes.xml"), "w", encoding="utf-8") as f:
                f.write('<includes><constant name="W">1</constant></includes>')
            skin = Addon.by_project(path, {})
            assert isinstance(skin, Skin)
            self.assertEqual(skin.xml_folders, [""])
            self.assertIn("W", skin.constant_map[""])

    def test_script_listed_first_is_an_addon(self):
        """An add-on whose first extension is a script loads as a plain add-on."""
        self.assertIs(self._load(SCRIPT_EXT + SKIN_EXT), Addon)


class TestAddonWindows(unittest.TestCase):
    """Checks of a script add-on's windows, which run inside whatever skin is active."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "script.x")
        self._write("addon.xml", f'<addon id="script.x" version="1.0.0">{SCRIPT_EXT}</addon>')

    def _write(self, rel, text):
        path = os.path.join(self.path, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def _window(self, rel, controls):
        """Write a window file holding the controls."""
        self._write(f"resources/skins/{rel}", f"<window><controls>{controls}</controls></window>")

    def _rows(self, check):
        """Rule and subject of each row the check gives for the add-on."""
        provider = InfoProvider()
        provider.init_addon(self.path)
        return sorted((r["rule"], r["subject"]) for r in provider.get_check_listitems(check))

    def test_every_window_folder_loads(self):
        """The default folder in any case comes first, then each skin's, whatever its res folder."""
        self._window("skin.estuary/xml/a.xml", "")
        self._window("skin.amber/1080i/a.xml", "")
        self._window("default/1080i/a.xml", "")
        self._write("resources/skins/default/media/a.png", "")
        self._write("resources/skins/default/media/notes.xml", "")
        os.makedirs(os.path.join(self.path, "resources", "skins", "default", "720p"))
        addon = Addon.by_project(self.path, {})
        base = os.path.join("resources", "skins")
        self.assertEqual(addon.xml_folders, [os.path.join(base, "default", "1080i"), os.path.join(base, "skin.amber", "1080i"),
                                             os.path.join(base, "skin.estuary", "xml")])
        self.assertEqual(addon.media_path, os.path.join(self.path, base, "default", "media"))

    def test_images_come_from_the_folder_beside_the_window(self):
        """One in that media folder passes unless miscased or misplaced; others are the skin's."""
        for name in ("own.png", "Case.png", "sub/deep.png"):
            self._write(f"resources/skins/default/media/{name}", "")
        names = ("own.png", "case.png", "deep.png", "dialogs/skin.png", "special://skin/media/own.png")
        controls = "".join(f'<control type="image"><texture>{name}</texture></control>' for name in names)
        self._window("default/1080i/a.xml", controls)
        self.assertEqual(self._rows("image"), [("images.unbundled-case-mismatch", "case.png"), ("images.wrong-path", "deep.png")])
        self._window("skin.estuary/xml/a.xml", '<control type="image"><texture>own.png</texture></control>')
        self.assertEqual(len(self._rows("image")), 2)

    def test_ids_only_the_active_skin_can_define(self):
        """An undefined control is an error unless the window calls includes; a window id never."""
        button = '<control type="button" id="1"><onup>77</onup><onclick>ActivateWindow(1102)</onclick></control>'
        self._window("default/1080i/a.xml", button)
        self._window("default/1080i/b.xml", "<include>Frame</include>" + button.replace("77", "78"))
        self.assertEqual(self._rows("id"), [("ids.undefined-control", "77")])

    def test_labels(self):
        """A bare id of the add-on's own or of nobody is an error; Kodi's and the skin's pass."""
        self._write("resources/language/resource.language.en_gb/strings.po",
                    'msgid ""\nmsgstr ""\n\nmsgctxt "#32001"\nmsgid "Own"\nmsgstr ""\n')
        labels = ("32001", "99999", "31050", "$LOCALIZE[222]", "$ADDON[script.x 32001]")
        self._window("default/1080i/a.xml", "".join(f'<control type="label"><label>{label}</label></control>'
                                                    for label in labels))
        self.assertEqual(self._rows("label"), [("labels.undefined", "32001"), ("labels.undefined", "99999")])
        provider = InfoProvider()
        provider.init_addon(self.path)
        messages = [r["message"] for r in provider.get_check_listitems("label")]
        self.assertTrue(any("$ADDON[script.x 32001]" in message for message in messages))

    def test_names_of_the_active_skin_are_not_checked(self):
        """Variables, maps and includes an add-on's window uses give no rows."""
        self._window("default/1080i/a.xml", '<include>Frame</include><control type="label"><label>$VAR[Title]$MAP[Kind,'
                                            'ListItem.Label]</label></control>')
        self.assertEqual([self._rows(check) for check in ("variable", "map", "include")], [[], [], []])

    def test_include_files_come_from_the_active_skin(self):
        """An include file an add-on's window calls gives no row, a resource add-on's neither."""
        calls = "".join(f'<include file="{name}">Frame</include>' for name in ("Extra.xml", "resource://resource.skin.kit/a.xml"))
        self._window("default/1080i/a.xml", calls)
        provider = InfoProvider()
        provider.init_addon(self.path)
        self.assertEqual(provider.check_values(), [])


if __name__ == "__main__":
    unittest.main()
