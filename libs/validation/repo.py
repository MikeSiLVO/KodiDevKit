"""Kodi repo submission rules from kodi-addon-checker and repo reviewers, as labeled warnings."""

from __future__ import annotations

import copy
import os
import posixpath
import re

from lxml import etree as ET
from lxml.etree import XMLSchema

from ..addon.repository import version_key
from ..polib.polib import pofile
from ..utils.images import get_image_info, has_transparent_pixels
from ..utils.xml import PARSER
from .constants import SEVERITY_WARNING
from .filecheck import nested_addons, shipped_files

# a frozen build keeps no libs folders on disk for ".." to step out of
SCHEMA_DIR = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "..", "data",
                                           "addon_schema"))

# kodi_addon_checker/check_allowed_versions.py
VERSION = re.compile(r"^(\d+\.\d+(\.\d+){0,4}([+~\w]+(\.\d+)?)?)$")
# kodi_addon_checker/check_string.py
LANG_CODE = re.compile(r"^[a-z]{2,3}(?:_[a-zA-Z]{2}(?:@\S+)?)?$")
# kodi_addon_checker/check_files.py
WHITELIST = re.compile(
    r"\.?(py|xml|gif|png|jpg|jpeg|md|txt|po|json|markdown|yml|rst|ini|flv|wav|mp4|html|css|lst|pkla|g|"
    r"template|in|cfg|xsd|directory|help|list|mpeg|pls|info|ttf|xsp|theme|yaml|dict|crt|ico)?$", re.I)
# kodi_addon_checker/check_artwork.py: extensions, sizes, largest file in KB, transparency wanted
ARTWORK = {
    "icon": ((".png",), ((256, 256), (512, 512)), None, False),
    "fanart": ((".jpg", ".jpeg", ".png"), ((1280, 720), (1920, 1080), (3840, 2160)), 1000, None),
    "screenshot": ((".jpg", ".jpeg", ".png"), ((1280, 720), (1920, 1080)), 750, False),
    "banner": ((".jpg", ".jpeg", ".png"), ((1000, 185),), None, False),
    "clearlogo": ((".png",), ((400, 155), (800, 310)), None, True),
}
MAX_SCREENSHOTS = 10
# the extension points the checker has schemas for; a skin validates the two it uses
SKIN_SCHEMAS = {"xbmc.addon.metadata": "matrix_metadata.xsd", "xbmc.gui.skin": "gotham_skin.xsd"}
KNOWN_POINTS = {
    "kodi.audiodecoder", "kodi.audioencoder", "kodi.context.item", "kodi.gameclient", "kodi.game.controller",
    "kodi.imagedecoder", "kodi.inputstream", "kodi.peripheral", "kodi.pvrclient", "kodi.resource.games",
    "kodi.resource.images", "kodi.resource.language", "kodi.addon.metadata", "kodi.resource.uisounds",
    "kodi.resource.font", "kodi.vfs", "xbmc.addon.metadata", "xbmc.addon.repository", "xbmc.gui.skin",
    "xbmc.metadata.scraper.albums", "xbmc.metadata.scraper.artists", "xbmc.metadata.scraper.movies",
    "xbmc.metadata.scraper.musicvideos", "xbmc.metadata.scraper.tvshows", "xbmc.metadata.scraper.library",
    "xbmc.player.musicviz", "xbmc.python.script", "xbmc.python.lyrics", "xbmc.python.weather",
    "xbmc.python.library", "xbmc.python.pluginsource", "xbmc.python.module", "xbmc.service",
    "xbmc.subtitle.module", "xbmc.ui.screensaver", "xbmc.webinterface",
}


class ValidationRepo:
    """Checker for addon.xml, artwork, language files and file types by the Kodi repo's rules."""

    def __init__(self, addon, versions=None):
        self.addon = addon
        self.versions = versions
        self.issues = []

    def _add(self, rel, line, rule, message, subject=""):
        """Record one warning against a file of the addon."""
        self.issues.append({"message": f"Kodi repo: {message}", "file": os.path.join(self.addon.path, rel),
                            "line": line, "severity": SEVERITY_WARNING, "rule": rule, "subject": subject})

    def check(self, progress_callback=None):
        """Check the addon against the repo rules, one warning per finding."""
        self.issues = []
        if not self.addon:
            return self.issues
        if progress_callback:
            progress_callback("Checking addon.xml, artwork and language files...")
        try:
            root = ET.parse(os.path.join(self.addon.path, "addon.xml"), PARSER).getroot()
        except (OSError, ET.XMLSyntaxError):
            root = None
        if root is not None:
            self._check_addon_xml(root)
            self._check_artwork(root)
            if root.find("extension[@point='xbmc.gui.skin']") is not None:
                self._check_skin_artwork(root)
                self._check_imports(root)
        self._check_languages()
        for folder in nested_addons(self.addon.path):
            self._add(folder, 0, "repo.nested-addon", f"{folder} is a separate add-on inside this one. The Kodi repo takes one "
                                 f"add-on per submission; outside the repo this works")
        for rel, _executable in shipped_files(self.addon.path):
            name = rel.rsplit("/", 1)[-1]
            # dotfiles never reach a submission; a shipped .xbt is reported by the image check
            if name.startswith(".") or name.lower().endswith(".xbt"):
                continue
            if "." in name and not WHITELIST.match("." + name.rsplit(".", 1)[1]):
                self._add(rel, 0, "repo.file-type", f"{rel} has a file ending the add-on checker does not whitelist, "
                                                   f"so a repo PR gets a warning for it")
        if progress_callback:
            progress_callback(f"Complete: {len(self.issues)} repo issues found")
        return self.issues

    def _check_addon_xml(self, root):
        """Check the version, id, extensions and xbmc.gui import in addon.xml."""
        version = root.get("version")
        if not version or not VERSION.match(version):
            self._add("addon.xml", root.sourceline, "repo.version",
                      f"version {version!r} is not major.minor.revision (e.g. 1.0.0)", version or "")
        folder = os.path.basename(os.path.normpath(self.addon.path))
        if root.get("id") != folder:
            self._add("addon.xml", root.sourceline, "repo.id-mismatch",
                      f"addon id {root.get('id')} does not match folder {folder}", root.get("id") or "")
        bare = copy.deepcopy(root)
        for ext in list(bare.findall("extension")):
            point = ext.get("point")
            if point not in KNOWN_POINTS:
                self._add("addon.xml", ext.sourceline, "repo.extension-point", f"{point} is not a valid extension point",
                          point or "")
            elif point in SKIN_SCHEMAS:
                self._validate(ext, SKIN_SCHEMAS[point])
            bare.remove(ext)
        self._validate(bare, "addon.xsd")
        if not root.findall("extension[@point='xbmc.addon.metadata']"):
            self._add("addon.xml", root.sourceline, "repo.no-metadata", "addon.xml has no xbmc.addon.metadata extension")
        self._check_release(root)

    def _check_release(self, root):
        """Check the xbmc.gui import against the release the settings force."""
        forced = str(self.addon.settings.get("kodi_release") or "").strip().lower()
        release = next((r for r in self.addon.RELEASES if r["name"] == forced), None)
        node = root.find("requires/import[@addon='xbmc.gui']")
        if release is None or node is None:
            return
        version = node.get("version") or ""
        wanted = self.addon._safe_version_tuple(version)
        lowest = self.addon._safe_version_tuple(node.get("minversion") or version)
        name = release["label"]
        if wanted is None or lowest is None:
            return
        if lowest > self.addon._safe_version_tuple(release["gui_version"]):
            self._add("addon.xml", node.sourceline, "repo.gui-too-new", f"xbmc.gui {version} is newer than the "
                                                    f"{release['gui_version']} {name} ships, "
                                                    f"so it will not load the skin")
        elif wanted < self.addon._safe_version_tuple(release["gui_abi"]):
            self._add("addon.xml", node.sourceline, "repo.gui-too-old", f"xbmc.gui {version} is older than the "
                                                    f"{release['gui_abi']} {name} still accepts, "
                                                    f"so it will not load the skin")
        elif wanted < self.addon._safe_version_tuple(release["gui_version"]) and not release.get("development"):
            self._add("addon.xml", node.sourceline, "repo.gui-below-release", f"xbmc.gui {version} loads on {name}, but "
                                                    f"a skin submitted for it has to import the "
                                                    f"{release['gui_version']} it ships")

    def _check_imports(self, root):
        """Check the release's repo holds each add-on the skin needs, at its version or newer."""
        if self.versions is None:
            return
        name = self.addon.release_label(self.addon.api_version)
        for node in root.findall("requires/import"):
            addon, version = node.get("addon") or "", node.get("version") or ""
            # xbmc.* and kodi.* come with Kodi itself
            if not addon or addon.startswith(("xbmc.", "kodi.")) or node.get("optional") == "true":
                continue
            held = self.versions.get(addon)
            if held is None:
                self._add("addon.xml", node.sourceline, "repo.import-missing",
                          f"{addon} is not in the repo for {name}, so the skin cannot be submitted until it is", addon)
            elif version_key(held) < version_key(version):
                self._add("addon.xml", node.sourceline, "repo.import-too-new",
                          f"{addon} {version} is imported, but the repo for {name} holds {held}, "
                          f"so the skin cannot be installed from it", addon)

    def _validate(self, element, schema_name):
        """Validate against a schema, reporting each error at the addon.xml line it names."""
        schema = XMLSchema(ET.parse(os.path.join(SCHEMA_DIR, schema_name)))
        if not schema.validate(element):
            for error in schema.error_log:
                # an empty <assets> tag gets its own plainer message from the artwork check
                if "/assets/" in (error.path or "") and "The value '' is not accepted" in error.message:
                    continue
                self._add("addon.xml", error.line, "repo.schema", _plain_schema_error(error.message),
                          _plain_schema_error(error.message))

    def _check_artwork(self, root):
        """Check each artwork kind's declared images, and flag icon or fanart left undeclared."""
        for kind, spec in ARTWORK.items():
            images = [node.text for node in root.findall(f"extension/assets/{kind}")]
            fallback = {"icon": "icon.png", "fanart": "fanart.jpg"}.get(kind) if not images else None
            if fallback:
                if os.path.isfile(os.path.join(self.addon.path, fallback)):
                    self._add(fallback, 0, "repo.undeclared-asset", f"{fallback} should be declared in addon.xml <assets>")
                continue
            for image in images:
                self._check_image(kind, image, spec)

    def _check_image(self, kind, image, spec):
        """Check a declared image exists, then its type, size, file size and transparency."""
        extensions, sizes, max_kb, transparent = spec
        if not image or not image.strip():
            self._add("addon.xml", 0, "repo.empty-asset", f"empty <{kind}> tag in <assets>", kind)
            return
        rel = image.strip()
        path = os.path.join(self.addon.path, rel)
        if not os.path.isfile(path):
            self._add("addon.xml", 0, "repo.missing-asset", f"{kind} {rel} does not exist", kind)
            return
        ext = os.path.splitext(path)[1].lower()
        if ext not in extensions:
            self._add(rel, 0, "repo.asset-type", f"{kind} must be {'/'.join(extensions)}, not {ext}", kind)
        dims = dict(get_image_info(path)).get("Dimensions", "")
        if dims and tuple(int(v) for v in dims.split("x")) not in sizes:
            allowed = " or ".join(f"{w}x{h}" for w, h in sizes)
            self._add(rel, 0, "repo.asset-size", f"{kind} is {dims}, the repo accepts {allowed}", kind)
        if max_kb and os.path.getsize(path) > max_kb * 1024:
            self._add(rel, 0, "repo.asset-file-size", f"{kind} is {os.path.getsize(path) // 1024}KB, over {max_kb}KB", kind)
        if ext == ".png" and transparent is not None:
            self._check_transparency(rel, path, kind, transparent)

    def _check_transparency(self, rel, path, kind, wanted):
        """Check an image is solid or transparent, as the add-on checker wants for that artwork."""
        found = has_transparent_pixels(path)
        if found and not wanted:
            self._add(rel, 0, "repo.asset-transparency", f"{kind} has transparent pixels, the repo wants it solid", kind)
        elif wanted and found is None:
            self._add(rel, 0, "repo.asset-transparency", f"{kind} is not an RGBA PNG, which the add-on checker reads "
                                                         f"as solid; the repo wants a transparent background", kind)
        elif wanted and not found:
            self._add(rel, 0, "repo.asset-transparency",
                      f"{kind} has no transparent pixels, the repo wants a transparent background", kind)

    def _check_skin_artwork(self, root):
        """Check the screenshot count and that icon and fanart sit in resources, for reviewers."""
        self._check_screenshots(root)
        for kind, fallback in (("icon", "icon.png"), ("fanart", "fanart.jpg")):
            for rel, line, image in self._placed_assets(root, kind, fallback):
                if image and not posixpath.normpath(image.replace("\\", "/")).startswith("resources/"):
                    self._add(rel, line, "repo.asset-location", f"{image} should be in the resources folder", kind)

    def _check_screenshots(self, root):
        """Check a skin lists at least one screenshot and no more than the repo allows."""
        screenshots = root.findall("extension/assets/screenshot")
        if not screenshots:
            assets = root.find("extension/assets")
            self._add("addon.xml", (assets if assets is not None else root).sourceline, "repo.no-screenshot",
                      "<assets> lists no <screenshot>, which a skin submission needs", "screenshot")
        elif len(screenshots) > MAX_SCREENSHOTS:
            self._add("addon.xml", screenshots[MAX_SCREENSHOTS].sourceline, "repo.too-many-screenshots",
                      f"<assets> lists {len(screenshots)} screenshots, over the {MAX_SCREENSHOTS} a skin "
                      f"submission may have", "screenshot")

    def _placed_assets(self, root, kind, fallback):
        """File, line and path per declared asset, else the addon folder's default if present."""
        nodes = root.findall(f"extension/assets/{kind}")
        if nodes:
            return [("addon.xml", node.sourceline, (node.text or "").strip()) for node in nodes]
        if os.path.isfile(os.path.join(self.addon.path, fallback)):
            return [(fallback, 0, fallback)]
        return []

    def _check_languages(self):
        """Check language folder names, en_gb (under language/ for a skin) and each strings.po."""
        found_en_gb, stray_en_gb = False, None
        skin = getattr(self.addon, "type", None) == "skin"
        for base, folder, rel, folder_path in self._language_folders():
            code = self._check_language_folder(folder, rel)
            if code is None:
                continue
            if code.lower() == "en_gb" and skin and base != "language":
                stray_en_gb = rel
            else:
                found_en_gb |= code.lower() == "en_gb"
            po = os.path.join(folder_path, "strings.po")
            if os.path.isfile(po):
                self._check_po(rel + "/strings.po", po)
        if not found_en_gb and stray_en_gb:
            self._add("addon.xml", 0, "repo.no-en-gb",
                      f"no language/resource.language.en_gb folder; Kodi reads a skin's strings from language/, "
                      f"so the ones in {stray_en_gb} are lost on Kodi 21 and after a skin reload on Kodi 22")
        elif not found_en_gb:
            self._add("addon.xml", 0, "repo.no-en-gb", "no resource.language.en_gb folder with the default strings")

    def _language_folders(self):
        """Yield (base, name, rel path, path) per folder in language/ or resources/language/."""
        for base in ("language", os.path.join("resources", "language")):
            base_path = os.path.join(self.addon.path, base)
            if not os.path.isdir(base_path):
                continue
            for folder in sorted(os.listdir(base_path)):
                path = os.path.join(base_path, folder)
                if os.path.isdir(path):
                    yield base, folder, os.path.join(base, folder).replace("\\", "/"), path

    def _check_language_folder(self, folder, rel):
        """Check a language folder's layout, code and case; its code, or None for a wrong layout."""
        if not folder.startswith("resource.language."):
            self._add(rel, 0, "repo.language-layout", f"{rel} uses the old language folder layout; use resource.language.<code>")
            return None
        code = folder[len("resource.language."):]
        if not LANG_CODE.match(code):
            self._add(rel, 0, "repo.language-code", f"{code} is not a valid language code", code)
        if folder != folder.lower():
            self._add(rel, 0, "repo.language-case",
                      f"{rel} should be {folder.lower()}; Weblate takes both cases for one language "
                      f"and re-creates the old folder", folder)
        return code

    def _check_po(self, rel, path):
        """Check a strings.po is UTF-8, has Kodi's header, no BOM or duplicate ids, and parses."""
        try:
            with open(path, encoding="utf-8") as f:
                contents = f.read()
        except UnicodeDecodeError:
            self._add(rel, 0, "repo.po-encoding", f"{rel} is not saved as UTF-8")
            return
        except OSError:
            return
        first = contents.find('msgctxt "#')
        header = contents[:first] if first != -1 else contents
        if not re.search(r'msgid ""\s+msgstr ""', header):
            self._add(rel, 1, "repo.po-header", f'{rel} is missing the msgid "" / msgstr "" header')
        for number, string_id, first_line in _po_duplicates(contents):
            self._add(rel, number, "repo.po-duplicate-id",
                      f"string id {string_id} is defined twice (first on line {first_line})", string_id)
        if contents.startswith("\ufeff"):
            self._add(rel, 1, "repo.po-bom", f"{rel} starts with a BOM (byte order mark)")
            return
        fault = _po_parse_fault(contents)
        if fault:
            line, reason = fault
            self._add(rel, line, "repo.po-parse", f"{rel}: {reason}", reason)


def _po_duplicates(contents):
    """Yield (line, id, first line) per msgctxt string id already defined on an earlier line."""
    seen = {}
    for number, line in enumerate(contents.splitlines(), 1):
        found = re.match(r'\s*msgctxt\s+"#(\d+)"', line)
        if found and found.group(1) in seen:
            yield number, found.group(1), seen[found.group(1)]
        elif found:
            seen[found.group(1)] = number


def _clean_comments(contents):
    """Clean comments to what kodi-addon-checker hands polib: one # each, empty ones blank."""
    return "".join(
        "# " + line.replace("#", "").lstrip() if line.startswith("#") and line.replace("#", "").strip()
        else "\n" if line.startswith("#") else line
        for line in contents.splitlines(keepends=True))


def _po_parse_fault(contents):
    """Line and reason kodi-addon-checker's polib parse fails with, or None if it parses."""
    cleaned = _clean_comments(contents)
    try:
        pofile(cleaned, encoding="utf-8")
    except Exception as error:
        found = re.search(r"\(line (?P<line>\d+)\)\s*:\s*(?P<detail>[\s\S]+?)\s*$", str(error))
        if found:
            return int(found.group("line")), found.group("detail")
        bare = re.search(r"Syntax error[\s\S]+\(line (?P<line>\d+)\)\s*$", str(error))
        if bare:
            line = int(bare.group("line"))
            return line, _po_syntax_reason(cleaned, line)
        return 0, str(error)
    return None


def _po_syntax_reason(text, number):
    """What breaks the strings.po line a bare syntax error names, from it and the line before."""
    lines = text.splitlines()
    line = lines[number - 1].strip() if 0 < number <= len(lines) else ""
    before = next((prev.strip() for prev in reversed(lines[:number - 1]) if prev.strip()), "")
    word, _, value = line.partition(" ")
    if word.startswith(("msgctxt", "msgid", "msgstr")) and not value.strip().startswith('"'):
        return f"{word} has no quoted value"
    if word.startswith(("msgctxt", "msgid", "msgstr")) or line.startswith('"'):
        what = "quoted text" if line.startswith('"') else word
        return f"{what} cannot follow {before}" if before else f"{what} cannot start the file"
    return f"a line that is not a msgctxt, msgid, msgstr, comment or quoted text: {line}"


def _plain_schema_error(message):
    """The schema error in plain words where its form is known, else as lxml words it."""
    element = re.match(r"Element '([^']+)'", message)
    name = f"<{element.group(1)}>" if element else "An element"
    if re.search(r"The value '\s*' is not accepted", message):
        return f"{name} is empty"
    length = re.search(r"length of '(\d+)'; this exceeds the allowed maximum length of '(\d+)'", message)
    if length:
        return f"{name} is {length.group(1)} characters, over the {length.group(2)} limit"
    return message
