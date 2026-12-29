"""Unit tests for BOM and line-ending validation."""

import os
import sys
import tempfile
import unittest

package_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if package_dir not in sys.path:
    sys.path.insert(0, package_dir)

from libs.infoprovider.provider import InfoProvider
from libs.validation.filecheck import _case_clashes

ADDON_XML = """<?xml version="1.0" encoding="UTF-8"?>
<addon id="skin.test" version="1.0.0" name="Test Skin" provider-name="Test">
    <requires>
        <import addon="xbmc.gui" version="5.15.0"/>
    </requires>
    <extension point="xbmc.gui.skin" debugging="false">
        <res width="1920" height="1080" aspect="16:9" default="true" folder="16x9" />
    </extension>
</addon>
"""

WINDOW_XML = '<?xml version="1.0" encoding="UTF-8"?>\n<window>\n    <controls/>\n</window>\n'


class TestFileIntegrity(unittest.TestCase):
    """Line endings and BOM, including files a runtime addon owns."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.skin_path = self.temp_dir.name
        self.xml_dir = os.path.join(self.skin_path, "16x9")
        os.makedirs(self.xml_dir, exist_ok=True)

        with open(os.path.join(self.skin_path, "addon.xml"), "w", encoding="utf-8") as f:
            f.write(ADDON_XML)

    def tearDown(self):
        self.temp_dir.cleanup()

    def write(self, name, text, *, crlf=False, bom=False):
        """Write `name` into the xml folder with the requested line endings and BOM."""
        data = text.replace("\n", "\r\n").encode() if crlf else text.encode()
        if bom:
            data = b"\xef\xbb\xbf" + data
        path = os.path.join(self.xml_dir, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def issues(self):
        provider = InfoProvider()
        provider.settings = {}
        provider.init_addon(self.skin_path)
        return provider.check_file_integrity()

    def test_sixteen_bit_png_in_packed_folders(self):
        """A 16-bit PNG that TexturePacker would pack is an error; elsewhere it is fine."""
        def png(depth):
            return b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + b"\x00\x00\x00\x01" * 2 + bytes([depth, 6])
        for rel, depth in (("media/deep.png", 16), ("media/flat.png", 8), ("themes/dark/deep.png", 16),
                           ("extras/deep.png", 16)):
            path = os.path.join(self.skin_path, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(png(depth))
        rows = sorted(os.path.relpath(i["file"], self.skin_path) for i in self.issues() if "16-bit" in i["message"])
        self.assertEqual(rows, [os.path.join("media", "deep.png"), os.path.join("themes", "dark", "deep.png")])

    def test_bom_in_any_text_file(self):
        """A BOM is reported in strings.po and addon.xml, not only in window files."""
        lang = os.path.join(self.skin_path, "language", "resource.language.en_gb")
        os.makedirs(lang)
        with open(os.path.join(lang, "strings.po"), "wb") as f:
            f.write(b"\xef\xbb\xbfmsgid \"\"\nmsgstr \"\"\n")
        with open(os.path.join(self.skin_path, "addon.xml"), "wb") as f:
            f.write(b"\xef\xbb\xbf" + ADDON_XML.encode())
        rows = sorted(os.path.basename(i["file"]) for i in self.issues() if "BOM" in i["message"])
        self.assertEqual(rows, ["addon.xml", "strings.po"])

    def _put(self, rel, data=b"x"):
        path = os.path.join(self.skin_path, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)

    def test_repo_file_rules(self):
        """Repo-only rules are labeled warnings; a case clash is an error."""
        self._put("resources/helper.py")
        self._put("extras/keys.xml", b"<?xml version='1.0'?>\n<keymap><global/></keymap>")
        self._put("16x9/Home - Copy.xml", b"<window/>")
        self._put("media/\u00c4rger.png".encode().decode())
        self._put("16x9/a.xml", b"<window/>")
        self._put("16x9/A.xml", b"<window/>")
        rows = sorted((i["severity"], i["message"]) for i in self.issues()
                      if "BOM" not in i["message"] and "line endings" not in i["message"])
        self.assertEqual(rows, [
            ("error", "16x9/A.xml and 16x9/a.xml differ only by case; one overwrites the other on Windows and macOS"),
            ("warning", "Kodi repo: Home - Copy.xml looks like a leftover, not a skin file"),
            ("warning", "Kodi repo: media/\u00c4rger.png has a non-ASCII name"),
            ("warning", "Kodi repo: skins may not ship keymaps (keys.xml)"),
            ("warning", "Kodi repo: skins may not ship python scripts (helper.py)"),
        ])

    def test_case_clash_rows_match_the_renames_needed(self):
        """Three clashing names listed out of order give two rows."""
        rows = [rel for rel, _ in _case_clashes(["b.xml", "a.xml", "A.XML", "A.xml"])]
        self.assertEqual(rows, ["A.xml", "a.xml"])

    def test_keymap_after_many_comments(self):
        """Dozens of leading comments never hang the check; a keymap behind some is found."""
        self._put("16x9/Notes.xml", b"<!-- x -->\n" * 45 + b"<window/>")
        self._put("extras/keys.xml", b"<!-- a -->\n" * 3 + b"<keymap/>")
        rules = [i["rule"] for i in self.issues() if i["rule"] == "files.keymap"]
        self.assertEqual(rules, ["files.keymap"])

    def test_executable_bit_comes_from_git(self):
        """The mode git records is what a PR ships."""
        import subprocess
        self._put("16x9/Home.xml", b"<window/>")
        for args in (["init", "-q"], ["add", "-A"], ["update-index", "--chmod=+x", "16x9/Home.xml"]):
            subprocess.run(["git", "-C", self.skin_path, *args], check=True, capture_output=True)
        self.assertIn("Kodi repo: Home.xml is marked executable", [i["message"] for i in self.issues()])

    def test_executable_bit_from_a_parent_checkout(self):
        """A skin inside a larger checkout, as in a repo-skins clone, gets the mode git records."""
        import shutil
        import subprocess
        self._put("16x9/Home.xml", b"<window/>")
        repo = tempfile.TemporaryDirectory()
        self.addCleanup(repo.cleanup)
        skin = os.path.join(repo.name, "skin.test")
        shutil.copytree(self.skin_path, skin)
        for args in (["init", "-q"], ["add", "-A"], ["update-index", "--chmod=+x", "skin.test/16x9/Home.xml"]):
            subprocess.run(["git", "-C", repo.name, *args], check=True, capture_output=True)
        self.skin_path = skin
        self.assertIn("Kodi repo: Home.xml is marked executable", [i["message"] for i in self.issues()])

    def test_skin_untracked_in_a_checkout_is_read_from_the_folder(self):
        """A skin inside a checkout that does not track it is read from the folder, not as empty."""
        import subprocess
        self._put("helper.py", b"x = 1\n")
        subprocess.run(["git", "-C", self.skin_path, "init", "-q"], check=True, capture_output=True)
        self.assertIn("Kodi repo: skins may not ship python scripts (helper.py)",
                      [i["message"] for i in self.issues()])

    @unittest.skipIf(os.name == "nt", "the fsmonitor command is a shell line")
    def test_fsmonitor_command_in_the_skin_repo_never_runs(self):
        """Reading git's index never runs a command the skin's .git/config names for fsmonitor."""
        import subprocess
        marker = os.path.join(self.skin_path, "ran")
        self._put("16x9/Home.xml", b"<window/>")
        for args in (["init", "-q"], ["add", "-A"], ["config", "core.fsmonitor", f"touch '{marker}'; false"]):
            subprocess.run(["git", "-C", self.skin_path, *args], check=True, capture_output=True)
        self.issues()
        self.assertFalse(os.path.exists(marker))

    def test_crlf_reported(self):
        """A skin-authored file with Windows line endings is an error."""
        self.write("Home.xml", WINDOW_XML, crlf=True)

        issues = self.issues()

        self.assertTrue(
            any(i["file"].endswith("Home.xml") and "Windows line endings" in i["message"] for i in issues),
            f"Should flag CRLF in a skin file, got: {issues}",
        )

    def test_bom_reported(self):
        """A skin-authored file with a BOM is an error."""
        self.write("Home.xml", WINDOW_XML, bom=True)

        issues = self.issues()

        self.assertTrue(
            any(i["file"].endswith("Home.xml") and "BOM" in i["message"] for i in issues),
            f"Should flag a BOM in a skin file, got: {issues}",
        )

    def test_generated_shortcuts_file_is_checked_like_any_other(self):
        """Skins may ship it, and the Kodi repo reviews its line endings when they do."""
        self.write("script-skinshortcuts-includes.xml", WINDOW_XML, crlf=True)

        issues = self.issues()

        self.assertTrue(
            any("skinshortcuts" in i["file"] and "Windows line endings" in i["message"] for i in issues),
            f"Should flag CRLF in a shipped generated file, got: {issues}",
        )

    def test_unix_endings_raise_nothing(self):
        self.write("Home.xml", WINDOW_XML)

        self.assertEqual(self.issues(), [])

    def test_every_text_file_is_checked(self):
        """CRLF in any text file, however far in; binary, dot files and the report skipped."""
        self.write("Home.xml", WINDOW_XML)
        self._put("LICENSE", b"GPL\r\n")
        self._put("extras.json", b"{}\r\n")
        self._put("16x9/Large.XML", b"<!-- x -->\n" * 4000 + b"<window/>\r\n")
        self._put("media/icon.png", b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
        self._put(".github/workflows/ci.yml", b"on: push\r\n")
        self._put("validation_report.html", b"<html>\r\n")
        flagged = sorted(os.path.relpath(i["file"], self.skin_path).replace(os.sep, "/")
                         for i in self.issues() if i["rule"] == "files.line-endings")
        self.assertEqual(flagged, ["16x9/Large.XML", "LICENSE", "extras.json"])

    def test_skin_path_naming_git_is_checked(self):
        """A skin under a folder whose name holds .git is still checked."""
        parent = os.path.join(self.skin_path, "x.github")
        os.makedirs(os.path.join(parent, "16x9"))
        for rel, data in (("addon.xml", ADDON_XML.encode()), ("16x9/Home.xml", WINDOW_XML.encode()),
                          ("16x9/Includes.xml", b"\xef\xbb\xbf<includes/>\r\n")):
            with open(os.path.join(parent, rel), "wb") as f:
                f.write(data)
        provider = InfoProvider()
        provider.settings = {}
        provider.init_addon(parent)
        rules = sorted(i["rule"] for i in provider.check_file_integrity())
        self.assertEqual(rules, ["files.bom", "files.line-endings"])


if __name__ == "__main__":
    unittest.main()
