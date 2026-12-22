"""Tests for IncludeCheck class (include definition and usage validation)."""

import os
import sys
import tempfile
import shutil
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.base import ValidationTestCase, IncludeCheck, VariableCheck
from libs.infoprovider.provider import InfoProvider


class TestIncludeValidation(ValidationTestCase):
    """Test include definition and usage validation."""

    def setUp(self):
        """Create temporary skin directory for each test."""
        self.test_dir = tempfile.mkdtemp()
        self.provider = InfoProvider()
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

    def tearDown(self):
        """Clean up temporary directory."""
        if os.path.exists(self.test_dir):
            shutil.rmtree(self.test_dir)

    def test_undefined_include_detected(self):
        """Test detection of undefined include reference."""
        includes_xml = """<?xml version="1.0" encoding="UTF-8"?>
<includes>
    <include name="DefinedInclude">
        <control type="label">
            <label>Test</label>
        </control>
    </include>
</includes>"""
        includes_path = os.path.join(self.test_dir, "16x9", "Includes.xml")
        with open(includes_path, "w", encoding="utf-8") as f:
            f.write(includes_xml)

        home_xml = """<?xml version="1.0" encoding="UTF-8"?>
<window>
    <controls>
        <include>UndefinedInclude</include>
    </controls>
</window>"""
        xml_path = os.path.join(self.test_dir, "16x9", "Home.xml")
        with open(xml_path, "w", encoding="utf-8") as f:
            f.write(home_xml)

        self.provider.init_addon(self.test_dir)
        checker = IncludeCheck(self.provider.addon)
        issues = checker.check()

        undefined_issues = [i for i in issues if "UndefinedInclude" in i.get("message", "") and "not defined" in i.get("message", "").lower()]
        self.assertTrue(len(undefined_issues) > 0, "Should detect undefined include")

    def test_nested_undefined_include_reported_where_written(self):
        """An undefined include inside an include body is reported once, in the include file."""
        files = {
            "Includes.xml": '<includes>\n<include name="Outer">\n<include>Missing</include>\n'
                            '</include>\n</includes>',
            "Home.xml": "<window>\n<controls>\n<include>Outer</include>\n</controls>\n</window>",
            "MyVideoNav.xml": "<window>\n<controls>\n<include>Outer</include>\n</controls>\n</window>",
        }
        for name, text in files.items():
            with open(os.path.join(self.test_dir, "16x9", name), "w", encoding="utf-8") as f:
                f.write(text)

        self.provider.init_addon(self.test_dir)
        issues = IncludeCheck(self.provider.addon).check()

        found = [(os.path.basename(i["file"]), i["line"]) for i in issues
                 if i["message"] == "Include not defined: Missing"]
        self.assertEqual(found, [("Includes.xml", 3)])

    def test_unused_include_reported_at_its_name(self):
        """An unused include is reported on the line naming it."""
        for name, text in (("Includes.xml", '<includes>\n<include name="Spare">\n<definition>\n'
                                            '<control type="label"/>\n</definition>\n</include>\n</includes>'),
                           ("Home.xml", "<window><controls/></window>")):
            with open(os.path.join(self.test_dir, "16x9", name), "w", encoding="utf-8") as f:
                f.write(text)

        self.provider.init_addon(self.test_dir)
        lines = [i["line"] for i in IncludeCheck(self.provider.addon).check()
                 if i["message"] == "Unused include: Spare"]
        self.assertEqual(lines, [2])

    def test_content_call_with_blank_text_counts_as_usage(self):
        """A content call written across lines is a usage, its whitespace text is not a name."""
        for name, text in (("Includes.xml", '<includes>\n<include name="Weather.Item">\n<label>a</label>\n'
                                            '</include>\n</includes>'),
                           ("Home.xml", '<window><controls>\n<include content="Weather.Item">\n'
                                        '</include>\n</controls></window>')):
            with open(os.path.join(self.test_dir, "16x9", name), "w", encoding="utf-8") as f:
                f.write(text)

        self.provider.init_addon(self.test_dir)
        messages = [i["message"] for i in IncludeCheck(self.provider.addon).check()]
        self.assertNotIn("Unused include: Weather.Item", messages)

    def test_include_named_only_by_a_forwarded_param_is_used(self):
        """An include reached through a forwarded $PARAM in a content call counts as used."""
        for name, text in (("Includes.xml", '<includes>'
                                            '<include name="Face"><label>a</label></include>'
                                            '<include name="Row"><param name="overlay">None</param><definition>'
                                            '<include content="Tile"><param name="overlay">$PARAM[overlay]</param>'
                                            '</include></definition></include>'
                                            '<include name="Tile"><definition><include content="$PARAM[overlay]"/>'
                                            '</definition></include></includes>'),
                           ("Home.xml", '<window><controls><include content="Row">'
                                        '<param name="overlay">Face</param></include></controls></window>')):
            with open(os.path.join(self.test_dir, "16x9", name), "w", encoding="utf-8") as f:
                f.write(text)

        self.provider.init_addon(self.test_dir)
        messages = [i["message"] for i in IncludeCheck(self.provider.addon).check()]
        self.assertNotIn("Unused include: Face", messages)

    def test_unused_include_names_the_unread_param_it_is_passed_in(self):
        """The message names the include that drops the param; a param that is read adds nothing."""
        files = {
            "Includes.xml": '<includes>'
                            + "".join(f'<include name="{name}"><label>a</label></include>'
                                      for name in ("Direct", "Forwarded", "Shown", "OwnDefault"))
                            + '<include name="Panel"><param name="spare">OwnDefault</param><definition>'
                              '<include content="Inner"><param name="body">$PARAM[inner]</param></include>'
                              '<label>$PARAM[title]</label></definition></include>'
                              '<include name="Inner"><definition><width>1</width></definition></include></includes>',
            "Home.xml": '<window><controls><include content="Panel"><param name="content">Direct</param>'
                        '<param name="inner">Forwarded</param><param name="title">Shown</param>'
                        '</include></controls></window>',
        }
        for name, text in files.items():
            with open(os.path.join(self.test_dir, "16x9", name), "w", encoding="utf-8") as f:
                f.write(text)

        self.provider.init_addon(self.test_dir)
        messages = [i["message"] for i in IncludeCheck(self.provider.addon).check() if i["rule"] == "includes.unused"]
        self.assertEqual(messages, [
            "Unused include: Direct; it is passed as content to Panel, which never reads that param",
            "Unused include: Forwarded; it is passed as body to Inner, which never reads that param",
            "Unused include: Shown",
            "Unused include: OwnDefault",
        ])

    def test_defined_include_no_issue(self):
        """Test that defined includes don't trigger issues when used."""
        includes_xml = """<?xml version="1.0" encoding="UTF-8"?>
<includes>
    <include name="MyInclude">
        <control type="label">
            <label>Test</label>
        </control>
    </include>
</includes>"""
        includes_path = os.path.join(self.test_dir, "16x9", "Includes.xml")
        with open(includes_path, "w", encoding="utf-8") as f:
            f.write(includes_xml)

        home_xml = """<?xml version="1.0" encoding="UTF-8"?>
<window>
    <controls>
        <include>MyInclude</include>
    </controls>
</window>"""
        xml_path = os.path.join(self.test_dir, "16x9", "Home.xml")
        with open(xml_path, "w", encoding="utf-8") as f:
            f.write(home_xml)

        self.provider.init_addon(self.test_dir)
        checker = IncludeCheck(self.provider.addon)
        issues = checker.check()

        myinclude_issues = [i for i in issues if "MyInclude" in i.get("message", "") and "not defined" in i.get("message", "").lower()]
        self.assertEqual(len(myinclude_issues), 0, "Should not report defined include as undefined")

    def test_unused_include_detected(self):
        """Test detection of defined but unused includes."""
        includes_xml = """<?xml version="1.0" encoding="UTF-8"?>
<includes>
    <include name="UnusedInclude">
        <control type="label">
            <label>Test</label>
        </control>
    </include>
</includes>"""
        includes_path = os.path.join(self.test_dir, "16x9", "Includes.xml")
        with open(includes_path, "w", encoding="utf-8") as f:
            f.write(includes_xml)

        home_xml = """<?xml version="1.0" encoding="UTF-8"?>
<window>
    <controls>
        <control type="label">
            <label>Direct control</label>
        </control>
    </controls>
</window>"""
        xml_path = os.path.join(self.test_dir, "16x9", "Home.xml")
        with open(xml_path, "w", encoding="utf-8") as f:
            f.write(home_xml)

        self.provider.init_addon(self.test_dir)
        checker = IncludeCheck(self.provider.addon)
        issues = checker.check()

        unused_issues = [i for i in issues if "UnusedInclude" in i.get("message", "") and "unused" in i.get("message", "").lower()]
        self.assertTrue(len(unused_issues) > 0, "Should detect unused include")

    def test_include_with_content_attribute(self):
        """Test include references using content attribute instead of text."""
        includes_xml = """<?xml version="1.0" encoding="UTF-8"?>
<includes>
    <include name="ContentInclude">
        <control type="label">
            <label>Test</label>
        </control>
    </include>
</includes>"""
        includes_path = os.path.join(self.test_dir, "16x9", "Includes.xml")
        with open(includes_path, "w", encoding="utf-8") as f:
            f.write(includes_xml)

        home_xml = """<?xml version="1.0" encoding="UTF-8"?>
<window>
    <controls>
        <include content="ContentInclude"/>
    </controls>
</window>"""
        xml_path = os.path.join(self.test_dir, "16x9", "Home.xml")
        with open(xml_path, "w", encoding="utf-8") as f:
            f.write(home_xml)

        self.provider.init_addon(self.test_dir)
        checker = IncludeCheck(self.provider.addon)
        issues = checker.check()

        content_issues = [i for i in issues if "ContentInclude" in i.get("message", "")]
        self.assertEqual(len(content_issues), 0, "Should handle include with content attribute")

    def test_skinshortcuts_includes_need_the_import(self):
        """An include Skin Shortcuts names is undefined until addon.xml imports it."""
        with open(os.path.join(self.test_dir, "16x9", "Home.xml"), "w", encoding="utf-8") as f:
            f.write("<window><controls><include>skinshortcuts-mainmenu</include></controls></window>")
        self.provider.init_addon(self.test_dir)
        self.assertEqual([i["message"] for i in IncludeCheck(self.provider.addon).check()], [
            "Include not defined: skinshortcuts-mainmenu; script.skinshortcuts writes it, but addon.xml does not "
            "import that add-on"])
        self.add_import(self.test_dir, "script.skinshortcuts")
        self.provider.init_addon(self.test_dir)
        self.assertEqual(IncludeCheck(self.provider.addon).check(), [])

    def test_include_in_fontset(self):
        """Test that includes used in Font.xml fontsets are counted as used."""
        includes_xml = """<?xml version="1.0" encoding="UTF-8"?>
<includes>
    <include name="FontInclude">
        <font>
            <name>font14</name>
            <filename>font.ttf</filename>
            <size>14</size>
        </font>
    </include>
</includes>"""
        includes_path = os.path.join(self.test_dir, "16x9", "Includes.xml")
        with open(includes_path, "w", encoding="utf-8") as f:
            f.write(includes_xml)

        font_xml = """<?xml version="1.0" encoding="UTF-8"?>
<fonts>
    <fontset id="Default" unicode="true">
        <font>
            <name>font13</name>
            <filename>font.ttf</filename>
            <size>13</size>
        </font>
        <include>FontInclude</include>
    </fontset>
</fonts>"""
        font_path = os.path.join(self.test_dir, "16x9", "Font.xml")
        with open(font_path, "w", encoding="utf-8") as f:
            f.write(font_xml)

        home_xml = """<?xml version="1.0" encoding="UTF-8"?>
<window>
    <controls>
    </controls>
</window>"""
        xml_path = os.path.join(self.test_dir, "16x9", "Home.xml")
        with open(xml_path, "w", encoding="utf-8") as f:
            f.write(home_xml)

        self.provider.init_addon(self.test_dir)
        checker = IncludeCheck(self.provider.addon)
        issues = checker.check()

        fontinclude_issues = [i for i in issues if "FontInclude" in i.get("message", "") and "unused" in i.get("message", "").lower()]
        self.assertEqual(len(fontinclude_issues), 0, "Should count fontset includes as used")

    def test_dynamic_include_ignored(self):
        """Test that dynamic includes (starting with $) are ignored."""
        home_xml = """<?xml version="1.0" encoding="UTF-8"?>
<window>
    <controls>
        <include>$VAR[DynamicInclude]</include>
    </controls>
</window>"""
        xml_path = os.path.join(self.test_dir, "16x9", "Home.xml")
        with open(xml_path, "w", encoding="utf-8") as f:
            f.write(home_xml)

        self.provider.init_addon(self.test_dir)
        checker = IncludeCheck(self.provider.addon)
        issues = checker.check()

        self.assertIsInstance(issues, list)

    def test_include_referenced_via_param(self):
        """Test that includes referenced via <param> tags are counted as used."""
        includes_xml = """<?xml version="1.0" encoding="UTF-8"?>
<includes>
    <include name="InfoDetailsPanel">
        <control type="group">
            <control type="panel" id="$PARAM[panel_id]">
                <content>
                    <include>$PARAM[include]</include>
                </content>
            </control>
        </control>
    </include>
    <include name="CustomInfoContentDetails">
        <include condition="true">CustomInfoContentMovies</include>
    </include>
    <include name="CustomInfoContentMovies">
        <control type="label">
            <label>Movies</label>
        </control>
    </include>
</includes>"""
        includes_path = os.path.join(self.test_dir, "16x9", "Includes.xml")
        with open(includes_path, "w", encoding="utf-8") as f:
            f.write(includes_xml)

        home_xml = """<?xml version="1.0" encoding="UTF-8"?>
<window>
    <controls>
        <include content="InfoDetailsPanel">
            <param name="window_id">1102</param>
            <param name="panel_id">3000</param>
            <param name="include">CustomInfoContentDetails</param>
        </include>
    </controls>
</window>"""
        xml_path = os.path.join(self.test_dir, "16x9", "Home.xml")
        with open(xml_path, "w", encoding="utf-8") as f:
            f.write(home_xml)

        self.provider.init_addon(self.test_dir)
        checker = IncludeCheck(self.provider.addon)
        issues = checker.check()

        unused_issues = [i for i in issues if "CustomInfoContentDetails" in i.get("message", "") and "unused" in i.get("message", "").lower()]
        self.assertEqual(len(unused_issues), 0, "Should count param-referenced includes as used")

    def test_param_with_id_not_treated_as_include(self):
        """Test that param values used for IDs are not treated as include references."""
        includes_xml = """<?xml version="1.0" encoding="UTF-8"?>
<includes>
    <include name="SkinVariablesContentList">
        <definition>
            <control type="list" id="$PARAM[id]">
                <content>$PARAM[content]</content>
            </control>
        </definition>
    </include>
</includes>"""
        includes_path = os.path.join(self.test_dir, "16x9", "Includes.xml")
        with open(includes_path, "w", encoding="utf-8") as f:
            f.write(includes_xml)

        home_xml = """<?xml version="1.0" encoding="UTF-8"?>
<window>
    <controls>
        <include content="SkinVariablesContentList">
            <param name="id">4800</param>
            <param name="content">$VAR[SomeVar]</param>
        </include>
    </controls>
</window>"""
        xml_path = os.path.join(self.test_dir, "16x9", "Home.xml")
        with open(xml_path, "w", encoding="utf-8") as f:
            f.write(home_xml)

        self.provider.init_addon(self.test_dir)
        checker = IncludeCheck(self.provider.addon)
        issues = checker.check()

        undefined_4800 = [i for i in issues if "4800" in i.get("message", "") and "not defined" in i.get("message", "").lower()]
        self.assertEqual(len(undefined_4800), 0, "Should not treat ID params as include references")

    def test_includes_used_in_skinshortcuts_template(self):
        """Test that includes referenced in shortcuts/template.xml are not flagged as unused."""
        includes_xml = """<?xml version="1.0" encoding="UTF-8"?>
<includes>
    <include name="ListPortraitArt">
        <control type="image">
            <texture>$INFO[ListItem.Art(poster)]</texture>
        </control>
    </include>
    <include name="ListLandscapeArt">
        <control type="image">
            <texture>$INFO[ListItem.Art(landscape)]</texture>
        </control>
    </include>
    <include name="UnusedInclude">
        <control type="label">
            <label>Not used anywhere</label>
        </control>
    </include>
</includes>"""
        includes_path = os.path.join(self.test_dir, "16x9", "Includes.xml")
        with open(includes_path, "w", encoding="utf-8") as f:
            f.write(includes_xml)

        home_xml = """<?xml version="1.0" encoding="UTF-8"?>
<window>
    <controls>
    </controls>
</window>"""
        xml_path = os.path.join(self.test_dir, "16x9", "Home.xml")
        with open(xml_path, "w", encoding="utf-8") as f:
            f.write(home_xml)

        shortcuts_dir = os.path.join(self.test_dir, "shortcuts")
        os.makedirs(shortcuts_dir, exist_ok=True)
        template_xml = """<?xml version="1.0" encoding="UTF-8"?>
<template>
    <other include="widget1">
        <property name="artcontent" tag="property" attribute="name|widgetArt" value="Poster">ListPortraitArt</property>
        <property name="artcontent" tag="property" attribute="name|widgetArt" value="Landscape">ListLandscapeArt</property>
    </other>
</template>"""
        template_path = os.path.join(shortcuts_dir, "template.xml")
        with open(template_path, "w", encoding="utf-8") as f:
            f.write(template_xml)

        self.provider.init_addon(self.test_dir)
        checker = IncludeCheck(self.provider.addon)
        issues = checker.check()

        portrait_unused = [i for i in issues if "ListPortraitArt" in i.get("message", "") and "unused" in i.get("message", "").lower()]
        self.assertEqual(len(portrait_unused), 0, "Should not flag includes used in template.xml as unused")

        landscape_unused = [i for i in issues if "ListLandscapeArt" in i.get("message", "") and "unused" in i.get("message", "").lower()]
        self.assertEqual(len(landscape_unused), 0, "Should not flag includes used in template.xml as unused")

        truly_unused = [i for i in issues if "UnusedInclude" in i.get("message", "") and "unused" in i.get("message", "").lower()]
        self.assertEqual(len(truly_unused), 1, "Should still flag actually unused includes")


    def test_includes_used_in_skinshortcuts_v3_template(self):
        """Test that includes referenced in v3 shortcuts/templates.xml are not flagged as unused."""
        includes_xml = """<?xml version="1.0" encoding="UTF-8"?>
<includes>
    <include name="HomeWidgetFade">
        <animation effect="fade" start="100" end="0" time="300">Visible</animation>
    </include>
    <include name="PanelLabel">
        <control type="label"><label>$PARAM[Label]</label></control>
    </include>
    <include name="InfoPosterContent">
        <control type="image"><texture>$INFO[ListItem.Art(poster)]</texture></control>
    </include>
    <include name="UnusedV3Include">
        <control type="label"><label>Not used</label></control>
    </include>
    <include name="PresetInclude">
        <control type="label"><label>Preset</label></control>
    </include>
    <include name="PropertyInclude">
        <control type="label"><label>Property</label></control>
    </include>
    <include name="BranchInclude">
        <control type="label"><label>Branch</label></control>
    </include>
    <include name="MarkerInclude">
        <control type="label"><label>Marker</label></control>
    </include>
</includes>"""
        includes_path = os.path.join(self.test_dir, "16x9", "Includes.xml")
        with open(includes_path, "w", encoding="utf-8") as f:
            f.write(includes_xml)

        home_xml = """<?xml version="1.0" encoding="UTF-8"?>
<window>
    <controls/>
</window>"""
        xml_path = os.path.join(self.test_dir, "16x9", "Home.xml")
        with open(xml_path, "w", encoding="utf-8") as f:
            f.write(home_xml)

        shortcuts_dir = os.path.join(self.test_dir, "shortcuts")
        os.makedirs(shortcuts_dir, exist_ok=True)
        templates_xml = """<?xml version="1.0" encoding="UTF-8"?>
<templates>
    <template include="widget1" idprefix="8011" build="menu" menu="mainmenu">
        <controls>
            <include condition="!String.IsEmpty(Skin.String(Widget.Trans))">HomeWidgetFade</include>
            <include content="PanelLabel">
                <param name="Label">Test</param>
            </include>
            <skinshortcuts include="InfoPosterContent" condition="widgetArt=Poster" />
            <include content="$PROPERTY[artcontent]"/>
            <include content="$PROPERTY[infocontent]"/>
            <control type="group">$INCLUDE[MarkerInclude]</control>
            <control type="label"><label>$PROPERTY[UnusedV3Include]</label></control>
        </controls>
    </template>
    <presets>
        <preset name="UnusedV3Include">
            <values condition="UnusedV3Include" infocontent="PresetInclude" />
            <values infocontent="$IF[$PROPERTY[wide] THEN BranchInclude ELSE PresetInclude]" />
        </preset>
    </presets>
    <propertyGroups>
        <propertyGroup name="art">
            <property name="artcontent" value="PropertyInclude" />
        </propertyGroup>
    </propertyGroups>
</templates>"""
        template_path = os.path.join(shortcuts_dir, "templates.xml")
        with open(template_path, "w", encoding="utf-8") as f:
            f.write(templates_xml)

        self.provider.settings = {"kodi_release": "piers"}
        self.provider.init_addon(self.test_dir)
        checker = IncludeCheck(self.provider.addon)
        issues = checker.check()

        fade_unused = [i for i in issues if "HomeWidgetFade" in i.get("message", "") and "unused" in i.get("message", "").lower()]
        self.assertEqual(len(fade_unused), 0, "Should find includes in <include> text content")

        panel_unused = [i for i in issues if "PanelLabel" in i.get("message", "") and "unused" in i.get("message", "").lower()]
        self.assertEqual(len(panel_unused), 0, "Should find includes in content attribute")

        poster_unused = [i for i in issues if "InfoPosterContent" in i.get("message", "") and "unused" in i.get("message", "").lower()]
        self.assertEqual(len(poster_unused), 0, "Should find includes in skinshortcuts include attribute")

        unused = {i["subject"] for i in issues if i["rule"] == "includes.unused"}
        self.assertFalse(unused & {"PresetInclude", "PropertyInclude", "BranchInclude", "MarkerInclude"},
                         "Should find includes in property values and placeholders")

        truly_unused = [i for i in issues if "UnusedV3Include" in i.get("message", "") and "unused" in i.get("message", "").lower()]
        self.assertEqual(len(truly_unused), 1, "Should still flag actually unused includes")


class TestSkinShortcutsVersion(ValidationTestCase):
    """Templates that count, and the version error, by Kodi release, import and files."""

    V2 = '<import addon="script.skinshortcuts" version="1.0.17"/>'
    V3 = '<import addon="script.skinshortcuts" version="3.0.0~beta9"/>'
    FILES = {
        "menus.xml": "<menus/>",
        "overrides.xml": "<overrides/>",
        "mainmenu.DATA.xml": "<shortcuts/>",
        "template.xml": '<template><other include="w"><controls><include>OldInclude</include></controls></other>'
                        '<variables><variable name="OldVar"><value>a</value></variable></variables></template>',
        "templates.xml": '<templates><template include="w"><controls><include>NewInclude</include></controls>'
                         '<variables><variable name="NewVar"><value>a</value></variable></variables>'
                         '</template></templates>',
    }

    def _result(self, release, imported, files):
        """Templates that count and the version error messages, the unused reasons checked first."""
        with tempfile.TemporaryDirectory() as root:
            for folder in ("16x9", "shortcuts"):
                os.makedirs(os.path.join(root, folder))
            texts = {
                "addon.xml": '<addon id="skin.test" version="1.0.0" name="Test" provider-name="test"><requires>'
                             f'<import addon="xbmc.gui" version="5.17.0"/>{imported}</requires>'
                             '<extension point="xbmc.gui.skin"><res width="1920" height="1080" aspect="16:9" '
                             'default="true" folder="16x9"/></extension></addon>',
                "16x9/Includes.xml": '<includes><include name="OldInclude"><width>1</width></include>'
                                     '<include name="NewInclude"><width>1</width></include></includes>',
                "16x9/Home.xml": '<window><controls><control type="label"><label>$VAR[OldVar]$VAR[NewVar]</label>'
                                 '</control></controls></window>',
                **{f"shortcuts/{name}": self.FILES[name] for name in files},
            }
            for rel, text in texts.items():
                with open(os.path.join(root, rel), "w", encoding="utf-8") as f:
                    f.write(text)
            provider = InfoProvider()
            provider.settings = {"kodi_release": release}
            provider.init_addon(root)
            issues = IncludeCheck(provider.addon).check()
            unused = {i["subject"] for i in issues if i["rule"] == "includes.unused"}
            undefined = {i["subject"] for i in VariableCheck(provider.addon).check()
                         if i["rule"] == "variables.undefined"}
        prefixes = {"template.xml": "Old", "templates.xml": "New"}
        reads = "2, which reads template.xml" if release == "omega" else "3, which reads templates.xml"
        reasons = {i["message"] for i in issues if i["rule"] == "includes.unused" and ";" in i["message"]}
        self.assertEqual(reasons, {f"Unused include: {prefixes[name]}Include; shortcuts/{name} names it, but "
                                   f"{provider.addon.release_label(release)} gets Skin Shortcuts {reads} instead"
                                   for name in files if name in prefixes and f"{prefixes[name]}Include" in unused})
        includes = {name for name, prefix in prefixes.items() if f"{prefix}Include" not in unused}
        variables = {name for name, prefix in prefixes.items() if f"{prefix}Var" not in undefined}
        self.assertEqual(variables, includes if imported else set())
        return includes, [i["message"] for i in issues if i["rule"] == "includes.skinshortcuts-version"]

    def test_only_the_template_the_release_reads_counts(self):
        """A skin its release can serve gets no error; the other version's template is left out."""
        both = ("menus.xml", "template.xml", "templates.xml")
        cases = [
            ("omega", self.V2, both, {"template.xml"}),
            ("omega", "", both, {"template.xml"}),
            ("omega", self.V2, ("menus.xml", "templates.xml", "overrides.xml"), set()),
            ("omega", self.V2, ("menus.xml", "templates.xml", "mainmenu.DATA.xml"), set()),
            ("omega", self.V2, (), set()),
            ("piers", self.V2, both, {"templates.xml"}),
            ("piers", self.V3, both, {"templates.xml"}),
            ("piers", self.V2, ("menus.xml", "template.xml"), set()),
            ("piers", "", ("template.xml",), set()),
            ("q", self.V2, both, {"templates.xml"}),
        ]
        for release, imported, files, expected in cases:
            with self.subTest(release=release, imported=imported, files=files):
                self.assertEqual(self._result(release, imported, files), (expected, []))

    def test_a_skin_its_release_cannot_serve_gets_one_error(self):
        """The version error stands alone: every template the skin ships still counts."""
        advice = ". A skin only for Kodi 22 (Piers) or newer should import xbmc.gui 5.18.0"
        no_install = ("Kodi 21 (Omega) gets Skin Shortcuts 2, so the import of version 3.0.0~beta9 cannot be met and "
                      f"the skin does not install{advice}")
        unread = ("Kodi 21 (Omega) gets Skin Shortcuts 2, which reads none of the skin's shortcuts files; "
                  f"they are all for version 3{advice}")
        unbuilt = ("Kodi 22 (Piers) gets Skin Shortcuts 3, which builds no menus or widgets for this skin: "
                   "shortcuts/ has neither menus.xml nor views.xml")
        cases = [
            ("omega", self.V3, ("template.xml", "templates.xml"), no_install),
            ("omega", self.V3, ("template.xml",), no_install),
            ("omega", self.V2, ("menus.xml", "templates.xml"), unread),
            ("piers", self.V2, ("template.xml", "overrides.xml"), unbuilt),
            ("piers", self.V2, (), unbuilt),
        ]
        for release, imported, files, message in cases:
            with self.subTest(release=release, imported=imported, files=files):
                counted = set(files) & {"template.xml", "templates.xml"}
                self.assertEqual(self._result(release, imported, files), (counted, [message]))


if __name__ == "__main__":
    unittest.main()
