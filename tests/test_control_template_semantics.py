"""Tests for the control tags and attributes Kodi reads."""

import os
import shutil
import sys
import tempfile
import unittest

package_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if package_dir not in sys.path:
    sys.path.insert(0, package_dir)

from libs.infoprovider.provider import InfoProvider
from libs.validation.include import ValidationInclude as IncludeCheck


ADDON_XML = """<?xml version="1.0" encoding="UTF-8"?>
<addon id="skin.test" version="1.0.0" name="Test Skin" provider-name="test">
    <requires>
        <import addon="xbmc.gui" version="5.16.0"/>
    </requires>
    <extension point="xbmc.gui.skin" defaultthemename="Textures.xbt" debugging="false">
        <res width="1920" height="1080" aspect="16x9" default="true" folder="16x9" />
    </extension>
</addon>"""


class TestControlTemplateSemantics(unittest.TestCase):
    """Tags a control really uses must pass; tags it ignores must still warn."""

    def setUp(self):
        """Create a temporary skin with an empty Includes.xml."""
        self.test_dir = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.test_dir, "16x9"))
        self._write("addon.xml", ADDON_XML)
        self._write("16x9/Includes.xml", '<?xml version="1.0" encoding="UTF-8"?>\n<includes>\n</includes>')

    def tearDown(self):
        """Remove the temporary skin."""
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def _write(self, rel, text):
        """Write a file under the temporary skin."""
        with open(os.path.join(self.test_dir, rel), "w", encoding="utf-8") as f:
            f.write(text)

    def _issues(self, controls, release):
        """Check a Home.xml holding the controls against one Kodi release's data."""
        self._write(
            "16x9/Home.xml",
            '<?xml version="1.0" encoding="UTF-8"?>\n<window>\n<controls>\n' + controls + "\n</controls>\n</window>",
        )
        provider = InfoProvider()
        provider.settings = {"kodi_release": release}
        provider.load_data(release)
        provider.init_addon(self.test_dir)
        return provider.check_values()

    def _assert_clean(self, controls):
        """No issue for the controls under either release."""
        for release in ("omega", "piers"):
            with self.subTest(release=release):
                self.assertEqual(self._issues(controls, release), [])

    def test_grouplist_auto_width_enable_and_bottom_align(self):
        """Grouplist uses min/max width, the enable condition and bottom alignment."""
        self._assert_clean("""
<control type="grouplist">
    <width min="20" max="100">auto</width>
    <orientation>vertical</orientation>
    <align>bottom</align>
    <enable>false</enable>
</control>""")

    def test_name_in_size_attribute_reported_once(self):
        """A name in max beside text gets one row; a layout size is still checked."""
        rows = self._issues("""
<control type="label"><width min="10" max="Nope">auto</width><label>x</label></control>
<control type="list"><itemlayout width="Bogus" height="40"/></control>""", "piers")
        self.assertEqual(sorted((r["rule"], r["subject"]) for r in rows), [
            ("xml.constant-not-substituted", "Nope"), ("xml.invalid-value", "width")])

    def test_content_sort_and_browse_values(self):
        """Sort names and order are exact; browse takes any case, from a $VAR too."""
        self._write("16x9/Includes.xml", '<includes><variable name="B"><value>Always</value></variable></includes>')
        rows = self._issues("""
<control type="list">
    <content sortby="Title" sortorder="Ascending" browse="ALWAYS">plugin://a</content>
</control>
<control type="list"><content sortby="titel" browse="sometimes">plugin://b</content></control>
<control type="list">
    <content sortby="title" sortorder="descending" browse="$VAR[B]">plugin://c</content>
</control>""", "piers")
        self.assertEqual(sorted(r["message"] for r in rows), [
            "invalid value for browse attribute: sometimes (allowed: always, auto, never)",
            "invalid value for sortby attribute: Title (must be lowercase)",
            "invalid value for sortby attribute: titel (not a sort method Kodi knows, so the items keep the "
            "order the source gives)",
            "invalid value for sortorder attribute: Ascending (must be lowercase)",
        ])

    def test_sort_none_works_but_warns(self):
        """A sortby of none, written or from a $VAR, is a warning that says why it works."""
        self._write("16x9/Includes.xml", '<includes><variable name="S"><value condition="Player.Playing">none</value>'
                                         '<value condition="Player.Paused">titel</value><value>title</value></variable></includes>')
        rows = self._issues("""
<control type="list"><content sortby="none">plugin://a</content></control>
<control type="list"><content sortby="$VAR[S]">plugin://b</content></control>""", "piers")
        why = "(it works, but is not a sort method Kodi knows; an unknown name falls back to no sorting, so leave it empty instead)"
        self.assertEqual(sorted((r["severity"], r["message"]) for r in rows), [
            ("warning", f"Variable $S used in <sortby> has invalid value: none {why}"),
            ("warning", "Variable $S used in <sortby> has invalid value: titel (not a sort method Kodi knows, so the "
                        "items keep the order the source gives)"),
            ("warning", f"invalid value for sortby attribute: none {why}")])

    def test_auto_max_on_any_control(self):
        """Every control takes an auto size from max, so max is valid everywhere."""
        self._assert_clean("""
<control type="image">
    <width max="300">auto</width>
</control>
<control type="list">
    <height max="570">auto</height>
</control>""")

    def test_min_only_where_kodi_uses_it(self):
        """Only grouplist, label, buttons and textbox use min; elsewhere it still warns."""
        issues = self._issues("""
<control type="list">
    <height min="100" max="570">auto</height>
</control>
<control type="image">
    <width min="10">auto</width>
</control>
<control type="colorbutton">
    <colorwidth min="10">40</colorwidth>
</control>""", "piers")
        found = sorted(i["message"] for i in issues if "invalid attribute" in i["message"])
        self.assertEqual(found, ["invalid attribute for <colorwidth>: min, which <control type=colorbutton> ignores",
                                 "invalid attribute for <height>: min, which <control type=list> ignores",
                                 "invalid attribute for <width>: min, which <control type=image> ignores"])

    def test_disabled_slider_textures(self):
        """Sliderex uses both disabled slider textures; a scrollbar uses neither."""
        self._assert_clean("""
<control type="sliderex">
    <texturesliderbardisabled>bar.png</texturesliderbardisabled>
    <textureslidernibdisabled>nib.png</textureslidernibdisabled>
</control>""")
        for release in ("omega", "piers"):
            with self.subTest(release=release):
                issues = self._issues("""
<control type="scrollbar">
    <texturesliderbardisabled>bar.png</texturesliderbardisabled>
    <textureslidernibdisabled>nib.png</textureslidernibdisabled>
</control>""", release)
                self.assertEqual([i["rule"] for i in issues], ["xml.invalid-tag", "xml.invalid-tag"])

    def test_focus_actions_only_where_kodi_runs_them(self):
        """Buttons and lists run focus actions; a group, an edit or a slider ignores them."""
        self._assert_clean("""
<control type="button"><onfocus>noop</onfocus><onunfocus>noop</onunfocus></control>
<control type="list"><onfocus>noop</onfocus><defaultcontrol>2</defaultcontrol></control>""")
        for release in ("omega", "piers"):
            with self.subTest(release=release):
                issues = self._issues("""
<control type="group"><onfocus>noop</onfocus></control>
<control type="edit"><onunfocus>noop</onunfocus></control>
<control type="slider"><onfocus>noop</onfocus></control>""", release)
                self.assertEqual(sorted(i["subject"] for i in issues), ["onfocus", "onfocus", "onunfocus"])

    def test_pulse_and_diffuse_where_the_control_draws_them(self):
        """Only buttons use pulseonselect; a slider takes colordiffuse, a textbox does not."""
        self._assert_clean("""
<control type="button"><pulseonselect>true</pulseonselect></control>
<control type="slider"><colordiffuse>FFFFFFFF</colordiffuse><info>Player.Volume</info></control>
<control type="scrollbar"><colordiffuse>FFFFFFFF</colordiffuse></control>
<control type="sliderex"><info>Player.Volume</info></control>
<control type="spincontrolex"><subtype>int</subtype></control>
<control type="textbox"><number>1</number></control>""")
        for release in ("omega", "piers"):
            with self.subTest(release=release):
                issues = self._issues("""
<control type="slider"><pulseonselect>true</pulseonselect></control>
<control type="textbox"><colordiffuse>FFFFFFFF</colordiffuse></control>""", release)
                self.assertEqual(sorted(i["subject"] for i in issues), ["colordiffuse", "pulseonselect"])

    def test_group_enable(self):
        """A disabled group cannot take focus, so enable is meaningful."""
        self._assert_clean("""
<control type="group">
    <enable>false</enable>
</control>""")

    def test_enable_on_controls_that_read_it(self):
        """Controls drawing or focusing by their enable state take it; mover and resize do not."""
        for release in ("omega", "piers"):
            with self.subTest(release=release):
                issues = self._issues("\n".join(
                    f'<control type="{t}"><enable>Player.Bogus</enable></control>'
                    for t in ("label", "progress", "ranges", "slider", "spincontrol", "scrollbar", "mover",
                              "resize")), release)
                self.assertEqual(sorted((i["rule"], i["message"].split(":")[0]) for i in issues),
                                 [("xml.invalid-tag", "invalid tag for <control type=mover>"),
                                  ("xml.invalid-tag", "invalid tag for <control type=resize>")]
                                 + [("xml.unknown-info", "Kodi has no info 'Player.Bogus', it always reads false")] * 6)

    def test_position_limits_and_imagepath_attributes(self):
        """Camera and size limits take % and r; a multiimage imagepath takes flips and infill."""
        self._assert_clean("""
<control type="group"><camera x="50%" y="100r" /></control>
<control type="label">
    <width min="10%" max="50%">auto</width>
    <height max="40r">auto</height>
</control>
<control type="multiimage">
    <imagepath flipx="true" flipy="true" border="5" infill="false">x/</imagepath>
</control>""")

    def test_gamewindow_pixels_on_omega_only(self):
        """An Omega gamewindow reads <pixels>; a Piers one ignores it."""
        controls = '<control type="gamewindow"><pixels>$INFO[Player.Art(thumb)]</pixels></control>'
        self.assertEqual(self._issues(controls, "omega"), [])
        self.assertEqual([i["rule"] for i in self._issues(controls, "piers")], ["xml.invalid-tag"])

    def test_groupmask_on_q_only(self):
        """Q loads a groupmask with its child controls; Piers knows no such type."""
        controls = ('<control type="groupmask"><defaultcontrol>2</defaultcontrol>'
                    '<control type="button" id="2"><label>x</label></control></control>')
        self.assertEqual(self._issues(controls, "q"), [])
        self.assertEqual([i["rule"] for i in self._issues(controls, "piers")], ["xml.invalid-control-type"])

    def test_texture_mipmap_and_subpixel_on_q_only(self):
        """Q reads texture mipmap and subpixel, on only for "true"; Piers ignores both."""
        controls = '<control type="image"><texture mipmap="true" subpixel="true">a.png</texture></control>'
        self.assertEqual(self._issues(controls, "q"), [])
        self.assertEqual([i["rule"] for i in self._issues(controls, "piers")], ["xml.invalid-attr"] * 2)
        controls = '<control type="image"><texture mipmap="yes">a.png</texture></control>'
        self.assertEqual([i["rule"] for i in self._issues(controls, "q")], ["xml.misread-bool"])

    def test_gamecontrollerlist_align(self):
        """Gamecontrollerlist takes the label alignment in its constructor."""
        self._assert_clean("""
<control type="gamecontrollerlist">
    <align>right</align>
</control>""")

    def test_allowhiddenfocus_condition(self):
        """allowhiddenfocus is parsed as an info bool, not a literal."""
        self._assert_clean("""
<control type="button">
    <visible allowhiddenfocus="!String.IsEmpty(VideoPlayer.DBID)">false</visible>
</control>""")

    def test_itemlayout_auto_width(self):
        """A non-numeric layout size falls back to the container size."""
        self._assert_clean("""
<control type="list">
    <itemlayout width="auto" height="64"></itemlayout>
    <focusedlayout width="auto" height="64"></focusedlayout>
</control>""")

    def test_texture_attributes_and_label_textwidth(self):
        """Every texture tag Kodi reads takes the texture attributes; a label reads textwidth."""
        self._assert_clean("""
<control type="button">
    <texturefocus background="true" infill="false">a.png</texturefocus>
</control>
<control type="togglebutton">
    <alttexturenofocus background="true">a.png</alttexturenofocus>
</control>
<control type="radiobutton">
    <textureradioonfocus flipy="true">a.png</textureradioonfocus>
</control>
<control type="label">
    <textwidth>300</textwidth>
</control>""")

    def test_spincontrol_focusedcolor(self):
        """A focused spincontrol draws its text in focusedcolor."""
        self._assert_clean("""
<control type="spincontrol">
    <focusedcolor>FFFFFFFF</focusedcolor>
</control>""")

    def test_values_kodi_compares_in_any_case(self):
        """Slider action, spin subtype and aspectratio alignment pass in any case."""
        self._assert_clean("""
<control type="slider">
    <action>Volume</action>
</control>
<control type="spincontrol">
    <subtype>Int</subtype>
</control>
<control type="image">
    <aspectratio align="Center" aligny="Top">keep</aspectratio>
</control>""")

    def test_toggle_condition_under_either_name(self):
        """Togglebuttons and radiobuttons take their toggle condition from either tag."""
        self._assert_clean("""
<control type="togglebutton">
    <selected>Player.Paused</selected>
</control>
<control type="radiobutton">
    <usealttexture>Player.Paused</usealttexture>
</control>""")

    def test_button_label_fallback_warns(self):
        """Buttons read their label as a plain string, which ignores fallback."""
        issues = self._issues("""
<control type="button">
    <label fallback="424">$INFO[ListItem.Label]</label>
</control>""", "piers")
        self.assertTrue(any("invalid attribute for <label>: fallback" in i["message"] for i in issues), issues)

    def test_unknown_viewtype_warns_with_the_effect(self):
        """An unknown viewtype is a warning that explains the effect and lists the types."""
        issues = self._issues("""
<control type="fixedlist">
    <viewtype label="Fanart">fanart</viewtype>
</control>
<control type="list">
    <viewtype>List</viewtype>
</control>""", "piers")
        viewtype = [(i["severity"], i["message"]) for i in issues if "<viewtype>" in i["message"]]
        self.assertEqual([sev for sev, _ in viewtype], ["warning", "warning"])
        self.assertIn("'fanart' is not a view type Kodi knows", viewtype[0][1])
        self.assertIn("must be one of: bigicon,", viewtype[0][1])
        self.assertIn("'List' only works in lowercase ('list')", viewtype[1][1])


class TestIncludeDefinitionText(unittest.TestCase):
    """Stray text inside an include definition is not an include call."""

    def setUp(self):
        """Create a temporary skin whose include definition holds stray text."""
        self.test_dir = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.test_dir, "16x9"))
        with open(os.path.join(self.test_dir, "addon.xml"), "w", encoding="utf-8") as f:
            f.write(ADDON_XML)
        with open(os.path.join(self.test_dir, "16x9", "Includes.xml"), "w", encoding="utf-8") as f:
            f.write("""<?xml version="1.0" encoding="UTF-8"?>
<includes>
    <include name="Stray">
s        <definition>
            <control type="label"><label>x</label></control>
        </definition>
    </include>
</includes>""")
        with open(os.path.join(self.test_dir, "16x9", "Home.xml"), "w", encoding="utf-8") as f:
            f.write("""<?xml version="1.0" encoding="UTF-8"?>
<window><controls><include>Stray</include></controls></window>""")

    def tearDown(self):
        """Remove the temporary skin."""
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_stray_text_reported_where_it_sits(self):
        """Text beside the definition is reported once, on the line it sits on."""
        provider = InfoProvider()
        provider.settings = {}
        provider.load_data("piers")
        provider.init_addon(self.test_dir)
        issues = [i for i in provider.check_values() if "outside <definition>" in i["message"]]
        self.assertEqual(len(issues), 1, issues)
        self.assertEqual(issues[0]["line"], 4)
        self.assertIn("ignored: s", issues[0]["message"])

    def test_text_only_include_not_reported(self):
        """Without a definition the text is the include's body, spliced in as a value."""
        with open(os.path.join(self.test_dir, "16x9", "Includes.xml"), "w", encoding="utf-8") as f:
            f.write('<?xml version="1.0" encoding="UTF-8"?>\n<includes>\n'
                    '    <include name="Pad">20</include>\n</includes>')
        provider = InfoProvider()
        provider.settings = {}
        provider.load_data("piers")
        provider.init_addon(self.test_dir)
        self.assertEqual([i for i in provider.check_values() if "outside <definition>" in i["message"]], [])

    def test_stray_text_not_reported_as_undefined(self):
        """The definition's text must not show up as an undefined include."""
        provider = InfoProvider()
        provider.settings = {}
        provider.init_addon(self.test_dir)
        issues = IncludeCheck(provider.addon).check()
        self.assertEqual([i for i in issues if "not defined" in i.get("message", "")], [])


if __name__ == "__main__":
    unittest.main()
