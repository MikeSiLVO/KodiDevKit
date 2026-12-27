"""Files, calls and include bodies the targeted release never reads, by a test of Kodi's version."""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from libs.infoprovider.provider import InfoProvider

ADDON_XML = ('<addon id="skin.test" version="1.0.0" name="Test" provider-name="test"><requires>'
             '<import addon="xbmc.gui" version="5.17.0"/></requires>'
             '<extension point="xbmc.gui.skin"><res width="1920" height="1080" aspect="16x9" folder="16x9" '
             'default="true"/></extension></addon>')

SINCE_22 = "String.StartsWith(System.BuildVersion,22) | String.StartsWith(System.BuildVersion,23)"
ONLY_21 = "String.StartsWith(System.BuildVersion,21)"

GATED = """<includes>
<variable name="GatedVar"><value>$MAP[GatedMap,ListItem.Label]</value></variable>
<map name="GatedMap"><entry key="a">b</entry></map>
<include name="GatedInclude">
<control type="label"><label>$INFO[ListItem.NoSuchInfo]$VAR[GatedVar]</label></control>
</include>
</includes>"""


class _UnreadCase(unittest.TestCase):
    """A throwaway skin checked against a chosen release."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = folder.name
        os.makedirs(os.path.join(self.path, "16x9"))
        self._write("../addon.xml", ADDON_XML)

    def _write(self, name, text):
        """Write a file into the skin's 16x9 folder."""
        with open(os.path.join(self.path, "16x9", name), "w", encoding="utf-8") as f:
            f.write(text)

    def _skin(self, release, includes, home, gated=GATED):
        """Provider for a skin of an Includes.xml, a Home.xml and, unless empty, a Gated.xml."""
        self._write("Includes.xml", f"<includes>\n{includes}\n</includes>")
        self._write("Home.xml", f"<window>\n<controls>\n{home}\n</controls>\n</window>")
        if gated:
            self._write("Gated.xml", gated)
        provider = InfoProvider()
        provider.settings = {"kodi_release": release}
        provider.init_addon(self.path)
        return provider

    def _rows(self, provider):
        """Sorted "rule file:line" of the xml checks' errors, missing-font ones left out."""
        checks = (provider.check_values, provider.check_variables, provider.check_maps, provider.check_includes,
                  provider.check_labels, provider.check_ids, provider.check_fonts, provider.check_file_integrity)
        return sorted(f"{row['rule']} {os.path.basename(row['file'])}:{row['line']}"
                      for check in checks for row in check() if row.get("severity") == "error"
                      and not row["rule"].startswith("fonts.missing"))


class TestUnloadedFile(_UnreadCase):
    """An include file whose condition is false on every build of the targeted release."""

    def _gated(self, release, condition, call=None):
        """Provider for a skin loading Gated.xml and calling its include, both under conditions."""
        return self._skin(release, f'<include file="Gated.xml" condition="{condition}"/>',
                          f'<include content="GatedInclude" condition="{call or condition}"/>')

    def test_file_for_a_newer_release_gives_no_rows(self):
        """Kodi 21 loads nothing of the file, and Kodi 22 all of it with its own fault."""
        self.assertEqual(self._rows(self._gated("omega", SINCE_22)), [])
        self.assertEqual(self._rows(self._gated("piers", SINCE_22)), ["xml.unknown-infolabel Gated.xml:5"])

    def test_file_for_an_older_release_gives_no_rows(self):
        """Kodi 22 loads nothing of a file kept to Kodi 21."""
        self.assertEqual(self._rows(self._gated("piers", ONLY_21)), [])
        self.assertIn("xml.unknown-infolabel Gated.xml:5", self._rows(self._gated("omega", ONLY_21)))

    def test_file_that_may_load_keeps_its_rows(self):
        """A condition some setting can meet leaves the file checked."""
        fault = "xml.unknown-infolabel Gated.xml:5"
        self.assertIn(fault, self._rows(self._gated("omega", f"{SINCE_22} | Skin.HasSetting(new)")))
        self.assertIn(fault, self._rows(self._gated("omega", "Skin.HasSetting(new)")))
        self.assertEqual(self._rows(self._gated("omega", f"[{SINCE_22}] + Skin.HasSetting(new)")), [])

    def test_names_used_without_the_condition_are_undefined(self):
        """A use outside the condition still names what Kodi 21 never loaded."""
        includes = f'<include file="Gated.xml" condition="{SINCE_22}"/>'
        home = ('<include content="GatedInclude"/>\n<control type="label"><label>$VAR[GatedVar]</label></control>\n'
                '<control type="label"><label>$MAP[GatedMap,ListItem.Label]</label></control>')
        self.assertEqual(self._rows(self._skin("omega", includes, home)), [
            "includes.undefined Home.xml:3", "maps.undefined Home.xml:5", "maps.unsupported Home.xml:5",
            "variables.undefined Home.xml:4"])
        self.assertEqual(self._rows(self._skin("piers", includes, home)), ["xml.unknown-infolabel Gated.xml:5"])

    def test_uses_in_the_file_still_count(self):
        """A variable only the unloaded file uses is not unused."""
        includes = (f'<include file="Gated.xml" condition="{SINCE_22}"/>\n'
                    '<variable name="Shared"><value>x</value></variable>')
        gated = GATED.replace("$INFO[ListItem.NoSuchInfo]", "$VAR[Shared]")
        home = f'<include content="GatedInclude" condition="{SINCE_22}"/>'
        self.assertEqual(self._rows(self._skin("omega", includes, home, gated)), [])

    def test_file_only_the_unloaded_one_names_is_unloaded(self):
        """The files it names go unread too, unless something else loads them."""
        self._write("Deeper.xml", GATED.replace("Gated", "Deeper"))
        gated = GATED.replace("<includes>", '<includes><include file="Deeper.xml"/>')
        includes = f'<include file="Gated.xml" condition="{SINCE_22}"/>'
        home = f'<include content="DeeperInclude" condition="{SINCE_22}"/>'
        self.assertEqual(self._rows(self._skin("omega", includes, home, gated)), [])
        self.assertIn("xml.unknown-infolabel Deeper.xml:5",
                      self._rows(self._skin("omega", includes + '<include file="Deeper.xml"/>',
                                            '<include content="DeeperInclude"/>', gated)))

    def test_call_loads_its_file_whatever_its_condition(self):
        """A window's call names the file and loads it before Kodi tests the condition."""
        home = (f'<include file="Gated.xml" content="GatedInclude" condition="{SINCE_22}"/>\n'
                '<control type="label"><label>$VAR[GatedVar]</label></control>')
        self.assertNotIn("variables.undefined Home.xml:4", self._rows(self._skin("omega", "", home)))

    def test_first_read_use_carries_the_row(self):
        """A string id the unloaded file uses first is reported at the use Kodi reads."""
        gated = GATED.replace("$INFO[ListItem.NoSuchInfo]", "$LOCALIZE[31999]")
        home = '<control type="label"><label>$LOCALIZE[31999]</label></control>'
        includes = f'<include file="Gated.xml" condition="{SINCE_22}"/>'
        self.assertIn("labels.undefined Home.xml:3", self._rows(self._skin("omega", includes, home, gated)))

    def test_faults_of_the_file_itself_stay(self):
        """A byte order mark and broken XML are wrong on every release."""
        includes = f'<include file="Gated.xml" condition="{SINCE_22}"/>'
        bom = self._skin("omega", includes, "", "\ufeff" + GATED).check_file_integrity()
        self.assertEqual([row["rule"] for row in bom], ["files.bom"])
        broken = self._skin("omega", includes, "", GATED.replace("</variable>", "", 1)).check_values()
        self.assertEqual([row["rule"] for row in broken], ["xml.parse-error"])

    def test_notice_names_the_file(self):
        """The run says which file it left out."""
        self.assertEqual(self._gated("omega", SINCE_22).addon.notices,
                         [f"{os.path.join('16x9', 'Gated.xml')} is skipped: Kodi 21 (Omega) never loads it"])
        self.assertEqual(self._gated("piers", SINCE_22).addon.notices, [])

    def test_definitions_in_the_file_can_be_looked_up(self):
        """The editor still finds a name in a file the release never loads."""
        entry = self._gated("omega", SINCE_22).addon.return_node("GatedInclude", folder="16x9")
        self.assertEqual((os.path.basename(entry["file"]), entry["line"]), ("Gated.xml", 4))


class TestUnreadCall(_UnreadCase):
    """An include call whose condition is false on every build of the targeted release."""

    BODY = ('<include name="Body">\n<control type="label"><label>$VAR[$PARAM[text]]</label></control>\n</include>\n'
            '<include name="Outer">\n<include content="Body"><param name="text" value="NoSuchVar"/></include>\n'
            '</include>')

    def _call(self, name, condition=None):
        """An include call, under a condition when one is given."""
        gate = f' condition="{condition}"' if condition else ""
        return f'<include content="{name}"{gate}/>'

    def test_call_and_what_it_passes_go_unread(self):
        """An undefined name in the call or its params is no fault on a release that skips it."""
        home = (f'<include content="NoSuchInclude" condition="{SINCE_22}">\n'
                '<param name="text" value="$VAR[NoSuchVar]"/>\n</include>')
        self.assertEqual(self._rows(self._skin("omega", "", home, "")), [])
        self.assertEqual(self._rows(self._skin("piers", "", home, "")),
                         ["includes.undefined Home.xml:3", "variables.undefined Home.xml:4"])

    def test_body_only_skipped_calls_reach_goes_unread(self):
        """The include a skipped call names is unread, with the ones only it calls."""
        fault = "variables.undefined Includes.xml:3"
        gated = self._skin("omega", self.BODY, self._call("Outer", SINCE_22), "")
        self.assertEqual(self._rows(gated), [])
        both = self._skin("omega", self.BODY, self._call("Outer", SINCE_22) + self._call("Outer"), "")
        self.assertEqual(self._rows(both), [fault])
        newer = self._skin("piers", self.BODY, self._call("Outer", SINCE_22), "")
        self.assertEqual(self._rows(newer), [fault])

    def test_condition_through_an_expression(self):
        """The version test can sit in an expression the call names."""
        expression = f'<expression name="IsNew">{SINCE_22}</expression>\n'
        home = self._call("NoSuchInclude", "$EXP[IsNew]")
        self.assertEqual(self._rows(self._skin("omega", expression, home, "")), [])
        self.assertEqual(self._rows(self._skin("piers", expression, home, "")), ["includes.undefined Home.xml:3"])

    def test_plain_false_is_not_the_release(self):
        """A plain false, which scripts write for a user's settings, leaves everything checked."""
        expression = '<expression name="Off">False</expression>\n'
        for condition in ("false", "$EXP[Off]"):
            home = self._call("NoSuchInclude", condition)
            self.assertEqual(self._rows(self._skin("omega", expression, home, "")), ["includes.undefined Home.xml:3"])
        skin = self._skin("omega", '<include file="Gated.xml" condition="false"/>', self._call("GatedInclude"))
        self.assertEqual(skin.addon.notices, [])
        self.assertIn("xml.unknown-infolabel Gated.xml:5", self._rows(skin))

    def test_line_shared_with_a_read_element_keeps_its_rows(self):
        """A skipped call hides nothing written beside it."""
        home = self._call("NoSuchInclude", SINCE_22) + '<control type="label"><label>$VAR[NoSuchVar]</label></control>'
        self.assertIn("variables.undefined Home.xml:3", self._rows(self._skin("omega", "", home, "")))


if __name__ == "__main__":
    unittest.main()
