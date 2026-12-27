"""Builds the validation index: font/label/image/control-id usage across the skin."""

from __future__ import annotations
import copy
import os
import re
import time
import logging
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from itertools import islice

from ..utils.files import read_xbt_names
from ..utils.xml import get_params, get_root_from_file, tree_needs_expansion
from ..utils.expressions import PARAM_PATTERN, is_dynamic_expression, split_top_level_commas
from ..utils.infobool import operands, split_info
from ..utils.validation import normalize_control_id, skinshortcuts_files, stage_progress
from ..validation.constants import CONTROL_ACTION_TAGS, TEXTURE_TAGS, WINDOW_ACTION_TAGS
from .generated import SKINSHORTCUTS

logger = logging.getLogger(__name__)

_LABEL_TAGS = frozenset(['label', 'altlabel', 'label2', 'hinttext'])
# Kodi reads only the body's leading digits as the string id
_LOCALIZE_PATTERN = re.compile(r"\$LOCALIZE\[\s*(\d+)")
_IMAGE_FILE_NAME = re.compile(r"[^\\/]+\.(?:png|jpe?g|gif|bmp|webp)", re.I)
_LABEL_BLOCK_MARKERS = ("$INFO[", "$VAR[", "$PARAM[", "$NUMBER[", "$ADDON[", "$MAP[")
_LABEL_ATTRS = {"viewtype": ("label",), "fontset": ("idloc",), "label": ("fallback",), "label2": ("fallback",),
                "altlabel": ("fallback",), "hinttext": ("fallback",)}
_NAVIGATION_TAGS = ("onup", "ondown", "onleft", "onright", "onnext", "onprev")
# arguments Kodi reads as window names or ids: Window.* conditions, Window(x) and window builtins
_WINDOW_REFS = re.compile(
    r"\b(?:Window\.(?:IsMedia|Is|IsActive|IsVisible|IsTopmost|IsDialogTopmost|IsModalDialogTopmost"
    r"|Previous|Next)\(|Window\((?=[^()]*\)\.)|(?:ActivateWindow|ActivateWindowAndFocus|ReplaceWindow"
    r"|ReplaceWindowAndFocus|Dialog\.Close)\()\s*([^,()\s]+)", re.I)
# where Kodi reads a control id, and whether the call names the window it reads it in
_CONTROL_REFS = (
    (re.compile(r"\bControl\.(HasFocus|IsVisible|IsEnabled|GetLabel)\(\s*(\d+)\s*\)", re.I), 2, False),
    (re.compile(r"\bControlGroup\(\s*(\d+)\s*\)", re.I), 1, False),
    (re.compile(r"\bControlGroup\(\s*\d+\s*\)\.HasFocus\(\s*(\d+)\s*\)", re.I), 1, False),
    (re.compile(r"\bContainer\(\s*(\d+)\s*\)", re.I), 1, False),
    (re.compile(r"\b(?:Control\.(?:Move|ResetGroupList|SetFocus|SetHidden|SetVisible)"
                r"|SetFocus|PageUp|PageDown)\(\s*(\d+)\s*[,)]", re.I), 1, False),
    (re.compile(r"\bControl\.Message\(\s*(\d+)\s*(?:,[^,()]*)?\)", re.I), 1, False),
    (re.compile(r"\bControl\.Message\(\s*(\d+)\s*,[^,()]*,[^,()]+\)", re.I), 1, True),
    (re.compile(r"\bSendClick\(\s*(\d+)\s*\)", re.I), 1, False),
    (re.compile(r"\bSendClick\(\s*[^,()]+,\s*(\d+)\s*\)", re.I), 1, True),
)
# an action after one of these runs against a different window than the file it sits in
_WINDOW_SWITCH = re.compile(r"^\s*(?:Close|Dialog\.Close|ActivateWindow|ReplaceWindow|Action\(\s*(?:back|close"
                            r"|previousmenu)\s*\))\b", re.I)
_CONTROL_CONTEXT = {'isvisible': 'Control.IsVisible', 'hasfocus': 'Control.HasFocus'}
_CONTROL_TAGS = frozenset({
    "button", "edit", "fadelabel", "fixedlist", "group", "grouplist",
    "image", "label", "list", "mover", "multiimage", "panel", "progress",
    "radiobutton", "rss", "scrollbar", "selectbutton", "slider",
    "spincontrol", "spincontrolex", "textbox", "togglebutton",
    "videowindow", "visualisation", "wraplist", "epggrid", "ranges",
    "sliderex", "panelcontainer", "gamewindow"
})
_VIEW_TYPES = frozenset({'list', 'panel', 'fixedlist', 'wraplist', 'epggrid'})
_IMAGE_ATTRS = ('diffuse', 'texturefocus', 'texturenofocus')
# fallback on <label> is text, not an image
_TEXTURE_ONLY_ATTRS = ('fallback', 'texture', 'thumb', 'icon')
_IMAGE_ATTR_TAGS = ('texture', 'icon', 'thumb', 'bordertexture')
_RUNTIME_IMAGE_MARKERS = ('$info[', '$var[', '$escinfo[', '$escvar[', '$param[', '$addon[', '$localize[',
                          '$number[')
_VAR_BLOCK = re.compile(r"\$VAR\[([^\[\],]+)\]")
# a value can name its own variable, and each nested $VAR multiplies the paths
_MAX_VARIABLE_IMAGES = 256
_MAX_VARIABLE_DEPTH = 8
_ITEM_SCOPES = frozenset({"itemlayout", "focusedlayout", "content", "item"})

def is_custom_window_file(name):
    """True for a file straight in the xml folder named custom*, which Kodi loads as a window."""
    return not os.path.dirname(name) and name.lower().startswith("custom")


def custom_window(root, filename):
    """Ids a custom window answers to and whether it is a modeless dialog; nothing otherwise."""
    if not is_custom_window_file(filename) or root.tag.lower() != "window":
        return [], False
    raw = root.get("id")
    if raw is None:
        raw = root.findtext("id")
    kind = root.get("type")
    if kind is None:
        kind = root.findtext("type") or ""
    modeless = (kind.strip().lower() == "dialog" and root.find("visible") is not None
                and (root.get("modality") or "").lower() != "modal")
    raw = (raw or "").strip()
    if not raw.isdigit():
        return [], modeless
    # Kodi registers it as id + 10000 and translates any id below that the same way
    number = int(raw)
    return [str(number), str(number + 10000)], modeless


def _custom_window_fields(root, window_ids):
    """Id and dialog flag of a custom window file, its root tag standing in when not <window>."""
    kind = root.get("type") or root.findtext("type") or ""
    custom_id = window_ids[0] if window_ids else None
    if root.tag.lower() != "window":
        custom_id = "root:" + root.tag
    return {'custom_id': custom_id, 'custom_dialog': kind.strip().lower() == "dialog"}


def _written_ids(root):
    """Control and item ids as the file writes them; Container().HasFocus() can address an item."""
    ids = {normalize_control_id(e.get('id')) for e in root.iter('control') if e.get('id')}
    ids.update(normalize_control_id(e.get('id')) for e in root.iter('item') if e.get('id'))
    return ids


def _expanded_ids(resolved):
    """Control and item ids of the spliced window, dynamic expression ids left out."""
    ids = set()
    for node in resolved.iter('control'):
        # a param the call never passed is empty in Kodi
        ctrl_id = PARAM_PATTERN.sub("", node.get('id') or "")
        if ctrl_id and not is_dynamic_expression(ctrl_id):
            ids.add(normalize_control_id(ctrl_id))
    ids.update(normalize_control_id(n.get('id')) for n in resolved.iter('item') if n.get('id'))
    return ids


def _view_ids(resolved):
    """Ids of the spliced window's controls that hold a <viewtype>."""
    return {normalize_control_id(n.get('id')) for n in resolved.iter('control')
            if n.get('id') and n.find('viewtype') is not None}


def _extend_usages(target, usages_by_key):
    """Extend the target's list for each key with its usages, starting one where missing."""
    for key, usages in usages_by_key.items():
        target.setdefault(key, []).extend(usages)


def _windows_by_include(window_includes):
    """Window files per include name they call, each listed once, in first-call order."""
    by_include = {}
    for window_file, inc_usages in window_includes.items():
        for inc_usage in inc_usages:
            inc_name = inc_usage.get('name') if isinstance(inc_usage, dict) else inc_usage
            if not inc_name:
                continue
            windows = by_include.setdefault(inc_name, [])
            if window_file not in windows:
                windows.append(window_file)
    return by_include


def _include_calls(root, file_path):
    """Yield (name, usage) per include call: its params, file, line and the include it sits in."""
    for elem in root.iter('include'):
        if 'content' in elem.attrib:
            name, params = elem.attrib['content'], get_params(elem, "value")
        else:
            name, params = elem.text if (elem.text or "").strip() else None, {}
        if name:
            enclosing = next((a.get('name') for a in elem.iterancestors('include') if a.get('name')), None)
            yield name, {'params': params, 'file': file_path, 'line': getattr(elem, 'sourceline', 0),
                         'enclosing': enclosing}


def _label_ids(element):
    """Yield (string id, kind) per label the element uses: $LOCALIZE ids, then ids written bare."""
    values = [element.text or ""] + [v for k, v in element.attrib.items() if not k.startswith("_kdk_")]
    for value in values:
        for match in _LOCALIZE_PATTERN.finditer(value):
            yield match.group(1), element.tag
    number = (element.text or "").strip()
    if element.tag in _LABEL_TAGS and number.isascii() and number.isdigit():
        yield number, element.tag
    for attr in _LABEL_ATTRS.get(element.tag, ()):
        value = (element.get(attr) or "").strip()
        if value.isascii() and value.isdigit():
            yield value, f"@{attr}"


def _reads_as_words(text):
    """True when label text looks like words to translate, not a file name or a runtime value."""
    return (len(text) > 2 and not text.endswith(".xml") and text[0].isalpha() and not text.startswith("$")
            and not any(block in text for block in _LABEL_BLOCK_MARKERS))


def _is_chosen_image(label):
    """True when a label is only the image file name an action beside it takes as an argument."""
    text = label.text or ""
    if not _IMAGE_FILE_NAME.fullmatch(text):
        return False
    argument = re.compile(rf'[(,]\s*"?{re.escape(text)}"?\s*[,)]')
    return any(argument.search(node.text or "") for node in label.xpath("../*") if node.tag in CONTROL_ACTION_TAGS)


def _label_texts(element):
    """Yield (text, where) per label the element writes as words rather than a string id."""
    text = element.text or ""
    if element.tag in _LABEL_TAGS and _reads_as_words(text) and not _is_chosen_image(element):
        yield text, f"<{element.tag}>"
    for attr in _LABEL_ATTRS.get(element.tag, ()):
        value = (element.get(attr) or "").strip()
        if attr != "idloc" and _reads_as_words(value):
            yield value, f"attribute {attr}"


def _image_refs(node):
    """Yield (path, attribute or None) per image the element names: its text, then attributes."""
    tag_low = node.tag.lower() if isinstance(node.tag, str) else ''
    if tag_low in TEXTURE_TAGS and node.text:
        yield node.text.strip(), None
    for attr in _IMAGE_ATTRS + (_TEXTURE_ONLY_ATTRS if tag_low in _IMAGE_ATTR_TAGS else ()):
        value = node.attrib.get(attr)
        if value:
            yield value.strip(), attr


def _is_static_image(image_path):
    """True when an image path is fixed text the index checks, no runtime value or outside URL."""
    if not image_path or is_dynamic_expression(image_path):
        return False
    # Kodi loads any other URL as written, outside the skin
    if "://" in image_path and not image_path.startswith('special://skin/'):
        return False
    low = image_path.lower()
    return not any(marker in low for marker in _RUNTIME_IMAGE_MARKERS)


def _normalized(condition):
    """The condition lowercased with its whitespace dropped, for exact comparison."""
    return "".join(condition.split()).lower()


def _and_terms(condition):
    """Normalized top-level + terms of the condition; none when it has a top-level |."""
    terms, depth, start = [], 0, 0
    for index, char in enumerate(condition):
        if char in "[(":
            depth += 1
        elif char in "])":
            depth -= 1
        elif depth == 0 and char == "|":
            return []
        elif depth == 0 and char == "+":
            terms.append(condition[start:index])
            start = index + 1
    terms.append(condition[start:])
    return [_normalized(term) for term in terms if term.strip()]


def _negated(term):
    """Negated form of a normalized condition: x for !x, !x for x."""
    return term[1:] if term.startswith("!") else "!" + term


def _animates_out(control):
    """True when the control has a Hidden or VisibleChange animation; it draws while one plays."""
    for anim in control.iterfind("animation"):
        # the type is the text, or the type attribute of an animation with <effect> children
        kind = anim.get("type") if anim.find("effect") is not None else anim.text
        if (kind or "").strip().lower() in ("hidden", "visiblechange"):
            return True
    return False


def _false_where_drawn(node):
    """Conditions false wherever an image draws: negated terms of <visible>s hiding it at once."""
    false = set()
    for ancestor in node.iterancestors():
        # inside a layout or content item, ListItem reads another item than the controls around it
        if ancestor.tag in _ITEM_SCOPES:
            break
        if ancestor.tag != "control" or _animates_out(ancestor):
            continue
        for visible in ancestor.iterfind("visible"):
            false.update(map(_negated, _and_terms(visible.text or "")))
    return frozenset(false)


def _kept_values(variable):
    """Each <value> Kodi keeps for the variable: up to and with the first unconditional one."""
    for value in variable.iterfind("value"):
        yield value
        if not (value.get("condition") or "").strip():
            return


def _condition_subjects(condition):
    """What the condition tests: each String or Integer test's first argument, else each operand."""
    subjects = set()
    for operand in operands(condition):
        parts = split_info(operand)
        if len(parts) == 2 and parts[0][0] in ("string", "integer") and parts[1][1]:
            operand = split_top_level_commas(parts[1][1])[0]
        # a $-prefixed operand is a macro keyword, such as the $EXP of $EXP[name], not what it tests
        if not operand.startswith("$"):
            subjects.add(operand.lower())
    return subjects


def _variable_images(text, variables, owner=None, depth=0, ruled_out=frozenset(), false_here=frozenset()):
    """Yield (path, use) per image the $VARs give; use: the value naming the file, else None."""
    matches = list(_VAR_BLOCK.finditer(text))
    if not matches:
        if _is_static_image(text):
            yield text, owner
        return
    # any other runtime part leaves every combination unknown
    if "$" in _VAR_BLOCK.sub("", text):
        return
    match = matches[-1]
    if depth == _MAX_VARIABLE_DEPTH or match.group(1) not in variables:
        return
    head, tail = text[:match.start()], text[match.end():]
    node, file_path = variables[match.group(1)]
    for value, picked, passed in _reachable_values(node, ruled_out, false_here):
        use = owner if tail else {'file': file_path, 'line': value.sourceline or 0, 'tag': 'value'}
        false_now = false_here.union(map(_negated, _and_terms(value.get("condition") or "")))
        yield from _variable_images(head + picked + tail, variables, use, depth + 1, ruled_out | passed, false_now)


def _reachable_values(variable, ruled_out, false_here):
    """Yield (value, text, what earlier values test) per kept value that can draw here."""
    passed = set()
    for value in _kept_values(variable):
        condition = value.get("condition") or ""
        own, terms = _condition_subjects(condition), _and_terms(condition)
        text = (value.text or "").strip()
        # empty gives an empty texture; one testing what an earlier pick ruled out may never pair
        if text and not own & ruled_out and false_here.isdisjoint(terms):
            yield value, text, frozenset(passed)
        # a value whose every term holds is always taken over the ones after it
        if terms and false_here.issuperset(map(_negated, terms)):
            return
        passed |= own


def _add_variable_images(refs, text, uses, variables, false_here):
    """Add each $VAR path, capped, at the value naming the file, else at the texture's usages."""
    for path, owner in islice(_variable_images(text, variables, false_here=false_here), _MAX_VARIABLE_IMAGES):
        known = refs.setdefault(path, [])
        for entry in [owner] if owner else uses:
            if entry not in known:
                known.append(entry)


def _skin_relative(image_path):
    """Image reference as a path within the skin folder; None for a full path outside it."""
    v = (image_path or "").strip().replace("\\", "/")
    # Kodi loads a full path as written, outside the skin
    if v.startswith("/") or re.match(r"^[A-Za-z]:/", v):
        return None
    if v.startswith("special://skin/"):
        v = v[len("special://skin/"):].lstrip("/")
    else:
        while v.startswith("./"):
            v = v[2:]
        v = "media/" + v
    # a loose file opens despite a doubled slash
    return re.sub("/{2,}", "/", v)


class _SkinFiles:
    """The skin's files on disk and its Textures.xbt names, which tell where an image resolves."""

    def __init__(self, skin_path):
        self.exact = set()
        self.by_casefold = {}
        self.by_basename = {}
        for dirpath, _, files in os.walk(skin_path):
            for filename in files:
                rel_path = os.path.relpath(os.path.join(dirpath, filename), skin_path).replace("\\", "/")
                self.exact.add(rel_path)
                self.by_casefold.setdefault(rel_path.casefold(), rel_path)
                self.by_basename.setdefault(filename.casefold(), set()).add(rel_path)
        logger.info(f"  -> Indexed {len(self.exact)} files in media directories")
        self.media_dir = os.path.join(skin_path, "media")
        self.xbt_path = os.path.join(self.media_dir, "Textures.xbt")
        self.xbt_names = read_xbt_names(self.xbt_path) if os.path.isfile(self.xbt_path) else None
        self.loose_media = any(p.startswith("media/") and not p.lower().endswith(".xbt") for p in self.exact)

    def bundle_faults(self):
        """Bundles lying beside loose media, then bundles that cannot be read, each sorted."""
        names = os.listdir(self.media_dir) if os.path.isdir(self.media_dir) else []
        paths = [os.path.join(self.media_dir, f) for f in names if f.lower().endswith(".xbt")]
        bundles = {p: self.xbt_names if p == self.xbt_path else read_xbt_names(p) for p in paths}
        return (sorted(p for p, n in bundles.items() if n is not None and self.loose_media),
                sorted(p for p, n in bundles.items() if n is None))

    def classify(self, val_norm, bundled):
        """Classify a skin-relative image path, with the on-disk name or candidates it points at."""
        if val_norm is None:
            return "external", None
        # bundles are searched by the name as written, which no special://skin/ path matches
        in_xbt = bundled and self.xbt_names is not None and val_norm[len("media/"):].lower() in self.xbt_names
        if bundled and self.xbt_names is not None and not self.loose_media:
            return ("exact", None) if in_xbt else ("missing", None)
        # a repo build packs media/ into Textures.xbt and leaves no loose file for this path
        if not bundled and val_norm.startswith("media/") and (
                val_norm in self.exact or val_norm.casefold() in self.by_casefold):
            return "repo_packed", val_norm[len("media/"):]
        if val_norm in self.exact:
            return "exact", None
        cf_rel = val_norm.casefold()
        if cf_rel in self.by_casefold:
            return ("case_mismatch" if bundled else "case_mismatch_unbundled"), self.by_casefold[cf_rel]
        if in_xbt:
            return "packed_only", None
        candidates = sorted(self.by_basename.get(os.path.basename(val_norm).casefold(), []))
        if candidates:
            return "wrong_path", candidates
        return "missing", None


def _in_skin(status, detail, image_path, normalized):
    """Classification of a skin's image; double_slash when one breaks it once media/ is packed."""
    # a doubled slash never matches a name in Textures.xbt
    if status in ("exact", "case_mismatch", "packed_only") and not image_path.startswith("special://skin/") and \
            "//" in image_path.replace("\\", "/"):
        return "double_slash", detail or normalized
    return status, detail


def _in_addon(status, detail, bundled):
    """Classification of an add-on window's image; external when the active skin may have it."""
    if not bundled or status == "missing":
        return "external", None
    return ("case_mismatch_unbundled" if status == "case_mismatch" else status), detail


def _defined_type(node, tag):
    """Control type an element with an id defines, or None when it defines no control."""
    if tag in _CONTROL_TAGS:
        return tag
    if tag == "control" and "type" in node.attrib:
        return node.attrib["type"].lower()
    return None


def _window_refs(text):
    """Yield (id or name, kind) per window a condition or action names."""
    for match in _WINDOW_REFS.finditer(text):
        arg = match.group(1)
        if arg.isdigit():
            yield normalize_control_id(arg), 'window'
        elif "$" not in arg and "xml" not in arg.lower() and arg.lower() != "all":
            yield arg, 'window_name'


def _control_refs(text):
    """Yield (control id, context, names window) per control a condition or action names."""
    for pattern, group, names_window in _CONTROL_REFS:
        for match in pattern.finditer(text):
            control_id = normalize_control_id(match.group(group))
            if control_id != "0":
                context = _CONTROL_CONTEXT.get(match.group(1).lower()) if group == 2 else None
                yield control_id, context, names_window


class _ParseProgress:
    """Progress lines of the threaded parse: files parsed so far, and a heartbeat while waiting."""

    HEARTBEAT = 2.0

    def __init__(self, callback, total):
        self.callback = callback
        self.total = total
        self.count = 0
        self.last = time.time()

    def restart(self):
        """Start the heartbeat clock over, for the next folder's files."""
        self.last = time.time()

    def parsed(self, path, folder_size):
        """Count a parsed file; report every third, and when the count equals the folder's size."""
        self.count += 1
        if self.callback and (self.count % 3 == 0 or self.count == folder_size):
            self.callback(f"Parsed {os.path.basename(path)} ({self.count}/{self.total})")
            self.last = time.time()

    def waiting(self, paths):
        """Name up to three files still parsing, once a heartbeat has passed with no line."""
        if not self.callback or time.time() - self.last < self.HEARTBEAT:
            return
        names = ", ".join(os.path.basename(p) for p in paths[:3])
        more = f", +{len(paths) - 3} more" if len(paths) > 3 else ""
        self.callback(f"Processing {names}{more} ({self.count}/{self.total} done)")
        self.last = time.time()


class SkinIndex:
    """Walks every skin xml file once to index fonts, labels, images and control ids."""

    def __init__(self, skin):
        self.skin = skin
        self.skin_path = skin.path
        self.xml_folders = skin.xml_folders
        self.include_maps = None

    def build_validation_index(self, progress_callback=None):
        """Build the validation index: parse, id expansion, Font.xml labels, image file checks."""
        if progress_callback:
            progress_callback("Building validation index...")
        index = self._new_index()
        file_count = self._parse_windows(index, progress_callback)
        index['include_to_windows'] = {folder: _windows_by_include(index['window_includes'].get(folder, {}))
                                       for folder in self.skin.xml_folders}
        if getattr(self.skin, 'resolver', None):
            self._expand_window_ids(index, progress_callback)
        else:
            # an addon window's includes are the active skin's, which may define any id
            for folder in self.skin.xml_folders:
                index['window_expanded_ids'][folder] = dict(index['window_base_ids'].get(folder, {}))
                index['unexpanded_files'][folder] = {f for f, calls in index['window_includes'][folder].items() if calls}
        if progress_callback:
            progress_callback(f"Index built successfully ({file_count} files processed)")
        logger.info("OK: Validation index built successfully (%d files + includes processed)", file_count)
        self._index_font_xml_labels(index)
        self._index_variable_images(index)
        self._check_image_files(index, progress_callback)
        return index

    def _new_index(self):
        """New index: defined fonts, variables and include files; other per-folder tables empty."""
        folders = self.skin.xml_folders
        return {
            'fonts_defined': self._fonts_defined(),
            'fonts_used': {folder: {} for folder in folders},
            'labels_used': {folder: {} for folder in folders},
            'labels_untranslated': [],
            'ids_defined': {folder: {} for folder in folders},
            'ids_referenced': {folder: {} for folder in folders},
            'window_ids': {folder: [] for folder in folders},
            'view_ids': {folder: set() for folder in folders},
            'window_includes': {folder: {} for folder in folders},
            'window_base_ids': {folder: {} for folder in folders},
            'window_expanded_ids': {folder: {} for folder in folders},
            'non_window_files': {folder: set() for folder in folders},
            'unexpanded_files': {folder: set() for folder in folders},
            'custom_modeless_files': {folder: set() for folder in folders},
            'custom_windows': {folder: {} for folder in folders},
            'custom_dialog_files': {folder: set() for folder in folders},
            'include_files': {folder: [os.path.relpath(p, os.path.join(self.skin.path, folder))
                                       for p in getattr(self.skin, 'include_files', {}).get(folder, [])]
                              for folder in folders},
            'variables_defined': self._variables_defined(),
            'images_referenced': {folder: {} for folder in folders},
            'images_via_variables': {folder: {} for folder in folders},
            'builtin_controls': getattr(self.skin, 'builtin_controls', {}),
            'builtin_ranges': getattr(self.skin, 'builtin_ranges', {}),
            'builtin_filename_map': getattr(self.skin, 'builtin_filename_map', {}),
        }

    def _fonts_defined(self):
        """First definition of each font name per folder: its file, line, filename and size."""
        defined = {folder: {} for folder in self.skin.xml_folders}
        for folder, font_list in (self.skin.fonts or {}).items():
            for font_data in font_list:
                font_name = font_data.get('name', '').strip()
                if font_name and font_name not in defined[folder]:
                    defined[folder][font_name] = {
                        'file': font_data.get('file', ''),
                        'line': font_data.get('line', 0),
                        'filename': font_data.get('filename', ''),
                        'size': font_data.get('size', '')
                    }
        return defined

    def _variables_defined(self):
        """Each variable Kodi keeps per folder, with its file and line."""
        defined = {folder: {} for folder in self.skin.xml_folders}
        for folder, variables_dict in (getattr(self.skin, 'variable_map', None) or {}).items():
            for var_name, (node, file_path) in variables_dict.items():
                defined[folder][var_name] = {
                    'file': file_path,
                    'line': getattr(node, 'sourceline', 0) or 0,
                    'name': var_name
                }
        return defined

    def _parse_windows(self, index, progress_callback):
        """Parse window files on threads, merge in file order, read uses first; return the count."""
        progress = _ParseProgress(progress_callback, sum(len(files) for files in self.skin.window_files.values()))
        for folder in self.skin.xml_folders:
            files = self.skin.window_files.get(folder, [])
            if progress_callback:
                progress_callback(f"Processing {len(files)} files in {folder}...")
            paths = [os.path.join(self.skin.path, folder, xml_file) for xml_file in files]
            results_by_path = self._parse_files(folder, paths, progress)
            # file order, not completion order: issue order must not vary between runs
            for path in paths:
                results = results_by_path.get(path)
                if results:
                    self._merge_file(index, folder, path, results)
            if getattr(self.skin, "unread", None):
                self._put_read_uses_first(index, folder)
        return progress.count

    def _put_read_uses_first(self, index, folder):
        """Put each font's and label's read uses first, since checks report a name at its first."""
        for usages in (*index['fonts_used'][folder].values(), *index['labels_used'][folder].values()):
            usages.sort(key=lambda use: self.skin.unread.covers(use['file'], use['line']))

    def _parse_files(self, folder, paths, progress):
        """Parse the folder's files on threads: results by path, None where skipped or unread."""
        results_by_path = {}
        with ThreadPoolExecutor(max_workers=self._get_optimal_workers()) as executor:
            future_to_path = {executor.submit(self._process_window_file, path, folder): path for path in paths}
            pending = set(future_to_path)
            progress.restart()
            while pending:
                done, pending = wait(pending, timeout=progress.HEARTBEAT, return_when=FIRST_COMPLETED)
                for future in done:
                    path = future_to_path[future]
                    progress.parsed(path, len(paths))
                    results_by_path[path] = future.result()
                if not done:
                    progress.waiting([future_to_path[f] for f in pending])
        return results_by_path

    def _merge_file(self, index, folder, path, results):
        """Merge one file's fonts, labels, ids and images into the index, under its window file."""
        _extend_usages(index['fonts_used'][folder], results['fonts_used'][folder])
        _extend_usages(index['labels_used'][folder], results['labels_used'][folder])
        index['labels_untranslated'].extend(results['labels_untranslated'])
        index['ids_defined'][folder].update(results['ids_defined'][folder])
        _extend_usages(index['ids_referenced'][folder], results['ids_referenced'][folder])
        window_ids = index['window_ids'][folder]
        for window_id in results['window_ids'][folder]:
            if window_id not in window_ids:
                window_ids.append(window_id)

        window_file = os.path.relpath(path, os.path.join(self.skin.path, folder))
        index['window_includes'][folder][window_file] = results['window_includes']
        index['window_base_ids'][folder][window_file] = results['base_ids']
        if results.get('root_tag') != 'window':
            index['non_window_files'][folder].add(window_file)
        if results.get('custom_modeless'):
            index['custom_modeless_files'][folder].add(window_file)
        if results.get('custom_dialog'):
            index['custom_dialog_files'][folder].add(window_file)
        if 'custom_id' in results:
            index['custom_windows'][folder][window_file] = results['custom_id']
        if 'view_ids' in results:
            index['view_ids'][folder].update(results['view_ids'])
        _extend_usages(index['images_referenced'][folder], results.get('images_referenced', {}).get(folder, {}))
        _extend_usages(index['images_via_variables'][folder], results.get('images_via_variables', {}).get(folder, {}))

    def _expand_window_ids(self, index, progress_callback):
        """Expand every window's ids with its includes spliced, one window at a time."""
        # single-threaded: the resolver keeps _source_file on itself
        if progress_callback:
            progress_callback("Resolving windows for ID extraction...")
        report = stage_progress(progress_callback, "Resolving windows")
        windows = [(folder, window_file) for folder in self.skin.xml_folders
                   for window_file in index['window_base_ids'].get(folder, {})]
        resolved_count = 0
        for seen, (folder, window_file) in enumerate(windows, 1):
            if report:
                report(seen, len(windows))
            resolved_count += self._expand_window(index, folder, window_file)
        logger.info("Resolved %d windows for ID extraction", resolved_count)

    def _expand_window(self, index, folder, window_file):
        """Expand window's ids, flag it if an include is unbuilt; False when left as written."""
        written = index['window_base_ids'][folder].get(window_file, set())
        root = get_root_from_file(os.path.join(self.skin.path, folder, window_file))
        if root is None or window_file in index['non_window_files'][folder]:
            index['window_expanded_ids'][folder][window_file] = written
            return False
        resolved = root
        if tree_needs_expansion(root):
            try:
                resolved = copy.deepcopy(root)
                self.skin.resolver.splice_includes(resolved, folder)
            except Exception:
                logger.debug("Resolution failed for %s, using base IDs", window_file)
                index['window_expanded_ids'][folder][window_file] = written
                return False
        index['view_ids'][folder].update(_view_ids(resolved))
        index['window_expanded_ids'][folder][window_file] = _expanded_ids(resolved)
        # an include a script writes, not built here, may define any id
        left = {(call.get("content") or call.text or "").strip() for call in resolved.iter("include")}
        known = self.skin.include_map.get(folder, {})
        if any(name not in known and self.skin.generated.defines("include", name) for name in left):
            index['unexpanded_files'][folder].add(window_file)
        return True

    def _index_font_xml_labels(self, index):
        """Index the string ids each folder's Font.xml names in its fontset idloc attributes."""
        for folder in self.skin.xml_folders:
            font_path = os.path.join(self.skin.path, folder, "Font.xml")
            font_root = get_root_from_file(font_path) if os.path.isfile(font_path) else None
            if font_root is not None:
                self._extract_labels_from_xml(font_root, font_path, folder, index)

    def _get_optimal_workers(self):
        """Thread count for the parse pass: a few above the core count, at most 8."""
        cpu_count = os.cpu_count() or 1

        if cpu_count == 1:
            return 3
        elif cpu_count == 2:
            return 4
        else:
            return min(cpu_count + 4, 8)

    def _process_window_file(self, path, folder):
        """Process a file into its fonts, labels, images and ids; None if skipped or unread."""
        try:
            if self.skin.generated.script_of(path) == SKINSHORTCUTS:
                return None

            root = get_root_from_file(path)
            if root is None:
                return None

            results = {
                'path': path,
                'root_tag': root.tag,
                'fonts_used': {folder: {}},
                'labels_used': {folder: {}},
                'labels_untranslated': [],
                'ids_defined': {folder: {}},
                'ids_referenced': {folder: {}},
                'window_ids': {folder: []},
                'window_includes': [],
                'base_ids': set(),
                'view_ids': set()
            }

            name = os.path.relpath(path, os.path.join(self.skin_path, folder))
            window_ids, results['custom_modeless'] = custom_window(root, name)
            results['window_ids'][folder].extend(window_ids)
            if is_custom_window_file(name):
                results.update(_custom_window_fields(root, window_ids))

            self._extract_fonts_from_xml(root, path, folder, results)
            self._extract_labels_from_xml(root, path, folder, results)
            self._extract_images_from_xml(root, path, folder, results)

            for elem in root.iter('include'):
                inc_name = elem.get('content') or elem.text or ''
                if inc_name.strip():
                    results['window_includes'].append({'name': inc_name})
            results['base_ids'] = _written_ids(root)

            has_controls = root.find('.//control[@id]') is not None

            self._extract_id_references_from_xml(root, path, folder, results)

            if has_controls:
                self._extract_id_definitions_from_xml(root, path, folder, results)

            return results
        except Exception as e:
            logger.debug("Failed to process %s: %s", os.path.basename(path), e)
            return None

    def build_include_usages(self):
        """Build the include calls once, each with its params and the include it sits in."""
        if self.skin._include_usages_built:
            return
        for folder in self.skin.xml_folders:
            usages = self.skin.include_usages.setdefault(folder, {})
            paths = [os.path.join(self.skin.path, folder, name) for name in self.skin.window_files.get(folder, [])]
            paths.extend(skinshortcuts_files(self.skin.path))
            for file_path in paths:
                root = get_root_from_file(file_path)
                if root is None:
                    continue
                for name, usage in _include_calls(root, file_path):
                    usages.setdefault(name, []).append(usage)
        self.skin._include_usages_built = True

    def _extract_fonts_from_xml(self, root, path, folder, index):
        """Extract each <font> and <monofont> name, static or include $PARAM, with its include."""
        for node in root.xpath(".//font | .//monofont"):
            font_name = (node.text or "").strip()
            include = next((a.get('name') for a in node.iterancestors('include') if a.get('name')), None)
            # each call names the font a $PARAM stands for
            if font_name and (not is_dynamic_expression(font_name) or (include and "$PARAM[" in font_name)):
                if font_name not in index['fonts_used'][folder]:
                    index['fonts_used'][folder][font_name] = []
                index['fonts_used'][folder][font_name].append({
                    'file': path,
                    'line': getattr(node, 'sourceline', 0) or 0,
                    'include': include,
                })

    def _extract_labels_from_xml(self, root, path, folder, index):
        """Extract label ids and untranslated label text in the file into the index."""
        used = index['labels_used'][folder]
        for element in root.iter():
            if not isinstance(element.tag, str):
                continue
            line = getattr(element, 'sourceline', 0) or 0
            for label_id, kind in _label_ids(element):
                used.setdefault(label_id, []).append({'file': path, 'line': line, 'type': kind})
            for text, where in _label_texts(element):
                index['labels_untranslated'].append({
                    'name': text, 'type': element.tag, 'file': path, 'identifier': text,
                    'message': f"Label in {where} not translated: {text}", 'line': line,
                })

    def _extract_images_from_xml(self, root, path, folder, index):
        """Extract the static and $VAR image paths that texture tags and image attributes name."""
        refs = index.setdefault('images_referenced', {}).setdefault(folder, {})
        with_variables = index.setdefault('images_via_variables', {}).setdefault(folder, {})
        for node in root.iter():
            for image_path, attr in _image_refs(node):
                entry = {'file': path, 'line': getattr(node, 'sourceline', 0) or 0, 'tag': node.tag}
                if attr:
                    entry['attr'] = attr
                if "$VAR[" in image_path:
                    with_variables.setdefault((image_path, _false_where_drawn(node)), []).append(entry)
                elif _is_static_image(image_path):
                    refs.setdefault(image_path, []).append(entry)

    def _index_variable_images(self, index):
        """Index the $VAR texture paths of each folder, resolved against that folder's variables."""
        variable_map = getattr(self.skin, 'variable_map', None) or {}
        for folder, texts in index['images_via_variables'].items():
            for (text, false_here), uses in texts.items():
                refs, variables = index['images_referenced'][folder], variable_map.get(folder, {})
                _add_variable_images(refs, text, uses, variables, false_here)

    def _check_image_files(self, index, progress_callback=None):
        """Check referenced images and texture bundles on disk so image validation needs no I/O."""
        if progress_callback:
            progress_callback("Checking image files on disk...")
        skin_files = None if self.skin.type == "python" else _SkinFiles(self.skin.path)
        index['image_files_checked'] = {}
        index['xbt_beside_sources'], index['xbt_unreadable'] = skin_files.bundle_faults() if skin_files else ([], [])

        total_images = sum(len(imgs) for folder_imgs in index['images_referenced'].values()
                           for imgs in folder_imgs.values())
        checked_count = 0
        for folder, images_dict in index['images_referenced'].items():
            checked = index['image_files_checked'][folder] = {}
            # an addon window adds the skins folder it sits in to Kodi's image paths
            files = skin_files or _SkinFiles(os.path.join(self.skin.path, os.path.dirname(folder)))
            for image_path in images_dict:
                checked_count += 1
                if progress_callback and total_images > 100 and checked_count % 50 == 0:
                    progress_callback(f"Checking images... ({checked_count}/{total_images})")
                normalized = _skin_relative(image_path)
                bundled = not image_path.startswith("special://skin/")
                status, detail = files.classify(normalized, bundled)
                if skin_files:
                    status, detail = _in_skin(status, detail, image_path, normalized)
                else:
                    status, detail = _in_addon(status, detail, bundled)
                checked[image_path] = {'status': status, 'detail': detail, 'normalized': normalized}
        logger.info(f"  -> Checked {checked_count} unique image references")

    def _extract_id_definitions_from_xml(self, root, path, folder, index):
        """Extract every control id the file defines, with its type, and the ids that are views."""
        for node in root.iter():
            tag = node.tag.lower()
            control_id = node.attrib.get("id")
            if control_id is None or is_dynamic_expression(control_id):
                continue
            kind = _defined_type(node, tag)
            # <viewtype> marks a view even when the type attribute is a $PARAM
            has_viewtype = (tag == "control" or tag in _VIEW_TYPES) and node.find("viewtype") is not None
            if has_viewtype or kind in _VIEW_TYPES:
                index['view_ids'].add(normalize_control_id(control_id))
            if kind is not None:
                index['ids_defined'][folder][control_id] = {
                    'file': path, 'line': getattr(node, 'sourceline', 0) or 0, 'type': kind}

    def _extract_id_references_from_xml(self, root, path, folder, index):
        """Extract every window and control id the file's conditions and actions refer to."""
        for node in root.xpath(".//*[@condition]"):
            self._record_id_refs(node.attrib.get("condition", ""), node, path, folder, index)

        for node in root.iter(*_NAVIGATION_TAGS):
            target = (node.text or "").strip()
            # a bare number is where focus moves, in the control's own window
            if target.isdigit() and target != "0":
                index['ids_referenced'][folder].setdefault(normalize_control_id(target), []).append(
                    {'file': path, 'line': getattr(node, 'sourceline', 0) or 0, 'type': 'control',
                     'context': 'navigation'})

        bracket_tags = ["visible", "enable", "usealttexture", "selected"] + sorted(CONTROL_ACTION_TAGS | WINDOW_ACTION_TAGS)
        for tag_name in bracket_tags:
            for node in root.xpath(f".//{tag_name}"):
                text = (node.text or "").strip()
                if not text:
                    continue
                # an AlarmClock command runs later, maybe in another window
                delayed = bool(re.search(r'\bAlarmClock\s*\(', text, re.IGNORECASE))
                after_switch = any(_WINDOW_SWITCH.match(prev.text or "")
                                   for prev in node.itersiblings(tag_name, preceding=True))
                self._record_id_refs(text, node, path, folder, index, skip_controls=delayed,
                                     after_switch=after_switch, unload=tag_name == "onunload")

    @staticmethod
    def _record_id_refs(text, node, path, folder, index, skip_controls=False, after_switch=False, unload=False):
        """Record the window and control ids one condition or action text refers to."""
        refs = index['ids_referenced'][folder]
        line = getattr(node, 'sourceline', 0) or 0
        for ref, kind in _window_refs(text):
            refs.setdefault(ref, []).append({'file': path, 'line': line, 'type': kind})
        if skip_controls:
            return
        for control_id, context, names_window in _control_refs(text):
            refs.setdefault(control_id, []).append(
                {'file': path, 'line': line, 'type': 'control', 'context': context,
                 'after_switch': after_switch or names_window, 'unload': unload})
