"""Names and files Skin Shortcuts and script.skinvariables write for a skin, built or not."""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from libs.infoprovider.provider import InfoProvider

SHORTCUTS = "script-skinshortcuts-includes.xml"
MENUS = '<menus><menu name="mainmenu"/><submenu name="movies"/></menus>'
TEMPLATES = ('<templates><template include="row"/><template><output include="wall"/></template><submenu include="flat"/>'
             '<variables><variable name="Art" output="Slot$PROPERTY[id]Art"/><variable name="Fixed"/>'
             '<variable name="$PROPERTY[any]"/></variables></templates>')
VIEWS = '<views><view id="50"/><rules><content name="tv shows"/></rules></views>'


class TestGenerated(unittest.TestCase):
    """What each script defines, and what the checks make of it when its file is not built."""

    def setUp(self):
        """Point at a skin folder in a temp folder, not made yet."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "skin.test")

    def _write(self, rel, text):
        """Write a file under the skin, making its folders."""
        path = os.path.join(self.path, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text if isinstance(text, str) else json.dumps(text))

    def _provider(self, imported, release="piers", controls="", includes="", **shortcuts):
        """Load a skin importing the script, shortcuts files by keyword: _ is a dot, __ a dash."""
        self._write("addon.xml", f'<addon id="skin.test" version="1.0.0"><requires><import addon="{imported}" '
                                 'version="1.0.0"/></requires><extension point="xbmc.gui.skin"><res width="1920" '
                                 'height="1080" aspect="16:9" default="true" folder="xml"/></extension></addon>')
        self._write("xml/Includes.xml", f"<includes>{includes}</includes>")
        self._write("xml/Home.xml", f"<window><controls>{controls}</controls></window>")
        for name, text in shortcuts.items():
            self._write("shortcuts/" + name.replace("__", "-").replace("_", "."), text)
        provider = InfoProvider()
        provider.settings = {"kodi_release": release}
        provider.init_addon(self.path)
        return provider

    def _defined(self, provider, kind, names):
        """The names of that kind the skin's scripts define."""
        return [name for name in names if provider.addon.generated.defines(kind, name)]

    def test_skinshortcuts_3_names(self):
        """Version 3 names come from menus, templates and views; other names are not defined."""
        provider = self._provider("script.skinshortcuts", menus_xml=MENUS, templates_xml=TEMPLATES, views_xml=VIEWS)
        includes = ["skinshortcuts-mainmenu", "skinshortcuts-mainmenu-submenu", "skinshortcuts-movies",
                    "skinshortcuts-template-row", "skinshortcuts-template-wall", "skinshortcuts-flat",
                    "skinshortcuts-films-customwidget"]
        self.assertEqual(self._defined(provider, "include", [*includes, "skinshortcuts-powermenu", "Row"]), includes)
        self.assertEqual(self._defined(provider, "variable", ["Slot1Art", "Fixed", "Art", "Any"]), ["Slot1Art", "Fixed"])
        expressions = ["ShortcutView_50", "ShortcutView_50_Include", "ShortcutView_Tv_shows_IsGenericPlugin",
                       "ShortcutView_Tv_shows_HasPluginOverride"]
        self.assertEqual(self._defined(provider, "expression", [*expressions, "ShortcutView_51"]), expressions)
        self.assertEqual(provider.addon.generated.script_of(f"xml/{SHORTCUTS}"), "script.skinshortcuts")
        self.assertIsNone(provider.addon.generated.script_of("xml/script-skinshortcuts.xml"))

    def test_skinshortcuts_2_names(self):
        """Version 2 takes any name of its own; the skin's build call and the user choose them."""
        provider = self._provider("script.skinshortcuts", "omega", template_xml=TEMPLATES)
        names = ["skinshortcuts-powermenu", "skinshortcuts-submenu"]
        self.assertEqual(self._defined(provider, "include", [*names, "Row"]), names)

    def test_skinvariables_names(self):
        """Each definition gives a name per item type, container and position, and a parent."""
        source = ('<includes><variable name="A" containers="50...51,60" null_id="true" parent="x"><value/></variable>'
                  '<variable name="B" start="-1" end="1" types="listitem,listitemabsolute"><value/></variable>'
                  '<expression name="E" containers="9">x</expression></includes>')
        listed = [{"name": "J", "values": [{"True": "x"}], "containers": [7]}, {"name": "K", "expression": "x"},
                  {"name": "Empty"}]
        provider = self._provider(
            "script.skinvariables", skinvariables_xml=source, skinvariables__more_json=listed,
            skinvariables__startup_json={"actions": []}, skinviewtypes_json={"prefix": "V", "viewtypes": {"50": "x"}})
        variables = ["A", "A_C50", "A_C51", "A_C60", "A_Container", "A_Parent", "B", "B_-1", "B_1", "B_LIA_0", "J_C7"]
        self.assertEqual(self._defined(provider, "variable", [*variables, "A_C52", "B_2", "E", "Empty", "J_C8"]), variables)
        expressions = ["E", "E_C9", "K", "V_50", "V_50_Include"]
        self.assertEqual(self._defined(provider, "expression", [*expressions, "V_51"]), expressions)
        files = ["script-skinvariables-includes.xml", "script-skinvariables-more-includes.xml",
                 "script-skinviewtypes-includes.xml"]
        written = [*files, "script-skinvariables-startup-includes.xml", "script-skinvariables-viewtypes.xml"]
        self.assertEqual([name for name in written if provider.addon.generated.script_of(name)], files)

    def test_generator_output(self):
        """A generator's file is known per user and profile, its names by its templates' text."""
        self._write("shortcuts/generator/part.xmltemplate",
                    '<include name="Row_{id}"/><variable name="{any}"/><include content="Shared"/>')
        provider = self._provider("script.skinvariables", skinvariables__generator_json={"output": "script-x-{skinuser}.xml"})
        generated = provider.addon.generated
        self.assertEqual(self._defined(provider, "include", ["Row_5", "Row", "skinvariables-home", "Other"]),
                         ["Row_5", "skinvariables-home"])
        self.assertEqual(self._defined(provider, "variable", ["Any"]), [])
        names = ["script-x-.xml", "script-x-mike.xml", "script-x--kodiprofile-0af1.xml", "script-y.xml"]
        self.assertEqual([name for name in names if generated.script_of(name)], names[:3])
        self.assertIn("Shared", generated.template_words)

    def test_names_lead_to_their_shortcuts_element(self):
        """An unbuilt name gives the element it comes from; a plain text template only a line."""
        self._write("shortcuts/generator/part.xmltemplate", 'text\n<include name="Row_{id}"/>')
        templates = '<templates>\n<template include="row"/></templates>'
        provider = self._provider("script.skinshortcuts", menus_xml=MENUS, templates_xml=templates)
        node = provider.addon.return_node("skinshortcuts-template-row", "xml", kinds=("include",))
        self.assertEqual((node["type"], os.path.basename(node["file"]), node["line"]), ("template", "templates.xml", 2))
        self.assertIsNone(provider.addon.return_node("skinshortcuts-template-row", "xml", kinds=("variable",)))
        self.assertIsNone(provider.addon.return_node("skinshortcuts-lost", "xml"))
        provider = self._provider("script.skinvariables", skinvariables__generator_json={"output": "x.xml"})
        self.assertEqual(provider.addon.generated.source_of("include", "Row_5").line, 2)
        self.assertIsNone(provider.addon.return_node("Row_5", "xml"))
        self.assertIsNone(provider.addon.generated.source_of("include", "skinvariables-home"))

    def test_unbuilt_file_gives_a_notice_and_no_rows(self):
        """Names the absent file will define pass every check; others are still errors."""
        controls = ('<include>skinshortcuts-mainmenu</include><include>skinshortcuts-lost</include>'
                    '<control type="button" id="5"><visible>$EXP[ShortcutView_50]</visible>'
                    '<label>$VAR[Fixed]$VAR[Lost]</label><onup>9000</onup></control>')
        provider = self._provider("script.skinshortcuts", controls=controls, includes=f'<include file="{SHORTCUTS}"/>',
                                  menus_xml=MENUS, templates_xml=TEMPLATES, views_xml=VIEWS)
        rows = [row for check in ("variable", "include", "id", "general") for row in provider.get_check_listitems(check)]
        self.assertEqual([(row["rule"], row["subject"]) for row in rows],
                         [("variables.undefined", "Lost"), ("includes.undefined", "skinshortcuts-lost")])
        self.assertIn("no menu or template in shortcuts/ gives an include of that name", rows[1]["message"])
        self.assertEqual([notice for notice in provider.addon.notices if SHORTCUTS in notice],
                         [f"{SHORTCUTS} is not in this copy of the skin; script.skinshortcuts writes it when Kodi runs, "
                          f"so its contents were not checked"])

    def test_name_built_from_a_value_the_script_passes(self):
        """An include called as $PARAM plus text is used when a shortcuts file holds the word."""
        includes = '<include name="Row"><include>$PARAM[look]Tags</include></include>' + "".join(
            f'<include name="{name}Tags"><width>1</width></include>' for name in ("Wide", "Tall", "5"))
        template = ('<templates><template include="row"><include content="Row"><param name="look">Wide</param>'
                    '<param name="id">5</param></include></template></templates>')
        provider = self._provider("script.skinshortcuts", includes=includes, menus_xml=MENUS, templates_xml=template)
        self.assertEqual([row["subject"] for row in provider.check_includes()], ["TallTags", "5Tags"])

    def test_built_definitions_are_never_unused(self):
        """An include or variable only the built file holds is defined, and never unused."""
        self._write(f"xml/{SHORTCUTS}", '<includes><include name="skinshortcuts-old"><control type="label"/></include>'
                                        '<variable name="Old"><value>x</value></variable></includes>')
        provider = self._provider("script.skinshortcuts", includes=f'<include file="{SHORTCUTS}"/>', menus_xml=MENUS,
                                  controls='<include>skinshortcuts-old</include><include>skinshortcuts-mainmenu</include>')
        self.assertEqual(provider.check_includes() + provider.check_variables(), [])

    def test_saving_a_shortcuts_file_updates_the_names(self):
        """A menu added in the editor is known once its file is saved."""
        provider = self._provider("script.skinshortcuts", menus_xml=MENUS)
        self.assertEqual(self._defined(provider, "include", ["skinshortcuts-new"]), [])
        self._write("shortcuts/menus.xml", MENUS.replace("mainmenu", "new"))
        provider.addon.reload(os.path.join(self.path, "shortcuts", "menus.xml"))
        self.assertEqual(self._defined(provider, "include", ["skinshortcuts-new"]), ["skinshortcuts-new"])


if __name__ == "__main__":
    unittest.main()
