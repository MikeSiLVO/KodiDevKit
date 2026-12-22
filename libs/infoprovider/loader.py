"""InfoProvider mixin that loads the bundled Kodi data and opens the addon."""

from __future__ import annotations

import os
import json
import logging
from typing import Any
from lxml import etree as ET

from ..utils.infobool import info_name_sets
from ..utils.xml import PARSER, get_root_from_file
from ..addon.addon import Addon
from ..addon.repository import list_path, read_versions, refresh_list
from ..kodi.jsonrpc import kodi
from .checker import template_maps

logger = logging.getLogger(__name__)


class LoaderMixin:
    """Mixin that loads a Kodi release's bundled data and opens the addon."""

    addon: Any
    template_root: Any
    WINDOW_FILENAMES: list
    WINDOW_NAMES: list
    WINDOW_IDS: list
    MODELESS_IDS: set
    DIALOG_IDS: set
    OBSOLETE_WINDOW_FILES: dict
    INFO_NAMES: dict
    builtins: list
    conditions: list
    template_attribs: dict
    template_values: dict
    settings: dict
    kodi_path: str | None
    _fatal_xml_error: str | None

    def load_data(self, kodi_version="omega"):
        """Load a Kodi version's controls, builtins, conditions, window maps and info names."""
        try:
            import sublime

            controls = sublime.load_resource(
                f"Packages/KodiDevKit/data/{kodi_version}/controls.xml"
            )
            self.template_root = ET.fromstring(controls.encode("utf-8"), PARSER)

            data = sublime.load_resource(
                f"Packages/KodiDevKit/data/{kodi_version}/data.xml"
            )
            root = ET.fromstring(data.encode("utf-8"), PARSER)

            WINDOW_MAP = json.loads(
                sublime.load_resource(
                    f"Packages/KodiDevKit/data/{kodi_version}/windows.json"
                )
            )
            OBSOLETE = json.loads(
                sublime.load_resource(f"Packages/KodiDevKit/data/{kodi_version}/obsolete_windows.json")
            )
            INFO_NAMES = json.loads(
                sublime.load_resource(f"Packages/KodiDevKit/data/{kodi_version}/infonames.json")
            )

        except (ImportError, OSError):
            path = os.path.normpath(os.path.abspath(__file__))
            folder = os.path.split(path)[0]

            self.template_root = get_root_from_file(
                os.path.join(folder, "..", "..", "data", kodi_version, "controls.xml")
            )
            root = get_root_from_file(
                os.path.join(folder, "..", "..", "data", kodi_version, "data.xml")
            )
            with open(
                os.path.join(folder, "..", "..", "data", kodi_version, "windows.json"), "r"
            ) as f:
                WINDOW_MAP = json.load(f)
            with open(os.path.join(folder, "..", "..", "data", kodi_version, "obsolete_windows.json"),
                      encoding="utf-8") as f:
                OBSOLETE = json.load(f)
            with open(os.path.join(folder, "..", "..", "data", kodi_version, "infonames.json"),
                      encoding="utf-8") as f:
                INFO_NAMES = json.load(f)

        if root is None:
            raise ValueError(f"Failed to load data.xml for Kodi version {kodi_version}")
        if self.template_root is None:
            raise ValueError(f"Failed to load controls.xml for Kodi version {kodi_version}")

        self.WINDOW_FILENAMES = [item[2] for item in WINDOW_MAP]
        self.WINDOW_NAMES = [item[0] for item in WINDOW_MAP]
        self.WINDOW_IDS = [str(item[1]) for item in WINDOW_MAP]
        self.MODELESS_IDS = {str(item[1]) for item in WINDOW_MAP if item[3] == "modeless"}
        self.DIALOG_IDS = {str(item[1]) for item in WINDOW_MAP if item[3] != "window"}
        self.OBSOLETE_WINDOW_FILES = OBSOLETE
        self.INFO_NAMES = info_name_sets(INFO_NAMES)

        builtins_elem = root.find("builtins")
        self.builtins = [
            [i.find("code").text, i.find("help").text] for i in builtins_elem
        ] if builtins_elem is not None else []

        conditions_elem = root.find("conditions")
        self.conditions = [
            [i.find("code").text, i.find("help").text] for i in conditions_elem
        ] if conditions_elem is not None else []

        self.template_attribs, self.template_values = template_maps(self.template_root)

    def init_addon(self, path):
        """Open the addon at the path and parse every window file, stopping at broken XML."""
        self.addon = None
        self._fatal_xml_error = None
        addon_xml = os.path.join(path, "addon.xml")
        if not os.path.exists(addon_xml):
            return

        logger.info("Kodi project detected: %s", addon_xml)
        self.addon = Addon.by_project(path, self.settings)

        try:
            self.load_data(self.addon.api_version)
        except Exception as e:
            logger.warning("Failed to load control schema: %s", e)

        try:
            kodi.load_settings(self.settings, force=True)
            kodi.update_labels()
        except Exception as e:
            logger.warning("Failed to load Kodi core labels: %s", e)

        for xml_path in self.addon.get_xml_files():
            if get_root_from_file(xml_path) is None:
                logger.error("Unparseable file: %s", os.path.basename(xml_path))
                self._fatal_xml_error = xml_path
                return

    def load_settings(self, settings):
        """Take the plugin settings and the Kodi path they name."""
        self.settings = settings
        self.kodi_path = settings.get("kodi_path")
        logger.info("kodi path: %s", self.kodi_path)

    def download_versions(self) -> dict[str, str] | None:
        """Download the release's add-on list, daily at most; its versions, None with no list."""
        import sublime

        folder = os.path.join(sublime.cache_path(), "KodiDevKit", "repo")
        refresh_list(folder, self.addon.api_version)
        return read_versions(list_path(folder, self.addon.api_version))

