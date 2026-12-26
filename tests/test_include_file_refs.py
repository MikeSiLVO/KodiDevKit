"""Resolving `<include file>` references: the jump target and the issue raised when one breaks."""

import os
import sys
import shutil
import tempfile
import unittest
from typing import Optional

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from lxml import etree as ET

from libs.infoprovider.provider import InfoProvider
from libs.skin.generated import Generated
from libs.skin.skin import Skin
from libs.validation.include import ValidationInclude, check_include_file_ref, resolve_include_file

ADDON_XML = """<?xml version="1.0" encoding="UTF-8"?>
<addon id="skin.test" version="1.0.0" name="Test Skin" provider-name="test">
    <extension point="xbmc.gui.skin" defaultthemename="Textures.xbt">
        <res width="1920" height="1080" aspect="16x9" default="true" folder="16x9" />
    </extension>
</addon>"""


class _Addon:
    def __init__(self, path, xml_folders):
        self.path = path
        self.xml_folders = xml_folders
        self.default_xml_folder: Optional[str] = None
        self.api_version = "piers"
        self.notices = []
        self.add_notice = self.notices.append
        self.imports()

    def imports(self, *addon_ids):
        """Make addon.xml import the add-ons and nothing else."""
        imports = "".join(f'<import addon="{addon_id}"/>' for addon_id in addon_ids)
        self.root = ET.fromstring(f"<addon><requires>{imports}</requires></addon>")
        self.generated = Generated(self)

    def targets_release(self, _name):
        """True, as on the newest release."""
        return True

    def release_label(self, name):
        """The bare release name, no Kodi version before it."""
        return name


class _Base(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.root, "16x9"))
        for name in ("Includes_Maps.xml", "Home.xml"):
            with open(os.path.join(self.root, "16x9", name), "w", encoding="utf8") as f:
                f.write("<includes/>")
        self.addon = _Addon(self.root, ["16x9"])

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)


class TestResolve(_Base):
    """`resolve_include_file` reports the path only when the name matches the disk exactly."""

    def test_exact_name_resolves(self):
        path, actual = resolve_include_file(self.addon, "16x9", "Includes_Maps.xml")
        self.assertEqual(path, os.path.join(self.root, "16x9", "Includes_Maps.xml"))
        self.assertIsNone(actual)

    def test_wrong_case_reports_the_real_name(self):
        path, actual = resolve_include_file(self.addon, "16x9", "includes_maps.xml")
        self.assertIsNone(path)
        self.assertEqual(actual, "Includes_Maps.xml")

    def test_absent_file_resolves_to_nothing(self):
        self.assertEqual(resolve_include_file(self.addon, "16x9", "Nope.xml"), (None, None))

    def test_unreadable_folder_is_skipped_not_raised(self):
        self.assertEqual(resolve_include_file(self.addon, "nosuchfolder", "Nope.xml"), (None, None))

    def test_reference_into_a_subfolder_resolves(self):
        """A path below the resolution folder opens, its case checked part by part."""
        os.makedirs(os.path.join(self.root, "16x9", "Sub"))
        nested = os.path.join(self.root, "16x9", "Sub", "Data.xml")
        with open(nested, "w", encoding="utf8") as f:
            f.write("<includes/>")
        self.assertEqual(resolve_include_file(self.addon, "16x9", "Sub/Data.xml"), (nested, None))
        self.assertEqual(resolve_include_file(self.addon, "16x9", "sub/Data.xml"), (None, "Sub/Data.xml"))

    def test_other_resolution_folder_is_searched(self):
        """A file the folder lacks is opened from the default folder, never from any other one."""
        for folder in ("1080i", "4x3"):
            os.makedirs(os.path.join(self.root, folder))
            with open(os.path.join(self.root, folder, "Shared.xml"), "w", encoding="utf8") as f:
                f.write("<includes/>")
        self.addon.xml_folders = ["16x9", "1080i", "4x3"]
        self.addon.default_xml_folder = "1080i"
        path, _ = resolve_include_file(self.addon, "16x9", "Shared.xml")
        self.assertEqual(path, os.path.join(self.root, "1080i", "Shared.xml"))
        self.addon.default_xml_folder = "16x9"
        self.assertEqual(resolve_include_file(self.addon, "16x9", "Shared.xml"), (None, None))


class TestIssue(_Base):
    """`check_include_file_ref` raises an issue only for a reference Kodi cannot open."""

    def test_good_reference_is_silent(self):
        self.assertIsNone(check_include_file_ref(self.addon, "16x9", "Includes_Maps.xml"))

    def test_case_mismatch_names_the_real_file(self):
        issue = check_include_file_ref(self.addon, "16x9", "includes_maps.xml")
        assert issue is not None
        self.assertIn("Case mismatch for 'includes_maps.xml'", issue["message"])
        self.assertIn("Includes_Maps.xml", issue["message"])
        self.assertEqual(issue["severity"], "error")

    def test_missing_file_is_reported(self):
        issue = check_include_file_ref(self.addon, "16x9", "Nope.xml")
        assert issue is not None
        self.assertIn("Missing include file 'Nope.xml'", issue["message"])

    def test_surrounding_whitespace_is_trimmed(self):
        self.assertIsNone(check_include_file_ref(self.addon, "16x9", "  Includes_Maps.xml  "))

    def test_file_an_imported_script_writes(self):
        """Absent, it is a notice when addon.xml imports its script, else a missing file."""
        name = "script-skinshortcuts-includes.xml"
        issue = check_include_file_ref(self.addon, "16x9", name)
        assert issue is not None
        self.assertEqual(issue["message"], f"Missing include file '{name}'; script.skinshortcuts writes it, but "
                                           f"addon.xml does not import that add-on")
        self.addon.imports("script.skinshortcuts")
        self.assertIsNone(check_include_file_ref(self.addon, "16x9", name))
        self.assertEqual(self.addon.notices, [f"{name} is not in this copy of the skin; script.skinshortcuts writes it "
                                              f"when Kodi runs, so its contents were not checked"])
        issue = check_include_file_ref(self.addon, "16x9", "script-other-includes.xml")
        assert issue is not None
        self.assertEqual(issue["message"], "Missing include file 'script-other-includes.xml'")

    def test_reference_built_from_a_parameter_is_skipped(self):
        self.assertIsNone(check_include_file_ref(self.addon, "16x9", "$PARAM[layout].xml"))

    def test_empty_reference_is_skipped(self):
        self.assertIsNone(check_include_file_ref(self.addon, "16x9", ""))

    def test_reference_outside_the_skin_is_reported(self):
        """A relative or absolute path leaving the skin folder is named as outside it."""
        outside = os.path.join(os.path.dirname(self.root), "Outside.xml")
        for ref in ("../../Outside.xml", outside):
            issue = check_include_file_ref(self.addon, "16x9", ref)
            assert issue is not None
            self.assertIn("is outside the skin folder", issue["message"])


class TestCheckFileReportsIt(unittest.TestCase):
    """Include file references in a loaded skin: each broken one reported, none outside loaded."""

    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.test_dir, "16x9"))
        with open(os.path.join(self.test_dir, "addon.xml"), "w", encoding="utf-8") as f:
            f.write(ADDON_XML)
        self._write("Includes_Maps.xml", "<includes/>")

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def _write(self, name, body):
        """Write a file under the temporary skin's 16x9 folder and return its path."""
        path = os.path.join(self.test_dir, "16x9", name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(body)
        return path

    def _issues(self, path):
        provider = InfoProvider()
        provider.addon = Skin(path=self.test_dir, settings={})
        provider.settings = {}
        return [i for i in (provider.check_file(path) or [])
                if "Case mismatch" in i["message"] or "Missing include file" in i["message"]]

    def test_mis_cased_reference_is_located(self):
        path = self._write("Includes.xml",
                           '<includes>\n<include file="includes_maps.xml" />\n</includes>')
        issues = self._issues(path)
        self.assertEqual(len(issues), 1)
        self.assertIn("Case mismatch for 'includes_maps.xml'", issues[0]["message"])
        self.assertIn("Includes_Maps.xml", issues[0]["message"])
        self.assertEqual(issues[0]["line"], 2)
        self.assertEqual(issues[0]["severity"], "error")

    def test_matching_reference_is_silent(self):
        path = self._write("Includes.xml",
                           '<includes><include file="Includes_Maps.xml" /></includes>')
        self.assertEqual(self._issues(path), [])

    def test_commented_out_reference_is_ignored(self):
        path = self._write("Includes.xml",
                           '<includes><!-- <include file="Gone.xml" /> --></includes>')
        self.assertEqual(self._issues(path), [])

    def test_reference_from_a_window_file_is_checked(self):
        """A missing include file named in a window file is reported too."""
        # Kodi loads file= from any resolved node, window files too
        path = self._write("Home.xml", '<window>\n<include file="Nope.xml" />\n</window>')
        issues = self._issues(path)
        self.assertEqual(len(issues), 1)
        self.assertIn("Missing include file 'Nope.xml'", issues[0]["message"])

    def test_include_file_outside_the_skin_is_never_loaded(self):
        """Definitions in a file outside the skin folder stay out of the include map."""
        outside = os.path.join(os.path.dirname(self.test_dir), os.path.basename(self.test_dir) + "-out.xml")
        with open(outside, "w", encoding="utf-8") as f:
            f.write('<includes><include name="Leak"><definition/></include></includes>')
        self.addCleanup(os.remove, outside)
        rel = "../../" + os.path.basename(outside)
        self._write("Includes.xml", f'<includes><include file="{rel}"/><include file="{outside}"/></includes>')
        self._write("Home.xml", f'<window><include file="{rel}">Leak</include></window>')
        skin = Skin(path=self.test_dir, settings={})
        ValidationInclude(skin).check()
        self.assertNotIn("Leak", skin.include_map.get("16x9", {}))

    def test_file_a_window_calls_loads_with_the_maps(self):
        """A file a window's call names loads with the skin, and the include check adds none."""
        self._write("Includes.xml", "<includes/>")
        self._write("Extra.xml", '<includes><include name="Extra"><control type="label"/></include>'
                                 '<variable name="V"><value>x</value></variable></includes>')
        self._write("Home.xml", '<window><controls><include file="Extra.xml">Extra</include></controls></window>')
        skin = Skin(path=self.test_dir, settings={})
        self.assertIn("Extra", skin.include_map["16x9"])
        self.assertIn("V", skin.variable_map["16x9"])
        loaded = list(skin.include_files["16x9"])
        ValidationInclude(skin).check()
        self.assertEqual(skin.include_files["16x9"], loaded)

    def test_file_without_includes_root_loads_nothing(self):
        """An included file whose root is not <includes> defines nothing and is reported."""
        self._write("Includes.xml", '<includes><include file="NotIncludes.xml"/><include file="Upper.xml"/></includes>')
        self._write("NotIncludes.xml", '<window><constant name="FromWindow">77</constant></window>')
        self._write("Upper.xml", '<Includes><constant name="FromUpper">5</constant></Includes>')
        skin = Skin(path=self.test_dir, settings={})
        self.assertNotIn("FromWindow", skin.constant_map["16x9"])
        self.assertIn("FromUpper", skin.constant_map["16x9"])
        issue = check_include_file_ref(skin, "16x9", "NotIncludes.xml") or {}
        self.assertEqual((issue.get("rule"), issue.get("message")), (
            "xml.missing-include-file",
            "Include file 'NotIncludes.xml' has the root <window>, not <includes>, so Kodi loads nothing from it"))
        self.assertIsNone(check_include_file_ref(skin, "16x9", "Upper.xml"))

    def test_saving_a_window_that_calls_a_new_file_loads_it(self):
        """A window saved with a call naming a file not loaded yet reloads the maps with it."""
        self._write("Includes.xml", "<includes/>")
        self._write("Extra.xml", '<includes><include name="Extra"><control type="label"/></include></includes>')
        home = self._write("Home.xml", "<window><controls/></window>")
        skin = Skin(path=self.test_dir, settings={})
        self.assertNotIn("Extra", skin.include_map["16x9"])
        self._write("Home.xml", '<window><controls><include file="Extra.xml">Extra</include></controls></window>')
        skin.reload(home)
        self.assertIn("Extra", skin.include_map["16x9"])

    def _font_rows(self, *called):
        """Undefined or unused include rows, then missing font rows, with the calls in Font.xml."""
        self._write("Font.xml", f'<fonts>{called[0]}<fontset id="Default">{"".join(called[1:])}</fontset></fonts>')
        self._write("Home.xml", '<window><controls><control type="label"><font>font13</font></control></controls></window>')
        provider = InfoProvider()
        provider.settings = {}
        provider.init_addon(self.test_dir)
        rows = provider.check_includes() + provider.check_fonts()
        return [(r["rule"], r["subject"]) for r in rows
                if r["rule"] in ("includes.undefined", "includes.unused", "fonts.undefined", "fonts.missing-font13")]

    def test_files_font_xml_calls_supply_its_fonts(self):
        """Fonts come from a file loaded at the top and one named on the call itself."""
        self._write("Includes.xml", "<includes/>")
        self._write("fonts/Params.xml", '<includes><include name="Set"><definition><font><name>$PARAM[name]</name>'
                                        '<filename>a.ttf</filename></font></definition></include></includes>')
        self._write("fonts/Plain.xml", '<includes><include name="Plain"><font><name>font13</name>'
                                       '<filename>a.ttf</filename></font></include></includes>')
        load = '<include file="fonts/Params.xml"/>'
        call = '<include content="Set"><param name="name" value="font13"/></include>'
        self.assertEqual(self._font_rows(load, call, '<include file="fonts/Plain.xml">Plain</include>'), [])
        self.assertEqual(self._font_rows("", call), [("includes.undefined", "Set"), ("fonts.missing-font13", "font13"),
                                                     ("fonts.undefined", "font13")])

    def test_font_xml_calls_load_before_window_calls(self):
        """A name defined in a file Font.xml calls and in one a window calls keeps the first."""
        self._write("Includes.xml", "<includes/>")
        for name in ("Fonts", "Window"):
            self._write(f"{name}.xml", f'<includes><include name="Same"><{name.lower()}/></include></includes>')
        self._write("Font.xml", '<fonts><include file="Fonts.xml"/></fonts>')
        self._write("Home.xml", '<window><controls><include file="Window.xml">Same</include></controls></window>')
        skin = Skin(path=self.test_dir, settings={})
        self.assertEqual(os.path.basename(skin.include_map["16x9"]["Same"][2]), "Fonts.xml")

    def test_saving_font_xml_or_a_file_it_calls_reloads_them(self):
        """Fonts follow an edit to Font.xml's calls and to the file they name."""
        def fonts(path):
            skin.reload(path)
            return [font["name"] for font in skin.fonts["16x9"]]

        body = '<includes><include name="Set"><font><name>{}</name><filename>a.ttf</filename></font></include></includes>'
        self._write("Includes.xml", "<includes/>")
        called = self._write("Set.xml", body.format("font13"))
        font_xml = self._write("Font.xml", '<fonts><fontset id="Default"/></fonts>')
        skin = Skin(path=self.test_dir, settings={})
        self.assertEqual(fonts(font_xml), [])
        self._write("Font.xml", '<fonts><fontset id="Default"><include file="Set.xml">Set</include></fontset></fonts>')
        self.assertEqual(fonts(font_xml), ["font13"])
        self._write("Set.xml", body.format("font20_title"))
        self.assertEqual(fonts(called), ["font20_title"])
        self._write("Font.xml", '<fonts><fontset id="Default"/></fonts>')
        self.assertEqual(fonts(font_xml), [])
        self.assertNotIn("Set", skin.include_map["16x9"])

    def test_include_files_in_a_subfolder_load(self):
        """Nested file paths are taken from the resolution folder, and each file is checked."""
        self._write("Includes.xml", '<includes><include file="Data/A.xml"/></includes>')
        self._write("Data/A.xml", '<includes><include file="Data/B.xml"/></includes>')
        nested = self._write("Data/B.xml", '<includes><include name="Deep"><control type="label"/>'
                                           '</include></includes>')
        self._write("Home.xml", "<window><controls><include>Deep</include></controls></window>")
        provider = InfoProvider()
        provider.addon = skin = Skin(path=self.test_dir, settings={})
        provider.settings = {}
        self.assertIn("Deep", skin.include_map["16x9"])
        self.assertIn(nested, skin.include_files["16x9"])
        self.assertIn(os.path.join("Data", "B.xml"), skin.window_files["16x9"])
        self.assertEqual(skin.xml_folder_of(nested), "16x9")
        self.assertEqual([i for i in provider.check_values() if "include file" in i["message"]], [])

    def test_reported_once(self):
        # check_values runs check_file over every file, so a second call site would double it.
        self._write("Includes.xml",
                    '<includes><include file="includes_maps.xml" /></includes>')
        provider = InfoProvider()
        provider.addon = Skin(path=self.test_dir, settings={})
        provider.settings = {}
        found = [i for i in provider.check_values() if "Case mismatch for" in i["message"]]
        self.assertEqual(len(found), 1)

    def test_full_run_checks_font_xml(self):
        """Missing files Font.xml calls, and a Font.xml that does not parse, are reported once."""
        def rows(text):
            self._write("Font.xml", text)
            provider = InfoProvider()
            provider.settings = {}
            provider.init_addon(self.test_dir)
            return [(r["rule"], r["subject"], os.path.basename(r["file"]), r["line"]) for r in provider.check_values()]

        self._write("Includes.xml", "<includes/>")
        self.assertEqual(rows('<fonts>\n<include file="Top.xml"/>\n<fontset id="Default">'
                              '<include file="In.xml">Set</include></fontset></fonts>'),
                         [("xml.missing-include-file", "Top.xml", "Font.xml", 2),
                          ("xml.missing-include-file", "In.xml", "Font.xml", 3)])
        broken = rows('<fonts><fontset id="Default"><font></fontset></fonts>')
        self.assertEqual([(rule, name) for rule, _subject, name, _line in broken], [("xml.parse-error", "Font.xml")])


class TestResourceIncludes(unittest.TestCase):
    """Include calls into a resource add-on, installed beside the skin or not."""

    URL = "resource://resource.skin.kit/includes/Kit.xml"

    def setUp(self):
        """Set up a Kodi 22 skin whose window calls an include from a resource add-on."""
        self.addons = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.addons, ignore_errors=True)
        self._write("skin.test/addon.xml", ADDON_XML.replace("<extension", '<requires><import addon="xbmc.gui" '
                                                                          'version="5.18.0"/></requires><extension', 1))
        self._write("skin.test/16x9/Includes.xml", "<includes/>")
        self._write("skin.test/16x9/Home.xml",
                    f'<window><controls><include file="{self.URL}">Frame</include></controls></window>')

    def _write(self, rel, text):
        """Write a file under the temporary add-ons folder, making its folders."""
        path = os.path.join(self.addons, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf8") as f:
            f.write(text)

    def _run(self, **settings):
        """Rule and subject of the include and include file rows, and the add-on's notices."""
        provider = InfoProvider()
        provider.settings = settings
        provider.addon = Skin(path=os.path.join(self.addons, "skin.test"), settings=settings)
        rows = provider.check_includes() + provider.check_values()
        kept = [(r["rule"], r["subject"]) for r in rows if r["rule"].startswith("includes.") or "include-file" in r["rule"]]
        return sorted(kept), [notice for notice in provider.addon.notices if "resource.skin.kit" in notice]

    def test_installed_add_on_supplies_its_includes(self):
        """The called file's names are defined, and none of its own are reported as unused."""
        self._write("resource.skin.kit/resources/includes/Kit.xml",
                    '<includes><include name="Frame"><control type="label"/></include><include name="Other">'
                    '<control type="label"/></include><variable name="V"><value>x</value></variable></includes>')
        self.assertEqual(self._run(), ([], []))
        self._write("skin.test/16x9/Home.xml", f'<window><controls><include file="{self.URL}">Frame</include>'
                                               '<include>Gone</include></controls></window>')
        self.assertEqual(self._run(), ([("includes.undefined", "Gone")], []))

    def test_add_on_that_is_not_installed(self):
        """Without the add-on the call is a notice, not an undefined include."""
        rows, notices = self._run()
        self.assertEqual(rows, [])
        self.assertEqual(len(notices), 1)
        self.assertIn("resource.skin.kit is not installed", notices[0])

    def test_add_on_under_the_kodi_folders(self):
        """The add-on is also found in the addons folder of kodi_path and of userdata_folder."""
        kodi = os.path.join(self.addons, "kodi")
        self._write("kodi/portable_data/addons/resource.skin.kit/resources/includes/Kit.xml",
                    '<includes><include name="Frame"><control type="label"/></include></includes>')
        self.assertEqual(self._run(kodi_path=kodi, portable_mode=True), ([], []))
        home = os.path.join(kodi, "portable_data")
        self.assertEqual(self._run(userdata_folder=home), ([], []))
        self.assertEqual(self._run(userdata_folder=os.path.join(home, "userdata") + os.sep), ([], []))
        self.assertEqual(len(self._run(kodi_path=kodi)[1]), 1)

    def test_calls_kodi_loads_nothing_from(self):
        """A missing file, an older release and a load under <includes> are errors."""
        os.makedirs(os.path.join(self.addons, "resource.skin.kit", "resources"))
        missing = ("xml.missing-include-file", self.URL)
        self.assertIn(missing, self._run()[0])
        self.assertIn(missing, self._run(kodi_release="omega")[0])
        self._write("skin.test/16x9/Home.xml", "<window/>")
        self._write("skin.test/16x9/Includes.xml", f'<includes><include file="{self.URL}"/></includes>')
        self.assertEqual(self._run(), ([missing], []))


class TestDefaultFolderFallback(unittest.TestCase):
    """Includes.xml and Font.xml an xml folder lacks, taken from the default folder."""

    def test_second_folder_uses_the_default_folders_files(self):
        """A 4x3 folder holding only Home.xml reads includes and fonts from the default 720p."""
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        files = {
            "addon.xml": '<addon id="skin.test" version="1.0.0"><requires><import addon="xbmc.gui" '
                         'version="5.17.0"/></requires><extension point="xbmc.gui.skin">'
                         '<res width="1280" height="720" default="true" folder="720p"/>'
                         '<res width="1024" height="768" folder="4x3"/></extension></addon>',
            "720p/Includes.xml": '<includes><include name="Btn"><width>200</width></include></includes>',
            "720p/Font.xml": '<fonts><fontset id="Default"><include file="Set.xml">Set</include></fontset></fonts>',
            "720p/Set.xml": '<includes><include name="Set"><font><name>font13</name>'
                            '<filename>a.ttf</filename><size>13</size></font></include></includes>',
            "720p/Home.xml": '<window><controls><control type="label"><include>Btn</include>'
                             '<font>font13</font></control></controls></window>',
            "4x3/Home.xml": '<window><controls><control type="label"><include>Btn</include>'
                            '<font>font13</font></control></controls></window>',
            "fonts/a.ttf": "",
        }
        for rel, text in files.items():
            os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
            with open(os.path.join(root, rel), "w", encoding="utf-8") as f:
                f.write(text)
        provider = InfoProvider()
        provider.settings = {}
        provider.init_addon(root)
        rows = provider.check_includes() + provider.check_fonts()
        rules = ("includes.undefined", "includes.unused", "fonts.undefined")
        self.assertEqual([r["rule"] for r in rows if r["rule"] in rules], [])


if __name__ == "__main__":
    unittest.main()
