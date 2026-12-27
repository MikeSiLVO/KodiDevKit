"""Navigation and jump-to-definition mixin for InfoProvider."""

from __future__ import annotations

import os
import re
import logging
from lxml import etree as ET

from ..skin.generated import KINDS
from ..utils.validation import find_font_line_in_include, resolve_include_content
from ..utils.xml import PARSER
from ..validation.include import resolve_include_file
from .checker import CheckerMixin

from typing import Any

logger = logging.getLogger(__name__)


def _font_in_include(inc, name):
    """"path:line" of the named font in the include's body, else None."""
    content = resolve_include_content(inc)
    if not content:
        return None
    try:
        root = ET.fromstring(f"<root>{content}</root>", PARSER)
        if any((n.text or "").strip() == name for n in root.findall(".//font/name")):
            return "%s:%s" % (inc.get("file"), find_font_line_in_include(inc, name))
    except Exception:
        if isinstance(content, str) and re.search(rf"<name>\s*{re.escape(name)}\s*</name>", content, re.I):
            return "%s:%s" % (inc.get("file"), int(inc.get("line") or 0))
    return None


# InfoProvider lists this before CheckerMixin, so super() reaches the engine
class NavigationMixin(CheckerMixin):
    """Mixin for jump-to-definition of fonts, includes, colors and labels."""

    addon: Any

    def go_to_tag(self, keyword, folder, kinds=None):
        """The "path:line" to go to for a named definition, label or file, of given types or any."""
        if not self.addon or not keyword:
            return False
        kw = str(keyword).strip()
        # caret lands in a whole `$MAP[Name, ListItem.X]` body; the name is the first arg
        if "," in kw:
            kw = kw.split(",", 1)[0].strip()

        if kinds is not None and "font" not in kinds:
            return self._definition_location(kw, folder, kinds) or False

        if kw.lower().endswith(".xml"):
            path, _ = resolve_include_file(self.addon, folder, kw)
            if path:
                return "%s:1" % path

        if kw.isdigit():
            return self._label_location(kw)

        font_node = next((node for node in self.addon.fonts.get(folder, []) if node.get("name") == kw), None)
        if font_node:
            return self._font_location(font_node, kw, folder)

        if kinds is not None:
            return False

        location = self._definition_location(kw, folder) or self._color_location(kw)
        if not location:
            logger.info("no node with name %s found", kw)
        return location or False

    def _definition_location(self, name, folder, kinds=None):
        """"path:line" of a definition, a script-written one in shortcuts/ if known; else None."""
        generated = self.addon.generated
        nodes = [node for node in self._get_includes_for_folder(folder)
                 if node.get("name") == name and (kinds is None or node.get("type") in kinds)]
        own = [node for node in nodes if not generated.script_of(node.get("file") or "")]
        sources = [source._asdict() for kind in KINDS if kinds is None or kind in kinds
                   if (source := generated.source_of(kind, name))]
        return next(("%s:%s" % (node.get("file"), node.get("line")) for node in own + sources + nodes), None)

    def _color_location(self, name):
        """"path:line" of the named color in a defaults.xml or colors.xml, else None."""
        for node in self.addon.colors:
            if node.get("name") == name and node.get("file", "").endswith(("defaults.xml", "colors.xml")):
                return "%s:%s" % (node.get("file"), node.get("line"))
        return None

    def _label_location(self, label_id):
        """"path:line" of the string with the id in the first PO file that has it, else False."""
        for po_file in self.get_po_files():
            for entry in po_file:
                if entry.msgctxt == "#" + label_id:
                    return "%s:%s" % (po_file.fpath, entry.linenum)
        return False

    def _font_location(self, font_node, name, folder):
        """"path:line" of a font: its own file, else the include defining it, else Font.xml."""
        path = (font_node.get("file") or "").strip()
        if path and os.path.basename(path).lower() not in ("font.xml", "fonts.xml"):
            return "%s:%s" % (path, int(font_node.get("line") or 0))
        for inc in self._get_includes_for_folder(folder):
            found = inc.get("type") == "include" and _font_in_include(inc, name)
            if found:
                return found
        path = font_node.get("file") or os.path.join(self.addon.path, folder, "Font.xml")
        return "%s:%s" % (path, int(font_node.get("line") or 0))

    def _get_includes_for_folder(self, folder):
        """Get the engine's rows plus expression, map, constant and unloaded ones, for jumping."""
        result = super()._get_includes_for_folder(folder)
        if not self.addon or not hasattr(self.addon, "include_map"):
            return result

        expr_source = getattr(self.addon, "expression_source_map", {}).get(folder, {})
        for name, (file_path, line) in expr_source.items():
            result.append({
                "name": name,
                "type": "expression",
                "file": file_path,
                "line": line,
                "content": self.addon.expression_map.get(folder, {}).get(name, ""),
            })

        for name, (node, file_path) in getattr(self.addon, "map_map", {}).get(folder, {}).items():
            result.append({
                "name": name,
                "type": "map",
                "file": file_path,
                "line": getattr(node, "sourceline", 0) or 0,
                "content": node,
            })

        const_source = getattr(self.addon, "constant_source_map", {}).get(folder, {})
        for name, (file_path, line) in const_source.items():
            result.append({
                "name": name,
                "type": "constant",
                "file": file_path,
                "line": line,
                "content": self.addon.constant_map.get(folder, {}).get(name, ""),
            })

        return result + self.addon.unloaded_definitions(folder)
