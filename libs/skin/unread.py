"""Parts of a skin's xml files the targeted Kodi release never reads."""

from __future__ import annotations

import os
import sys
from functools import partial

from ..utils.files import font_xml_path
from ..utils.validation import CallContexts
from ..utils.xml import get_root_from_file, tag_start_line


def _spans(path, root, is_unread):
    """First and last line of each outermost unread element, less a line shared with a read one."""
    nodes = list(root.iter("*"))
    spans = []
    position = last_read = 0
    while position < len(nodes):
        node = nodes[position]
        if not is_unread(node):
            last_read = node.sourceline or 0
            position += 1
            continue
        position += sum(1 for _ in node.iter("*"))
        first = max(tag_start_line(path, node.sourceline or 0), last_read + 1)
        after = tag_start_line(path, nodes[position].sourceline or 0) if position < len(nodes) else sys.maxsize
        spans.append((first, after - 1))
    return spans


class UnreadLines:
    """Lines the version tests in a skin's conditions keep the targeted release from reading."""

    def __init__(self, skin):
        self._skin = skin
        self._files = {path for paths in skin.unloaded_files.values() for path in paths}
        self._files -= {path for paths in skin.include_files.values() for path in paths}
        self._lines = {}
        # file and line of each include definition only unread calls reach
        self._unreached = set()
        self._add_lines()
        while self:
            found = self._find_unreached() - self._unreached
            if not found:
                break
            self._unreached |= found
            self._add_lines()

    def __bool__(self):
        return bool(self._files or self._lines)

    def covers(self, path, line):
        """True when Kodi never reads that line of the file."""
        path = os.path.normpath(path)
        return path in self._files or any(first <= line <= last for first, last in self._lines.get(path, ()))

    def _add_lines(self):
        """Add the lines of each unread include element in the files the release does load."""
        for folder in self._skin.xml_folders:
            paths = [os.path.join(self._skin.path, folder, name) for name in self._skin.window_files.get(folder, [])]
            for path in map(os.path.normpath, filter(None, [*paths, font_xml_path(self._skin.path, folder, None)])):
                root = get_root_from_file(path)
                if root is None or path in self._files:
                    continue
                is_unread = partial(self._is_unread, path, folder)
                if any(map(is_unread, root.iter("include"))):
                    self._lines[path] = _spans(path, root, is_unread)

    def _is_unread(self, path, folder, node):
        """True for a definition only unread calls reach, or a call or file the release skips."""
        if node.tag != "include":
            return False
        if "name" in node.attrib:
            return (path, node.sourceline) in self._unreached
        # a call loads its file before testing the condition
        if "file" in node.attrib and node.getparent().tag.lower() != "includes":
            return False
        condition = node.get("condition")
        return bool(condition) and self._skin.resolver.release_rules_out(condition, folder)

    def _find_unreached(self):
        """Find the include definitions only unread calls name, as (file, line)."""
        unread, read = set(), set()
        written = self._skin.generated.template_words | self._skin.generated.param_values
        for folder in self._skin.xml_folders:
            places = {name: (path, node.sourceline)
                      for name, (node, _params, path) in self._skin.include_map.get(folder, {}).items()}
            named = places.keys() & CallContexts(self._skin, folder).contexts.keys()
            reached = places.keys() & (CallContexts(self._skin, folder, self.covers).contexts.keys() | written)
            unread |= {places[name] for name in named - reached}
            read |= {places[name] for name in reached}
        return unread - read
