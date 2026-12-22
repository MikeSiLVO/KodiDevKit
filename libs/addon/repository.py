"""Add-on lists of the Kodi repo: download a release's list, read and compare its versions."""

from __future__ import annotations

import gzip
import logging
import os
import re
import shutil
import time
import zlib
from typing import Optional
from urllib.request import urlopen

from lxml import etree as ET

from ..utils.xml import PARSER

logger = logging.getLogger(__name__)

MIRROR = "https://mirrors.kodi.tv/addons/{}/addons.xml.gz"
MAX_AGE = 24 * 60 * 60
VERSION_PART = re.compile(r"\d+|\D")


def version_key(version: str) -> tuple:
    """Sort key of an add-on version; ~ sorts lowest, which puts 2.0~beta below 2.0."""
    epoch, _, rest = version.lower().rpartition(":")
    upstream, _, revision = rest.partition("-")
    return int(epoch) if epoch.isdigit() else 0, _parts(upstream or "0.0.0"), _parts(revision)


def _parts(text: str) -> list[tuple[int, int]]:
    """Comparable parts of a version, lowest first: ~, the end, a number, any other character."""
    found = [(0, 0) if part == "~" else (2, int(part)) if part.isdigit() else (3, ord(part))
             for part in VERSION_PART.findall(text)]
    return [*found, (1, 0)]


def list_path(folder: str, release: str) -> str:
    """Path a release's add-on list has in the folder."""
    return os.path.join(folder, f"{release}.xml.gz")


def read_versions(path: str) -> Optional[dict[str, str]]:
    """Read the highest version of each add-on in a list; None when it is missing or damaged."""
    versions: dict[str, str] = {}
    try:
        with gzip.open(path, "rb") as stream:
            tree = ET.parse(stream, parser=PARSER)
    except (OSError, EOFError, zlib.error, ET.XMLSyntaxError):
        return None
    for node in tree.iter("addon"):
        addon_id, version = node.get("id") or "", node.get("version") or ""
        if version_key(version) >= version_key(versions.get(addon_id, "")):
            versions[addon_id] = version
    return versions


def refresh_list(folder: str, release: str, timeout: float = 15) -> None:
    """Refresh the release's list if missing or a day old; a failed download keeps the old one."""
    path = list_path(folder, release)
    if os.path.isfile(path) and time.time() - os.path.getmtime(path) < MAX_AGE:
        return
    part = path + ".part"
    try:
        os.makedirs(folder, exist_ok=True)
        with urlopen(MIRROR.format(release), timeout=timeout) as response, open(part, "wb") as f:
            shutil.copyfileobj(response, f)
        if read_versions(part) is None:
            raise OSError("the download is damaged")
        os.replace(part, path)
    except OSError as e:
        logger.warning("Could not download the %s add-on list: %s", release, e)
