"""Kodi repo rules from kodi-addon-checker, reported as labeled warnings."""

import gzip
import io
import os
import struct
import sys
import tempfile
import time
import unittest
import zlib
from contextlib import nullcontext
from unittest import mock
from urllib.error import URLError

package_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if package_dir not in sys.path:
    sys.path.insert(0, package_dir)

from libs.addon import repository
from libs.infoprovider.provider import InfoProvider
from libs.validation.repo import ValidationRepo


def _png(width, height):
    """Smallest valid PNG header of the given size."""
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr
            + struct.pack(">I", zlib.crc32(b"IHDR" + ihdr)))


def _solid_png(width, height, alpha=255, color=6):
    """Full PNG of one flat color, RGBA by default or else RGB."""
    pixel = bytes((10, 20, 30, alpha)) if color == 6 else bytes((10, 20, 30))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, color, 0, 0, 0)
    data = zlib.compress((b"\x00" + pixel * width) * height)

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", data) + chunk(b"IEND", b"")


GOOD_PO = 'msgid ""\nmsgstr ""\n\nmsgctxt "#31000"\nmsgid "a"\nmsgstr ""\n'


def _addon_list(**versions):
    """Mirror reply holding a gzipped list of the add-ons at the versions given."""
    rows = "".join(f'<addon id="{name}" version="{version}"/>' for name, version in versions.items())
    return io.BytesIO(gzip.compress(f"<addons>{rows}</addons>".encode()))


class _CutOff(io.RawIOBase):
    """Mirror reply that ends early."""

    def __init__(self, data):
        self.data = data

    def read(self, size=-1):
        """Read all that arrived at once, then nothing."""
        data, self.data = self.data, b""
        return data


class TestRepo(unittest.TestCase):
    """Each rule in isolation against an otherwise clean skin."""

    def setUp(self):
        """Set up a skin with an icon and a screenshot in resources and an en_gb strings.po."""
        self.temp_dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.temp_dir.name, "skin.test")
        os.makedirs(os.path.join(self.path, "16x9"))
        os.makedirs(os.path.join(self.path, "resources"))
        self._write("resources/icon.png", _png(256, 256))
        self._write("resources/screenshot.png", _png(1920, 1080))
        self._write("language/resource.language.en_gb/strings.po", GOOD_PO)

    def tearDown(self):
        self.temp_dir.cleanup()

    def _write(self, rel, data):
        path = os.path.join(self.path, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb" if isinstance(data, bytes) else "w", encoding=None if isinstance(data, bytes) else "utf-8") as f:
            f.write(data)

    def _addon(self, version="1.0.0", news="Fixes", addon_id="skin.test", gui="5.18.0",
               assets="<icon>resources/icon.png</icon><screenshot>resources/screenshot.png</screenshot>"):
        """Write a skin addon.xml that passes every rule unless a field is overridden."""
        self._write("addon.xml", f'<?xml version="1.0" encoding="UTF-8"?>\n<addon id="{addon_id}" version="{version}" '
                                 f'name="Test" provider-name="me"><requires><import addon="xbmc.gui" version="{gui}"/>'
                                 '</requires><extension point="xbmc.gui.skin" debugging="false">'
                                 '<res width="1920" height="1080" aspect="16:9" default="true" folder="16x9"/>'
                                 '</extension><extension point="xbmc.addon.metadata">'
                                 '<summary lang="en_GB">s</summary><description lang="en_GB">d</description>'
                                 '<platform>all</platform><license>GPL-2.0-or-later</license>'
                                 f'<news>{news}</news><assets>{assets}</assets></extension></addon>')

    def _messages(self, settings=None):
        """Sorted repo check messages for the test skin."""
        provider = InfoProvider()
        provider.settings = settings or {}
        provider.init_addon(self.path)
        return sorted(r["message"] for r in provider.get_check_listitems("repo") if r.get("file"))

    def test_clean_skin(self):
        self._addon()
        self.assertEqual(self._messages(), [])

    def test_forced_release_that_cannot_load_the_skin(self):
        """The repo check reports an xbmc.gui import the release named in the settings refuses."""
        self._addon(gui="5.18.0")
        self.assertEqual(self._messages({"kodi_release": "omega"}),
                         ["Kodi repo: xbmc.gui 5.18.0 is newer than the 5.17.0 Kodi 21 (Omega) ships, "
                          "so it will not load the skin"])
        self._addon(gui="5.16.0")
        self.assertEqual(self._messages({"kodi_release": "piers"}),
                         ["Kodi repo: xbmc.gui 5.16.0 is older than the 5.17.0 Kodi 22 (Piers) still accepts, "
                          "so it will not load the skin"])
        self._addon(gui="5.19.0")
        self.assertEqual(self._messages({"kodi_release": "piers"}),
                         ["Kodi repo: xbmc.gui 5.19.0 is newer than the 5.18.0 Kodi 22 (Piers) ships, "
                          "so it will not load the skin"])
        self.assertEqual(self._messages({"kodi_release": "q"}), [])

    def test_forced_release_newer_than_the_gui_import(self):
        """An import below what the release ships is reported, except for one in development."""
        self._addon(gui="5.17.0")
        self.assertEqual(self._messages({"kodi_release": "piers"}),
                         ["Kodi repo: xbmc.gui 5.17.0 loads on Kodi 22 (Piers), but a skin submitted for it "
                          "has to import the 5.18.0 it ships"])
        self.assertEqual(self._messages({"kodi_release": "omega"}), [])
        self._addon(gui="5.18.0")
        self.assertEqual(self._messages({"kodi_release": "piers"}), [])
        self.assertEqual(self._messages({"kodi_release": "q"}), [])

    def test_imports_the_repo_lacks(self):
        """A needed import the repo lacks, or holds only older, is reported; the rest pass."""
        self._addon()
        with open(os.path.join(self.path, "addon.xml"), encoding="utf-8") as f:
            text = f.read()
        self._write("addon.xml", text.replace("</requires>", "\n".join([
            "", '<import addon="script.held" version="2.0.0"/>', '<import addon="script.newer" version="2.1.0"/>',
            '<import addon="script.beta" version="2.0.0"/>', '<import addon="script.gone" version="1.0.0"/>',
            '<import addon="script.extra" version="1.0.0" optional="true"/>', '<import addon="kodi.resource" version="1.0.0"/>',
            '<import addon="script.unversioned"/>', "</requires>"])))
        provider = InfoProvider()
        provider.init_addon(self.path)
        held = {"script.held": "2.0.0+matrix.1", "script.newer": "2.0.9", "script.beta": "2.0.0~beta3",
                "script.unversioned": "0.1"}
        rows = ValidationRepo(provider.addon, held).check()
        self.assertEqual([(r["rule"], r["subject"], r["line"]) for r in rows],
                         [("repo.import-too-new", "script.newer", 4), ("repo.import-too-new", "script.beta", 5),
                          ("repo.import-missing", "script.gone", 6)])
        self.assertIn("script.newer 2.1.0 is imported, but the repo for Kodi 22 (Piers) holds 2.0.9", rows[0]["message"])
        self.assertEqual(ValidationRepo(provider.addon).check(), [])

    def test_addon_xml_rules(self):
        self._addon(version="1.0", news="x" * 1501, addon_id="skin.other")
        messages = self._messages()
        self.assertIn("Kodi repo: addon id skin.other does not match folder skin.test", messages)
        self.assertIn("Kodi repo: <news> is 1501 characters, over the 1500 limit", messages)
        self._addon(version="v1")
        self.assertIn("Kodi repo: version 'v1' is not major.minor.revision (e.g. 1.0.0)", self._messages())

    def test_news_without_text(self):
        """Blank news, line breaks and spaces included, is reported as empty."""
        for news in ("", "\n        "):
            self._addon(news=news)
            self.assertEqual(self._messages(), ["Kodi repo: <news> is empty"])

    def test_artwork(self):
        """Empty, missing, undeclared, misplaced or wrongly sized artwork is reported."""
        self._write("fanart.jpg", b"\xff\xd8")
        self._write("resources/big.png", _png(300, 300))
        self._addon(assets="<icon>resources/big.png</icon><screenshot>missing.jpg</screenshot><banner/>")
        self.assertEqual(self._messages(), [
            "Kodi repo: empty <banner> tag in <assets>",
            "Kodi repo: fanart.jpg should be declared in addon.xml <assets>",
            "Kodi repo: fanart.jpg should be in the resources folder",
            "Kodi repo: icon is 300x300, the repo accepts 256x256 or 512x512",
            "Kodi repo: screenshot missing.jpg does not exist",
        ])

    def test_transparency(self):
        """Icon and screenshot must be solid and a clearlogo transparent; fanart is unchecked."""
        self._write("resources/icon.png", _solid_png(256, 256, alpha=0))
        self._write("resources/screenshot.png", _solid_png(1920, 1080))
        self._write("resources/fanart.png", _solid_png(1280, 720, alpha=0))
        self._write("resources/clearlogo.png", _solid_png(400, 155))
        self._write("resources/clearlogo-rgb.png", _solid_png(800, 310, color=2))
        self._addon(assets="<icon>resources/icon.png</icon><screenshot>resources/screenshot.png</screenshot>"
                           "<fanart>resources/fanart.png</fanart><clearlogo>resources/clearlogo.png</clearlogo>"
                           "<clearlogo>resources/clearlogo-rgb.png</clearlogo>")
        self.assertEqual(self._messages(), [
            "Kodi repo: clearlogo has no transparent pixels, the repo wants a transparent background",
            "Kodi repo: clearlogo is not an RGBA PNG, which the add-on checker reads as solid; "
            "the repo wants a transparent background",
            "Kodi repo: icon has transparent pixels, the repo wants it solid",
        ])

    def test_skin_screenshots(self):
        """A skin needs at least one screenshot and at most ten."""
        self._addon(assets="<icon>resources/icon.png</icon>")
        self.assertEqual(self._messages(), ["Kodi repo: <assets> lists no <screenshot>, which a skin submission needs"])
        self._addon(assets="<icon>resources/icon.png</icon>"
                           + "<screenshot>resources/screenshot.png</screenshot>" * 11)
        self.assertEqual(self._messages(),
                         ["Kodi repo: <assets> lists 11 screenshots, over the 10 a skin submission may have"])

    def test_skin_icon_and_fanart_in_resources(self):
        """A skin keeps a declared icon and fanart in resources."""
        self._write("icon.png", _png(256, 256))
        self._write("media/fanart.jpg", b"\xff\xd8")
        self._addon(assets="<icon>icon.png</icon><fanart>media/fanart.jpg</fanart>"
                           "<screenshot>resources/screenshot.png</screenshot>")
        self.assertEqual([m for m in self._messages() if "resources folder" in m], [
            "Kodi repo: icon.png should be in the resources folder",
            "Kodi repo: media/fanart.jpg should be in the resources folder",
        ])

    def test_skin_rules_leave_other_addons_alone(self):
        """A script needs no screenshot and may keep its icon anywhere."""
        self._write("icon.png", _png(256, 256))
        self._write("addon.xml", '<?xml version="1.0" encoding="UTF-8"?>\n<addon id="skin.test" version="1.0.0" '
                                 'name="Test" provider-name="me"><extension point="xbmc.python.script" library="a.py"/>'
                                 '<extension point="xbmc.addon.metadata"><summary lang="en_GB">s</summary>'
                                 '<description lang="en_GB">d</description><platform>all</platform>'
                                 '<license>GPL-2.0-or-later</license><assets><icon>icon.png</icon></assets>'
                                 '</extension></addon>')
        self.assertEqual([m for m in self._messages() if "screenshot" in m or "resources folder" in m], [])

    def test_language_rules(self):
        self._addon()
        self._write("language/English/strings.po", GOOD_PO)
        self._write("language/resource.language.de_de/strings.po",
                    'msgctxt "#31000"\nmsgid "a"\nmsgstr ""\n\nmsgctxt "#31000"\nmsgid "b"\nmsgstr ""\n')
        self.assertEqual(self._messages(), [
            "Kodi repo: language/English uses the old language folder layout; use resource.language.<code>",
            'Kodi repo: language/resource.language.de_de/strings.po is missing the msgid "" / msgstr "" header',
            "Kodi repo: string id 31000 is defined twice (first on line 1)",
        ])

    def test_language_folder_not_in_lowercase(self):
        """A language folder with an uppercase letter gets one warning naming its lowercase name."""
        self._addon()
        self._write("language/resource.language.en_GB/strings.po", GOOD_PO)
        provider = InfoProvider()
        provider.settings = {}
        provider.init_addon(self.path)
        rows = [i for i in provider.get_check_listitems("repo") if i.get("rule") == "repo.language-case"]
        self.assertEqual([(r["subject"], r["message"]) for r in rows], [(
            "resource.language.en_GB",
            "Kodi repo: language/resource.language.en_GB should be resource.language.en_gb; Weblate takes both "
            "cases for one language and re-creates the old folder")])

    def test_skin_strings_only_under_resources(self):
        """A skin with en_gb strings only in resources/language gets the en_gb warning naming it."""
        import shutil
        self._addon()
        shutil.rmtree(os.path.join(self.path, "language"))
        self._write("resources/language/resource.language.en_gb/strings.po", GOOD_PO)
        self.assertEqual([m for m in self._messages() if "en_gb" in m], [
            "Kodi repo: no language/resource.language.en_gb folder; Kodi reads a skin's strings from language/, "
            "so the ones in resources/language/resource.language.en_gb are lost on Kodi 21 and after a skin "
            "reload on Kodi 22"])

    def test_po_bom_and_a_msgid_without_value_are_reported(self):
        """A BOM reads as the checker reports it, and a msgid with no value is named."""
        self._addon()
        self._write("language/resource.language.de_de/strings.po", b"\xef\xbb\xbf" + GOOD_PO.encode())
        self._write("language/resource.language.fr_fr/strings.po", GOOD_PO + 'msgctxt "#31001"\nmsgid\n')
        self.assertEqual(self._messages(), [
            "Kodi repo: language/resource.language.de_de/strings.po starts with a BOM (byte order mark)",
            "Kodi repo: language/resource.language.fr_fr/strings.po: msgid has no quoted value",
        ])

    def test_po_syntax_error_names_the_line_and_what_it_follows(self):
        """A bare syntax error names what is wrong: an entry out of order, or an unreadable line."""
        self._addon()
        self._write("language/resource.language.cs_cz/strings.po",
                    GOOD_PO + 'msgctxt "#31087"\nmsgstr "Prapor"\nmsgstr "Banner"\n')
        self._write("language/resource.language.de_de/strings.po", GOOD_PO + "Banner Wall\n")
        self.assertEqual(self._messages(), [
            'Kodi repo: language/resource.language.cs_cz/strings.po: msgstr cannot follow msgctxt "#31087"',
            "Kodi repo: language/resource.language.de_de/strings.po: a line that is not a msgctxt, msgid, msgstr, "
            "comment or quoted text: Banner Wall",
        ])

    def test_nested_addon_reported_once_and_its_files_skipped(self):
        """A folder with its own addon.xml is one warning; nothing inside it is checked."""
        self._addon()
        self._write("addons/script.x/addon.xml", "<addon/>")
        self._write("addons/script.x/default.py", "pass")
        self._write("addons/script.x/tests/helper/addon.xml", "<addon/>")
        self._write("addons/script.x/art.psd", b"8BPS")
        self.assertEqual(self._messages(), [
            "Kodi repo: addons/script.x is a separate add-on inside this one. The Kodi repo takes one "
            "add-on per submission; outside the repo this works",
        ])

    def test_file_types(self):
        """A file ending outside the whitelist is reported; dotfiles and .xbt files are not."""
        self._addon()
        self._write("media/logo.psd", b"8BPS")
        self._write(".gitignore", "*.pyc")
        self._write("media/Textures.xbt", b"XBTF")
        self.assertEqual(self._messages(), ["Kodi repo: media/logo.psd has a file ending the add-on checker does not whitelist, "
                                            "so a repo PR gets a warning for it"])


class TestAddonList(unittest.TestCase):
    """Reading and refreshing a release's add-on list."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.folder = os.path.join(self.temp_dir.name, "repo")
        self.path = repository.list_path(self.folder, "piers")

    def tearDown(self):
        self.temp_dir.cleanup()

    def _refresh(self, reply):
        """Refresh the list, expecting a warning if the mirror fails; how often it was asked."""
        with mock.patch.object(repository, "urlopen", side_effect=[reply]) as asked, \
                self.assertLogs(repository.logger, "WARNING") if not isinstance(reply, io.BytesIO) else nullcontext():
            repository.refresh_list(self.folder, "piers")
        return asked.call_count

    def test_version_order(self):
        """Versions sort by number, ~ below the end and any other suffix above it."""
        ordered = ["", "0.0.1~", "0.3", "0.3c", "1.0~beta2", "1.0~beta10", "1.0", "1.0+matrix.1", "1.0.0", "1.2", "1.10",
                   "2026.4.9", "1:0.1"]
        self.assertEqual(sorted(reversed(ordered), key=repository.version_key), ordered)
        self.assertEqual(repository.version_key("1.0-R1"), repository.version_key("1.0-r1"))

    def test_highest_copy_wins(self):
        """An add-on listed twice gives its highest version, whichever comes first."""
        self.assertEqual(self._refresh(_addon_list(a="1.10", b="2.0")), 1)
        self.assertEqual(repository.read_versions(self.path), {"a": "1.10", "b": "2.0"})
        with gzip.open(self.path, "wb") as f:
            f.write(b'<addons><addon id="a" version="1.10"/><addon id="a" version="1.9"/></addons>')
        self.assertEqual(repository.read_versions(self.path), {"a": "1.10"})

    def test_refresh_only_when_old(self):
        """A list under a day old is kept; an older one is replaced."""
        self._refresh(_addon_list(a="1.0"))
        self.assertEqual(self._refresh(_addon_list(a="2.0")), 0)
        self.assertEqual(repository.read_versions(self.path), {"a": "1.0"})
        old = time.time() - repository.MAX_AGE - 1
        os.utime(self.path, (old, old))
        self.assertEqual(self._refresh(_addon_list(a="2.0")), 1)
        self.assertEqual(repository.read_versions(self.path), {"a": "2.0"})

    def test_failed_download_keeps_the_old_list(self):
        """No connection or a cut-off download leaves the old list; with none there is nothing."""
        self._refresh(URLError("offline"))
        self.assertIsNone(repository.read_versions(self.path))
        self._refresh(_addon_list(a="1.0"))
        old = time.time() - repository.MAX_AGE - 1
        os.utime(self.path, (old, old))
        for reply in (URLError("offline"), _CutOff(_addon_list(a="2.0").getvalue()[:-12])):
            self._refresh(reply)
            self.assertEqual(repository.read_versions(self.path), {"a": "1.0"})


if __name__ == "__main__":
    unittest.main()
