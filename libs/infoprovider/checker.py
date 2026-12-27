"""InfoProvider mixin that runs the validators and the per-file checks."""

from __future__ import annotations

import os
import copy
import logging
from ..utils.xml import (get_root_from_file, parse_error_issue, tag_start_line, tolerated_xml_errors,
                         tree_needs_expansion)
from ..utils.expressions import (
    contains_dynamic_expression,
    extract_number_value,
    extract_variable_name,
    flatten_expressions,
    is_dynamic_expression,
    is_number,
)
from ..utils.files import font_xml_path
from ..utils.validation import create_issue, deduplicate_issues, merge_include_issues
from ..addon.translations import get_po_file
from ..skin.generated import SKINVARIABLES
from ..infonames import from_tree
from ..utils.infobool import info_name_sets, is_known_info, static_value
from ..utils.colors import is_kodi_hex
from ..validation.font import ValidationFont
from ..validation.image import ValidationImage
from ..validation.ids import ValidationIds
from ..validation.label import ValidationLabel
from ..validation.include import ValidationInclude
from ..validation.variable import ValidationVariable
from ..validation.skinmap import ValidationMap
from ..validation.filecheck import ValidationFileCheck
from ..validation.repo import ValidationRepo
from ..validation.include import check_include_file_ref
from ..validation.suppress import scan, skin_paths, stamp
from ..validation.interpreter import STRUCTURAL_TAGS, XmlInterpreter
from ..validation.urls import UrlValues, value_sources
from ..validation.hierarchy import ALL_LAYOUT_TAGS
from ..validation.constants import (
    BRACKET_TAGS,
    LITERAL_TAGS,
    INCLUDE_DEFINITION_TAGS,
    NOOP_TAGS,
    is_read_once_copy,
    attribute_bool_problem,
    bracket_problem,
    enum_fault,
    enum_problem,
    viewtype_problem,
    ALLOWED_MULTI,
    ALLOWED_VALUES,
    SEVERITY_ERROR,
    SEVERITY_WARNING,
)

from typing import Any

logger = logging.getLogger(__name__)

# rules about the file itself, which hold even where Kodi never reads it
FILE_RULES = ("files.", "repo.", "xml.parse-error")

# every hover re-enters get_po_files; keyed by mtime so a refreshed snapshot reloads
_CORE_PO_CACHE: dict = {}


def _core_po(path):
    """Parsed Kodi-core strings.po at the path, reusing the last parse."""
    try:
        stamp = os.path.getmtime(path)
    except OSError:
        stamp = None
    cached = _CORE_PO_CACHE.get(path)
    if cached and cached[0] == stamp:
        return cached[1]
    po = get_po_file(path)
    if po is not None:
        po.language = "resource.language.en_gb"  # type: ignore[attr-defined]
        _CORE_PO_CACHE[path] = (stamp, po)
    return po


class CheckerMixin:
    """Mixin running every check, the validators and the per-file ones."""

    addon: Any
    template_attribs: dict
    template_values: dict
    settings: dict
    WINDOW_IDS: list
    WINDOW_NAMES: list
    WINDOW_FILENAMES: list
    OBSOLETE_WINDOW_FILES: dict
    INFO_NAMES: dict
    MODELESS_IDS: set
    DIALOG_IDS: set
    _variable_cache: dict
    info_source: str = "snapshot"

    def known_info_names(self) -> dict:
        """Get kodi_path's info names, else the bundled ones; records which and notes a bad read."""
        kodi_path = (self.settings.get("kodi_path") or "").strip() if self.settings else ""
        try:
            found = from_tree(kodi_path) if kodi_path else None
        except (OSError, ValueError) as e:
            if self.addon:
                # OSError text holds the path; notices reach public comments
                reason = e.strerror if isinstance(e, OSError) else e
                self.addon.add_notice(f"Info names in the kodi_path source could not be read ({reason}), "
                                      f"so the bundled list is used")
            found = None
        self.info_source = "snapshot" if found is None else "checkout"
        return self.INFO_NAMES if found is None else info_name_sets(found)

    def get_po_files(self) -> list:
        """Get the skin's PO files plus Kodi-core strings.po from kodi_path or the snapshot."""
        from ..coredata import kodi_strings_po

        po_files = []
        seen = set()

        def _add(po):
            if po is None or id(po) in seen:
                return
            seen.add(id(po))
            po_files.append(po)

        if self.addon and hasattr(self.addon, "po_files"):
            for po in self.addon.po_files:
                _add(po)

        kodi_path = (self.settings.get("kodi_path") or "").strip() if self.settings else ""
        core_po_path = kodi_strings_po(self.addon, kodi_path or None)
        if core_po_path:
            try:
                _add(_core_po(core_po_path))
            except Exception as e:
                logger.warning("Failed to load Kodi-core strings.po (%s): %s", core_po_path, e)

        return po_files

    def get_color_labels(self) -> set:
        """Get the color names the skin defines, empty without an addon."""
        if self.addon and hasattr(self.addon, "color_labels"):
            return self.addon.color_labels
        return set()

    def _get_includes_for_folder(self, folder: str) -> list:
        """Get the folder's include, variable and default maps as one list of rows."""
        if not self.addon:
            return []

        if not hasattr(self.addon, "include_map"):
            return []

        from ..skin.include import SkinInclude

        result = []
        for name, (node, params, file_path) in self.addon.include_map.get(folder, {}).items():
            definition = node.find("definition")
            include_body = definition if definition is not None else node
            inc = SkinInclude(node=include_body, file=file_path)
            result.append({
                "name": name, "type": "include",
                "file": inc.file, "line": inc.line,
                "content": inc.content, "node": inc.node,
                "params": params,
            })

        for name, (node, file_path) in self.addon.variable_map.get(folder, {}).items():
            inc = SkinInclude(node=node, file=file_path)
            result.append({
                "name": name, "type": "variable",
                "file": inc.file, "line": inc.line,
                "content": inc.content, "node": inc.node,
            })

        for control_type, (node, file_path) in self.addon.default_map.get(folder, {}).items():
            inc = SkinInclude(node=node, file=file_path)
            result.append({
                "name": control_type, "type": "default",
                "file": inc.file, "line": inc.line,
                "content": inc.content, "node": inc.node,
            })

        return result

    def resolve_xml(self, root, *, folder=None):
        """Resolve a copy of the tree; the input itself if no skin or xml folder, or on failure."""
        from ..skin.skin import Skin

        sk = self.addon
        if not isinstance(sk, Skin):
            return root
        if not folder and sk.xml_folders:
            folder = sk.xml_folders[0]
        if not folder:
            return root

        try:
            # resolve() mutates in place
            resolved_root = copy.deepcopy(root)
            sk.resolver.resolve(resolved_root, folder)
            return resolved_root
        except Exception:
            return root

    def get_check_listitems(self, check_type, progress_callback=None):
        """Get the rows of the named check, or one row saying the check type is unknown."""
        checks = {
            "general": self.check_values,
            "file": self.check_values,
            "variable": self.check_variables,
            "map": self.check_maps,
            "include": self.check_includes,
            "font": self.check_fonts,
            "label": self.check_labels,
            "id": self.check_ids,
            "image": self.check_images,
            "filecheck": self.check_file_integrity,
            "repo": self.check_repo,
        }
        fn = checks.get(check_type)
        if not fn:
            logger.info("[checks] handler missing type=%s", check_type)
            return [{"message": "Unknown check type", "file": "", "line": 0,
                     "rule": "kdk.unknown-check-type", "subject": check_type}]
        return fn(progress_callback=progress_callback) or []

    def get_suppressions(self):
        """Get the skin's `kdk-ignore` directives, rescanned once any of its xml files changes."""
        paths = skin_paths(self.addon)
        files = stamp(paths)
        cached = getattr(self, "_suppressions", None)
        if cached is None or cached[0] != files:
            cached = self._suppressions = (files, scan(paths))
        return cached[1]

    def get_value_sources(self):
        """Get what the skin stores in properties and skin strings, rescanned on a file change."""
        paths = skin_paths(self.addon)
        files = stamp(paths)
        cached = getattr(self, "_value_sources", None)
        if cached is None or cached[0] != files:
            cached = self._value_sources = (files, value_sources(paths))
        return cached[1]

    def _variable_values(self, folder):
        """Each variable's <value> texts by name, rebuilt for a new map."""
        variables = getattr(self.addon, "variable_map", {}).get(folder, {})
        cache = vars(self).setdefault("_variable_cache", {})
        if folder not in cache or cache[folder][0] is not variables:
            table = {name: [value.text or "" for value in entry[0].findall("value")]
                     for name, entry in variables.items()}
            cache[folder] = (variables, table)
        return cache[folder][1]

    def _left_out(self, path, line, rule):
        """True for a skinvariables or resource file row, or an unread line's, file rules aside."""
        if self.addon.generated.script_of(path) == SKINVARIABLES or path in getattr(self.addon, "resource_files", ()):
            return True
        return (self._can_resolve() and self.addon.unread.covers(path, line)
                and not rule.startswith(FILE_RULES))

    def _reported(self, category, issues):
        """Drop skinvariables, resource and unread rows, move rows to a tag's start, mark mutes."""
        kept = []
        for issue in issues:
            path, line = issue.get("file") or "", issue.get("line") or 0
            first = tag_start_line(path, line) if line and path.lower().endswith(".xml") else line
            if not self._left_out(path, first, issue["rule"]):
                kept.append({**issue, "line": first} if first != line else issue)
        issues = kept
        if not self.addon or not issues:
            return issues
        return self.get_suppressions().mark(category, issues)

    def get_validation_index(self, progress_callback=None):
        """Get the cached validation index, building it on first access."""
        if not self.addon:
            return None

        # test mocks may lack the index
        if not hasattr(self.addon, 'validation_index'):
            return None
        if not hasattr(self.addon, 'index_builder'):
            return None

        if self.addon.validation_index is None:
            self.addon.validation_index = self.addon.index_builder.build_validation_index(progress_callback=progress_callback)

        return self.addon.validation_index

    def check_variables(self, progress_callback=None):
        """Check a skin's variables for undefined, unused or shadowed ones; add-ons define none."""
        if not self._can_resolve():
            return []

        checker = ValidationVariable(self.addon)
        return self._reported("Variables", checker.check(progress_callback=progress_callback))

    def check_maps(self, progress_callback=None):
        """Check a skin's maps for malformed, undefined or unused ones; add-ons define none."""
        if not self._can_resolve():
            return []

        checker = ValidationMap(self.addon)
        return self._reported("Maps", checker.check(progress_callback=progress_callback))

    def check_includes(self, progress_callback=None):
        """Check a skin's includes for undefined, unused, shadowed ones, a miscased Includes.xml."""
        if not self._can_resolve():
            return []

        checker = ValidationInclude(self.addon)
        return self._reported("Includes", checker.check(progress_callback=progress_callback))

    def check_fonts(self, progress_callback=None):
        """Check the skin's fonts, their files and fontsets, and where they are used."""
        if not self.addon:
            return []

        index = self.get_validation_index(progress_callback=progress_callback)
        checker = ValidationFont(self.addon, resolve_include_fn=self.resolve_xml,
                                 validation_index=index)
        return self._reported("Fonts", checker.check(progress_callback=progress_callback))

    def check_ids(self, progress_callback=None):
        """Check the skin's id references, window names and custom windows."""
        if not self.addon:
            return []

        index = self.get_validation_index(progress_callback=progress_callback)
        checker = ValidationIds(self.addon, self.WINDOW_IDS, self.WINDOW_NAMES, validation_index=index,
                                window_filenames=self.WINDOW_FILENAMES, modeless_ids=self.MODELESS_IDS,
                                dialog_ids=self.DIALOG_IDS)
        return self._reported("IDs", checker.check(progress_callback=progress_callback))

    def check_labels(self, progress_callback=None):
        """Check the skin's labels for bad ids, broken strings and untranslated text."""
        if not self.addon:
            return []

        index = self.get_validation_index(progress_callback=progress_callback)
        checker = ValidationLabel(self.addon, self.get_po_files, validation_index=index,
                                  info_names=self.known_info_names())
        return self._reported("Labels", checker.check(progress_callback=progress_callback))

    def check_repo(self, progress_callback=None):
        """Check addon.xml, artwork, language files and file types against the Kodi repo rules."""
        if not self.addon:
            return []

        checker = ValidationRepo(self.addon, self.repo_versions())
        return self._reported("Kodi Repo", checker.check(progress_callback=progress_callback))

    def repo_versions(self) -> dict[str, str] | None:
        """Version of each add-on in the release's repo; None here, a front end supplies it."""
        return None

    def check_file_integrity(self, progress_callback=None):
        """Check the skin's files for BOMs, line endings, 16-bit PNGs, broken strings, bad types."""
        if not self.addon:
            return []

        checker = ValidationFileCheck(self.addon)
        return self._reported("File Integrity", checker.check(progress_callback=progress_callback))

    def check_images(self, progress_callback=None):
        """Check the skin's bundles and images for missing, miscased or misplaced files."""
        if not self.addon:
            return []

        index = self.get_validation_index(progress_callback=progress_callback)
        checker = ValidationImage(self.addon, validation_index=index, window_filenames=self.WINDOW_FILENAMES)
        return self._reported("Images", checker.check(progress_callback=progress_callback))

    def check_values(self, progress_callback=None):
        """Check window files and a skin's Font.xml as check_file does, merging per-call rows."""
        if not self.addon:
            return []

        listitems = []
        # Kodi never loads a Font.xml from a script add-on
        folders = self.addon.xml_folders if self.addon.type == "skin" else []
        fonts = [font_xml_path(self.addon.path, folder, None) for folder in folders]
        xml_files = [*self.addon.get_xml_files(), *filter(None, fonts)]
        total_files = len(xml_files)

        if progress_callback:
            progress_callback(f"Validating {total_files} XML files...")

        for index, (path, issues) in enumerate(zip(xml_files, self._issues_by_file(xml_files)), 1):
            if progress_callback:
                progress_callback(f"Validated {os.path.basename(path)} ({index}/{total_files})...")
            listitems.extend(issues or [])

        listitems = self._reported("XML Validation", deduplicate_issues(merge_include_issues(listitems)))
        listitems += self.get_suppressions().faults_in()

        if progress_callback:
            progress_callback(f"Complete: {len(listitems)} XML validation issues found")

        return listitems

    def _issues_by_file(self, paths):
        """Yield the issues of each file in order, None for an excluded one."""
        for path in paths:
            yield self._file_issues(path)

    def _can_resolve(self) -> bool:
        """Whether the addon is a Skin carrying a resolver."""
        from ..skin.skin import Skin
        return isinstance(self.addon, Skin) and hasattr(self.addon, "resolver")

    def _check_file_resolved(self, root, path: str, folder: str) -> list[dict]:
        """Check the expanded tree with XmlInterpreter, include definitions left as written."""
        from ..skin.skin import Skin

        sk = self.addon
        if not isinstance(sk, Skin):
            return []

        defaults = sk.default_map.get(folder, {})
        if tree_needs_expansion(root) or any(c.get("type") in defaults for c in root.iter("control")):
            try:
                walk_root = copy.deepcopy(root)
                # the walk reads no definition body; windows check those in context
                parts = [c for c in walk_root if c.tag != "include"] if root.tag == "includes" else [walk_root]
                for part in parts:
                    sk.resolver.resolve(part, folder, source_file=path)
            except Exception:
                logger.debug("Resolution failed for %s, skipping resolved pass", path, exc_info=True)
                return []
        else:
            walk_root = root

        interpreter = XmlInterpreter(
            template_attribs=self.template_attribs,
            template_values=self.template_values,
            file_path=path,
            color_labels=self.get_color_labels(),
            theme_colors=self.addon.theme_colors if self.addon else frozenset(),
            generated=sk.generated,
            constants=set(self.addon.get_constants(folder)) if self.addon else set(),
            info_names=self.known_info_names(),
            expressions=self._expression_sources(folder),
            settled_defaults=sk.settled_default_tags(folder),
            urls=UrlValues(self.get_value_sources(), self._variable_values(folder)),
        )
        issues = interpreter.interpret(walk_root)

        for item in issues:
            item.setdefault("file", path)
            item["filename"] = os.path.basename(item["file"])

        return issues

    def _expression_sources(self, folder):
        """Each expression's flattened condition, file and line, rebuilt for a new map."""
        expressions = getattr(self.addon, "expression_map", {}).get(folder, {})
        cache = vars(self).setdefault("_expression_cache", {})
        if folder in cache and cache[folder][0] is expressions:
            return cache[folder][1]
        sources = getattr(self.addon, "expression_source_map", {}).get(folder, {})
        table = {name: (flatten_expressions(text, expressions)[0], *sources[name])
                 for name, text in expressions.items() if name in sources}
        cache[folder] = (expressions, table)
        return table

    def _obsolete_window_issue(self, path, folder):
        """Issue for a window file this Kodi release never loads, unless the skin includes it."""
        name = os.path.basename(path)
        if name not in self.OBSOLETE_WINDOW_FILES:
            return None
        if os.path.normpath(path) in getattr(self.addon, "include_files", {}).get(folder, []):
            return None
        successor = self.OBSOLETE_WINDOW_FILES[name]
        message = f"{name} is not a window file in this Kodi release"
        if successor:
            message += f"; {successor} serves that window"
        return {"message": message, "file": path, "line": 1, "severity": SEVERITY_ERROR,
                "rule": "xml.obsolete-window", "subject": ""}

    def check_file(self, path):
        """Check one file, marking muted rows and adding kdk-ignore faults; None when excluded."""
        issues = self._file_issues(path)
        if issues is None:
            return None
        return self._reported("XML Validation", issues) + self.get_suppressions().faults_in(path)

    def _file_issues(self, path):
        """Issues of one file as written plus the resolved pass for skins; None when excluded."""
        exclude = set(self.settings.get("validation_exclude", ["shortcuts"]))
        if exclude & set(path.replace("\\", "/").split("/")):
            return None

        root = get_root_from_file(path)
        if root is None:
            return [parse_error_issue(path)]

        folder = self.addon.xml_folder_of(path)
        listitems = [parse_error_issue(path)] if path in tolerated_xml_errors else []

        obsolete = self._obsolete_window_issue(path, folder)
        if obsolete:
            listitems.append(obsolete)

        # Kodi takes an add-on window's include files from the active skin
        for node in root.xpath(".//include[@file]") if self.addon.type == "skin" else []:
            called = node.getparent().tag != "includes"
            issue = check_include_file_ref(self.addon, folder, node.attrib["file"], called)
            if issue:
                issue["line"] = node.sourceline
                listitems.append(issue)

        resolves = self._can_resolve()
        listitems += ControlChecker(self, folder, resolves).check(root)

        for item in listitems:
            item["filename"] = os.path.basename(path)
            item["file"] = path

        if resolves:
            listitems = _merged(listitems, self._check_file_resolved(root, path, folder))
        return listitems


def _merged(issues, resolved):
    """The issues plus each resolved-pass issue not already there by line, message and include."""
    seen = {(item["line"], item["message"], item.get("include_line")) for item in issues}
    merged = list(issues)
    for item in resolved:
        key = (item["line"], item["message"], item.get("include_line"))
        if key not in seen:
            merged.append(item)
            seen.add(key)
    return merged


def _invalid_tag_issue(control, child):
    """Warning for a child tag the control's type does not read."""
    return {
        "line": child.sourceline,
        "type": child.tag,
        "identifier": child.tag,
        "message": f"invalid tag for <{control.tag} type={control.get('type')}>: <{child.tag}>",
        "severity": SEVERITY_WARNING,
        "rule": "xml.invalid-tag",
        "subject": child.tag,
    }


def template_maps(root):
    """Attribute and child value maps per control type; splices the tree's includes in place."""
    for include in root.xpath("//include[@name]"):
        for node in root.xpath("//include[not(@*)]"):
            if node.text == include.attrib.get("name"):
                for child in list(include):
                    node.getparent().append(copy.deepcopy(child))
                node.getparent().remove(node)
        root.remove(include)

    attribs, values = {}, {}
    for template in root:
        ctype = template.attrib.get("type")
        if not ctype:
            continue
        attribs[ctype] = {k: v for k, v in template.attrib.items() if k != "type"}
        attribs[ctype].update((i.tag, i.attrib) for i in template.iterchildren())
        values[ctype] = {i.tag: i.text for i in template.iterchildren()}
    return attribs, values


class ControlChecker:
    """Checker for one file's typed controls as written: types, child tags, values, attributes."""

    def __init__(self, provider, folder, values_resolved):
        self.provider = provider
        self.addon = provider.addon
        self.folder = folder
        # resolved pass checks values; unresolved $PARAM, $VAR and constants would false-positive
        self.skip_value_checks = values_resolved
        self.is_skin = getattr(self.addon, "type", None) == "skin"
        self.issues = []

    def check(self, root):
        """Check every typed control in the tree; returns the issues, unknown types first."""
        controls = root.xpath(".//control[@type]")
        self._check_types(controls)
        for control in controls:
            c_type = control.get("type").lower()
            allowed = self.provider.template_attribs.get(c_type)
            if allowed is not None:
                self._check_children(control, c_type, allowed)
        return self.issues

    def _check_types(self, controls):
        """Check each control for a static type Kodi does not know."""
        if not self.provider.template_attribs:
            return
        known = {name.lower() for name in self.provider.template_attribs}
        for control in controls:
            written = control.get("type")
            ctrl_type = written.strip()
            if ctrl_type and ctrl_type.lower() not in known and not is_dynamic_expression(ctrl_type):
                self.issues.append({
                    "line": control.sourceline,
                    "type": control.tag,
                    "identifier": written,
                    "message": f"invalid control type: {written}",
                    "severity": SEVERITY_ERROR,
                    "rule": "xml.invalid-control-type",
                    "subject": written,
                })

    def _check_children(self, control, c_type, allowed):
        """Check each child against what the control's type reads: tag, text, copies, attributes."""
        read_once = set()
        multi = ALLOWED_MULTI.get((control.tag.lower(), c_type), set())
        for child in control.iterchildren():
            if child.tag in INCLUDE_DEFINITION_TAGS:
                continue
            if child.tag not in allowed:
                self.issues.append(_invalid_tag_issue(control, child))
                continue
            self._validate_text(c_type, child)
            if not self.skip_value_checks and not self._validate_brackets_and_noop(child):
                continue
            if not self.skip_value_checks and is_read_once_copy(child, multi):
                if child.tag.lower() in read_once:
                    self._add_issue(child, f"Invalid multiple tags for {control.tag}: <{child.tag}>",
                                    severity=SEVERITY_ERROR, rule="xml.duplicate-tag")
                read_once.add(child.tag.lower())
            self._validate_attributes(control, c_type, child, allowed[child.tag])

    def _validate_text(self, c_type, child):
        """Validate the child's text against its tag's type, and the values of a $VAR it holds."""
        value_type = self.provider.template_values[c_type].get(child.tag)
        if not child.text or not value_type:
            return
        if not self.skip_value_checks:
            self._validate_enum_value(child, child.text, value_type)
        if is_dynamic_expression(child.text) and child.tag not in LITERAL_TAGS:
            self._validate_variable_values(child, child.text, value_type)

    def _validate_brackets_and_noop(self, child):
        """Validate the text: noop for an empty action, matching brackets; False on bad brackets."""
        text = (child.text or "").strip()
        if (child.tag in NOOP_TAGS and not text and len(child) == 0
                and static_value(child.get("condition") or "") is not False):
            self._add_issue(child, f"Use 'noop' for an empty <{child.tag}>", severity=SEVERITY_ERROR,
                            rule="xml.empty-action")
        if child.tag in BRACKET_TAGS and (text or child.tag not in NOOP_TAGS):
            return self._validate_brackets(child, text)
        return True

    def _validate_attributes(self, control, c_type, child, attrs):
        """Validate each attribute: read by the tag, fits its type, condition brackets match."""
        for name, value in child.attrib.items():
            if name == "description":
                continue
            if name not in attrs:
                self._add_issue(child, f"invalid attribute for <{child.tag}>: {name}, which "
                                       f"<{control.tag} type={c_type}> ignores", name, rule="xml.invalid-attr")
                continue
            if is_dynamic_expression(value):
                self._validate_variable_values(child, value, attrs.get(name), tag_name=name)
                continue
            if contains_dynamic_expression(value) or (
                    not value.strip() and name in ("target", "sortby", "sortorder", "limit")):
                continue
            self._validate_typed_attr(child, name, value, attrs[name])
            if not self.skip_value_checks and name == "condition" and value:
                self._validate_brackets(child, value)

    def _validate_typed_attr(self, child, name, value, value_type):
        """Validate an attribute value by type; colors even where the resolved pass reads it."""
        if value_type == "color":
            if (self.is_skin and not self._is_color(value)
                    and not is_known_info(value, self.provider.known_info_names())):
                self._add_issue(child, f"Invalid color for {name}: {value}", value, severity=SEVERITY_ERROR,
                                rule="xml.invalid-color", subject=name)
            return
        # the resolved pass checks every typed child but the structural ones
        if self.skip_value_checks and child.tag not in STRUCTURAL_TAGS:
            return
        if value_type in ("int", "position"):
            # a layout falls back to the container size for a non-numeric size
            if child.tag in ALL_LAYOUT_TAGS and value == "auto":
                return
            # <content> attributes are labels, which expand $NUMBER[]
            if not self._is_numeric(value, value_type, number_macro=child.tag == "content"):
                self._add_issue(child, f"invalid integer value for {name}: {value}", value,
                                severity=SEVERITY_ERROR, rule="xml.invalid-value", subject=name)
        elif value_type == "bool" and (problem := attribute_bool_problem(name, value)):
            self._add_issue(child, problem, value, severity=SEVERITY_ERROR, rule="xml.misread-bool",
                            subject=name)
        else:
            self._validate_enum_value(child, value, value_type, attr_name=name)

    def _validate_variable_values(self, node, var_text, value_type, tag_name=None):
        """Validate each static value of the text's $VAR against the type, reporting misses."""
        var_name = extract_variable_name(var_text)
        if not var_name:
            return
        entry = getattr(self.addon, "variable_map", {}).get(self.folder, {}).get(var_name)
        if entry is None:
            return  # undefined vars are the variable check's job
        for value_node in entry[0].findall("value"):
            value = (value_node.text or "").strip()
            if not value or contains_dynamic_expression(value):
                continue
            fault = self._variable_value_fault(value, value_type)
            if fault:
                self._add_issue(node, f"Variable ${var_name} used in <{tag_name or node.tag}> has invalid {fault}",
                                value, rule="xml.invalid-variable-value", subject=var_name)

    def _variable_value_fault(self, value, value_type):
        """What a static $VAR value is not for the type, as "color value: x"; None if it fits."""
        if value_type == "color":
            return f"color value: {value}" if self.is_skin and not self._is_color(value) else None
        if value_type in ("int", "position"):
            return None if self._is_numeric(value, value_type) else f"integer value: {value}"
        fault = enum_fault(value, value_type) if value_type in ALLOWED_VALUES else None
        return f"value: {value} ({fault[1]})" if fault else None

    def _is_color(self, value):
        """True when the value names a color the skin or Kodi defines, in any theme, or is a hex."""
        return (value in self.provider.get_color_labels() or value in self.addon.theme_colors
                or is_kodi_hex(value))

    def _is_numeric(self, value, value_type, number_macro=True):
        """True when the value reads as a number, $NUMBER[] expanded if asked, or is a constant."""
        number = extract_number_value(value) if number_macro else None
        if not number:
            number = value.rstrip("%r") if value_type == "position" else value
        return is_number(number) or value in self.addon.get_constants(self.folder)

    def _validate_enum_value(self, node, value, value_type, attr_name=None):
        """Validate an enum value against ALLOWED_VALUES, reporting a miss."""
        if value_type not in ALLOWED_VALUES or is_dynamic_expression(value):
            return
        if value_type == "viewtype":
            problem = viewtype_problem(value)
            if problem:
                self._add_issue(node, problem, value, severity=SEVERITY_WARNING, rule="xml.unknown-viewtype")
            return
        problem = enum_problem(value, value_type, f"{attr_name} attribute" if attr_name else node.tag)
        if problem:
            severity, message = problem
            self._add_issue(node, message, value, severity=severity, rule="xml.invalid-value",
                            subject=attr_name or node.tag)

    def _validate_brackets(self, node, text):
        """Validate a condition, reporting it if empty or unbalanced; returns whether it passed."""
        problem = bracket_problem(node.tag, text)
        if problem:
            severity, message, rule, subject = problem
            self._add_issue(node, message, subject or "", severity=severity, rule=rule)
        return problem is None

    def _add_issue(self, node, message, identifier="", severity=SEVERITY_WARNING, *, rule, subject=None):
        """Add an issue at the element's line; _file_issues fills in the file."""
        issue = create_issue(
            message=message,
            file="",
            line=node.sourceline,
            type=node.tag,
            identifier=identifier or node.tag,
            rule=rule,
            subject=(identifier or node.tag) if subject is None else subject,
        )
        issue["severity"] = severity
        self.issues.append(issue)
