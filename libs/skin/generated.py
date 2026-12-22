"""Include files that add-ons a skin imports write for it when Kodi runs, and what they define."""

from __future__ import annotations

import json
import os
import re
from itertools import product
from typing import Any, Iterator, NamedTuple, Optional

from ..utils.validation import (
    SKINSHORTCUTS_3_SINCE_RELEASE,
    skinshortcuts_files,
    skinshortcuts_mismatch,
    skinshortcuts_templates,
    skinshortcuts_words,
)
from ..utils.xml import get_root_from_file

SKINSHORTCUTS = "script.skinshortcuts"
SKINVARIABLES = "script.skinvariables"
SHORTCUTS_INCLUDES = "script-skinshortcuts-includes.xml"
KINDS = ("include", "variable", "expression", "constant")

VARIABLES_SOURCE = re.compile(r"(skinvariables(?:-.+)?)\.(xml|json)")
GENERATOR_SOURCE = re.compile(r"skinvariables-generator(?:-.+)?\.json")
# suffix skinvariables gives a name per kind of list item
ITEM_SUFFIXES = {"listitem": "", "listitemabsolute": "_LIA", "listitemnowrap": "_LIN", "listitemposition": "_LIP"}
DEFINITION = re.compile(r"<(include|variable|expression|constant)\s+name=\\?\"([^\"\\]+)")
PLACEHOLDER = re.compile(r"\{[^}]*\}|\$[A-Za-z]+\[[^\]]*\]")


class Source(NamedTuple):
    """Place in shortcuts/ a written name comes from, with its element unless that is plain text."""

    file: str
    line: int
    content: Any = None


class Generated:
    """What script.skinshortcuts and script.skinvariables write for a skin that imports them."""

    def __init__(self, addon: Any):
        self.addon = addon
        # words of the generator templates, which name the skin's includes and variables in any form
        self.template_words: set[str] = set()
        # words of shortcuts files and generator templates, any of which a call may pass as a param
        self.param_values: set[str] = set()
        self._files: list[tuple[re.Pattern[str], str]] = []
        self._names: dict[str, dict[str, Optional[Source]]] = {kind: {} for kind in KINDS}
        self._patterns: dict[str, list[tuple[re.Pattern[str], Optional[Source]]]] = {kind: [] for kind in KINDS}
        imported = {node.get("addon") for node in addon.root.findall("requires/import")}
        if SKINSHORTCUTS in imported:
            self._add_file(re.escape(SHORTCUTS_INCLUDES), SKINSHORTCUTS)
            self._add_skinshortcuts()
        if SKINVARIABLES in imported:
            self._add_skinvariables()

    def script_of(self, path: str) -> Optional[str]:
        """Add-on that writes the file, going by its name; None when no imported one does."""
        name = os.path.basename(path)
        return next((script for pattern, script in self._files if pattern.fullmatch(name)), None)

    def defines(self, kind: str, name: str) -> bool:
        """True when a file an imported add-on writes defines the name, built here or not."""
        return name in self._names[kind] or any(pattern.fullmatch(name) for pattern, _ in self._patterns[kind])

    def source_of(self, kind: str, name: str) -> Optional[Source]:
        """Place in shortcuts/ a written name comes from; None when its line is not known."""
        return self._names[kind].get(name) or next(
            (source for pattern, source in self._patterns[kind] if source and pattern.fullmatch(name)), None)

    def _add_file(self, pattern: str, script: str) -> None:
        """Add a file the add-on writes, by a pattern of its name."""
        self._files.append((re.compile(pattern), script))

    def _add_name(self, kind: str, written: str, source: Source) -> None:
        """Add a name as a template writes it, skipping one made only of placeholders."""
        if PLACEHOLDER.sub("", written).strip():
            self._patterns[kind].append((re.compile(_wildcard(written.strip())), source))

    def _add_skinshortcuts(self) -> None:
        """Add the names Skin Shortcuts writes, and the shortcuts files' words a call may pass."""
        for path in skinshortcuts_files(self.addon.path):
            self.param_values |= skinshortcuts_words(path)
        for path in skinshortcuts_templates(self.addon):
            root = get_root_from_file(path)
            for node in root.iter("variable") if root is not None else ():
                self._add_name("variable", node.get("output") or node.get("name") or "",
                               Source(path, node.sourceline, node))
        if not self.addon.targets_release(SKINSHORTCUTS_3_SINCE_RELEASE) or skinshortcuts_mismatch(self.addon):
            # version 2 takes the names from the buildxml call and from what the user adds
            self._patterns["include"].append((re.compile(r"skinshortcuts(-.*)?"), None))
            return
        folder = os.path.join(self.addon.path, "shortcuts")
        menus, templates = os.path.join(folder, "menus.xml"), os.path.join(folder, "templates.xml")
        includes = self._names["include"]
        # a custom widget's include is named after the menu item the user gave it
        self._patterns["include"].append((re.compile(r"skinshortcuts-.+-customwidget.*"), None))
        for menu, source in _named(menus, "menu", "name").items():
            includes.update(dict.fromkeys((f"skinshortcuts-{menu}", f"skinshortcuts-{menu}-submenu"), source))
        for name, source in {**_named(templates, "submenu", "include"), **_named(menus, "submenu", "name")}.items():
            includes[f"skinshortcuts-{name}"] = source
        for path in ("template/output", "template"):
            for name, source in _named(templates, path, "include").items():
                includes[f"skinshortcuts-template-{name}"] = source
        self._add_shortcut_views(os.path.join(folder, "views.xml"))

    def _add_shortcut_views(self, path: str) -> None:
        """Add the expressions Skin Shortcuts writes per view and content of views.xml."""
        views = get_root_from_file(path)
        prefix = "ShortcutView_" if views is None else views.get("prefix") or "ShortcutView_"
        expressions = self._names["expression"]
        for view, source in _named(path, "view", "id").items():
            expressions.update(dict.fromkeys((f"{prefix}{view}", f"{prefix}{view}_Include"), source))
        for content, source in _named(path, "rules/content", "name").items():
            clean = re.sub(r"[^a-zA-Z0-9_]", "_", content)
            clean = clean[0].upper() + clean[1:]
            expressions.update(dict.fromkeys(
                (f"{prefix}{clean}_HasPluginOverride", f"{prefix}{clean}_IsGenericPlugin"), source))

    def _add_skinvariables(self) -> None:
        """Add the files script.skinvariables writes, with the names its source files give."""
        self._patterns["include"].append((re.compile(r"skinvariables-.*"), None))
        self._add_file(r"script-skinvariables-.*generated\.xml", SKINVARIABLES)
        folder = os.path.join(self.addon.path, "shortcuts")
        for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
            path = os.path.join(folder, name)
            source = VARIABLES_SOURCE.fullmatch(name)
            if name == "skinviewtypes.json":
                self._add_file(r"script-skinviewtypes-includes\.xml", SKINVARIABLES)
                self._add_viewtypes(_load_json(path))
            elif name == "skinvariables-skinusers.xmltemplate":
                self._add_file(r"script-skinvariables-skinusers\.xml", SKINVARIABLES)
            elif GENERATOR_SOURCE.fullmatch(name):
                self._add_generator(_load_json(path), folder)
            elif source:
                self._add_definitions(path, source.group(1), source.group(2))

    def _add_definitions(self, path: str, stem: str, extension: str) -> None:
        """Add the file built from a skinvariables source, with its names, if it defines any."""
        entries = list(_xml_entries(path) if extension == "xml" else _json_entries(_load_json(path)))
        if entries:
            self._add_file(re.escape(f"script-{stem}-includes.xml"), SKINVARIABLES)
        for kind, names, source in entries:
            self._names[kind].update(dict.fromkeys(names, source))

    def _add_viewtypes(self, meta: Any) -> None:
        """Add the expressions script.skinvariables writes per view of skinviewtypes.json."""
        if isinstance(meta, dict):
            prefix = meta.get("prefix", "Exp_View")
            for view in meta.get("viewtypes") or ():
                self._names["expression"].update(dict.fromkeys((f"{prefix}_{view}", f"{prefix}_{view}_Include")))

    def _add_generator(self, meta: Any, folder: str) -> None:
        """Add a generator's output file, with the names and words of the templates it may read."""
        if not isinstance(meta, dict) or not isinstance(meta.get("output"), str):
            return
        stem, extension = os.path.splitext(meta["output"])
        # one file per skin user, and one per Kodi profile behind it
        self._add_file(_wildcard(stem) + r"(-kodiprofile-\w+)?" + re.escape(extension), SKINVARIABLES)
        for path, _folders, files in os.walk(folder):
            for file in (os.path.join(path, name) for name in files if path != folder):
                with open(file, encoding="utf-8", errors="replace") as f:
                    text = f.read()
                words = re.findall(r"[\w.-]+", text)
                self.template_words.update(words)
                self.param_values.update(words)
                for found in DEFINITION.finditer(text):
                    line = text.count("\n", 0, found.start()) + 1
                    self._add_name(found.group(1), found.group(2), Source(file, line))


def _named(file: str, path: str, attribute: str) -> dict[str, Source]:
    """Non-blank names a shortcuts file gives, each with its first place; empty when unreadable."""
    root = get_root_from_file(file)
    named: dict[str, Source] = {}
    for node in root.findall(path) if root is not None else ():
        named.setdefault((node.get(attribute) or "").strip(), Source(file, node.sourceline, node))
    named.pop("", None)
    return named


def _wildcard(text: str) -> str:
    """Pattern of a text whose placeholders can hold anything."""
    return ".*".join(re.escape(part) for part in PLACEHOLDER.split(text))


def _load_json(path: str) -> Any:
    """Load the JSON file, None when it cannot be read."""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _xml_entries(path: str) -> Iterator[tuple[str, set[str], Source]]:
    """Yield the kind, built names and place of each definition in a skinvariables XML file."""
    root = get_root_from_file(path)
    for node in root if root is not None else ():
        if node.tag in ("variable", "expression") and node.get("name"):
            containers = [number for part in (node.get("containers") or "").split(",") if part.strip()
                          for number in _container_range(part)]
            types = (node.get("types") or "listitem").split(",")
            names = _built_names({**node.attrib, "containers": containers, "types": types,
                                  "listitems": {"start": node.get("start"), "end": node.get("end")}})
            yield node.tag, names, Source(path, node.sourceline, node)


def _json_entries(meta: Any) -> Iterator[tuple[str, set[str], None]]:
    """Yield the kind and built names of each definition in a skinvariables JSON list, no place."""
    for entry in meta if isinstance(meta, list) else ():
        if isinstance(entry, dict) and entry.get("name") and (entry.get("values") or entry.get("expression")):
            yield "variable" if entry.get("values") else "expression", _built_names(entry), None


def _container_range(text: str) -> range:
    """Container ids of one part of a containers list, such as 50 or 50...59."""
    ends = [int(number) for number in re.findall(r"\d+", text)] or [0]
    return range(ends[0], ends[-1] + 1)


def _built_names(entry: dict) -> set[str]:
    """Every name script.skinvariables builds from one definition."""
    of_containers = ["", *(f"_C{container}" for container in entry.get("containers") or [])]
    if str(entry.get("null_id")).lower() == "true":
        of_containers.append("_Container")
    listed = entry.get("listitems") or {}
    start, end = (int(listed[key]) if re.fullmatch(r"-?\d+", str(listed.get(key))) else 0 for key in ("start", "end"))
    items = range(start, end + 1) if end else ()
    bases = [entry["name"] + ITEM_SUFFIXES.get(kind.strip(), "") for kind in entry.get("types") or ["listitem"]]
    names = {"".join(parts) for parts in product(bases, of_containers, ["", *(f"_{item}" for item in items)])}
    return names | ({f"{base}_Parent" for base in bases} if entry.get("parent") else set())
