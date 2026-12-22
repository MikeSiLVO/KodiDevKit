"""InfoProvider facade class: combines all mixins into a single public API."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from .loader import LoaderMixin
from .tooltips import TooltipMixin
from .navigation import NavigationMixin
from .checker import CheckerMixin
from ..addon.repository import list_path, read_versions, refresh_list
from ..validation.constants import SEVERITY_ERROR

if TYPE_CHECKING:
    from ..kodi.jsonrpc import KodiJsonrpc


class InfoProvider(LoaderMixin, TooltipMixin, NavigationMixin, CheckerMixin):
    """Project-wide facade: loading, hovers, navigation and checks over one addon."""

    def __init__(self):
        self.addon = None
        self.template_root = None
        self.WINDOW_FILENAMES: list = []
        self.WINDOW_NAMES: list = []
        self.WINDOW_IDS: list = []
        self.MODELESS_IDS: set = set()
        self.DIALOG_IDS: set = set()
        self.OBSOLETE_WINDOW_FILES: dict = {}
        self.INFO_NAMES: dict = {}
        self.builtins: list = []
        self.conditions: list = []
        self.template_attribs: dict = {}
        self.template_values: dict = {}
        self.settings: dict = {}
        self.kodi_path: str | None = None
        self.kodi: KodiJsonrpc | None = None

    def get_check_listitems(self, check_type, progress_callback=None):
        """Get the engine's rows, minus muted rows and the include warnings the panel hides."""
        rows = super().get_check_listitems(check_type, progress_callback=progress_callback)
        rows = [r for r in rows if not r.get("muted")]
        if not self.settings.get("hide_include_warnings", True):
            return rows
        return [r for r in rows
                if not (r.get("include_name") and r.get("severity") != SEVERITY_ERROR)]

    def repo_versions(self) -> dict[str, str] | None:
        """Version of each add-on in the release's repo; None if off or, with a notice, no list."""
        if not self.addon or not self.settings.get("repo_import_check"):
            return None
        versions = self.download_versions()
        if versions is None:
            self.addon.add_notice(f"The add-on list for {self.addon.release_label(self.addon.api_version)} could "
                                  f"not be downloaded, so the skin's imports were not checked against it")
        return versions

    def download_versions(self) -> dict[str, str] | None:
        """Download the release's add-on list, daily at most; its versions, None with no list."""
        import sublime

        folder = os.path.join(sublime.cache_path(), "KodiDevKit", "repo")
        refresh_list(folder, self.addon.api_version)
        return read_versions(list_path(folder, self.addon.api_version))


INFOS = InfoProvider()
