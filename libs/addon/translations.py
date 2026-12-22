"""PO file helpers for Kodi language folders."""

import os
import re
import time
import logging
from ..polib import polib
from ..polib.polib import pofile

logger = logging.getLogger(__name__)
if not logger.handlers:
    logger.addHandler(logging.NullHandler())
logger.propagate = True

_FIELD = re.compile(r'(msgctxt|msgid_plural|msgid|msgstr(?:\[\d+\])?)\s+(.*)$')
_STRING_ID = re.compile(r'msgctxt "#(\d+)')


def strings_po_faults(addon_path, progress=None):
    """Yield (path, line, id, problem, effect) per broken string or header in every strings.po."""
    files = _po_files(addon_path)
    for count, (folder, path) in enumerate(files, 1):
        if progress:
            progress(count, len(files))
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
        line = header_fault(text)
        if line:
            yield path, line, None, "header", "unloaded"
        for fault in broken_strings(text, folder.lower() == "resource.language.en_gb"):
            yield (path,) + fault


def _po_files(addon_path):
    """Language folder and path of each strings.po, under language/ then resources/language/."""
    files = []
    for base in ("language", os.path.join("resources", "language")):
        base_path = os.path.join(addon_path, base)
        if not os.path.isdir(base_path):
            continue
        for folder in sorted(os.listdir(base_path)):
            path = os.path.join(base_path, folder, "strings.po")
            if folder.lower().startswith("resource.language.") and os.path.isfile(path):
                files.append((folder, path))
    return files


def _string_fault(value):
    """What breaks a quoted string line: "unclosed", "text" or "spaces" after the quote, or None."""
    i = 0
    while True:
        i = _closing_quote(value, i + 1)
        if i >= len(value):
            return "unclosed"
        rest = value[i + 1:]
        following = rest.lstrip()
        if not following:
            return "spaces" if rest else None
        # gettext joins strings written side by side on one line
        if following[0] != '"':
            return "text"
        i = len(value) - len(following)


def _closing_quote(value, start):
    """Index of the next unescaped quote; the length or past it when there is none."""
    i = start
    while i < len(value) and value[i] != '"':
        i += 2 if value[i] == "\\" else 1
    return i


def _entries(text):
    """Yield each entry as (line number, line) pairs, cut only at an empty line, line ends as LF."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    entry = []
    for number, line in enumerate(lines + [""], 1):
        if line:
            entry.append((number, line))
            continue
        if entry:
            yield entry
        entry = []


def broken_strings(text, source):
    """Yield (line, string id, problem, Kodi's effect or None) per broken field in the text."""
    for entry in _entries(text):
        yield from _entry_faults(entry, source)


def header_fault(text):
    """Line where Kodi refuses the file: a string id or plural in the first entry with a msgid."""
    for entry in _entries(text):
        if any(line.startswith("msgid ") for _, line in entry):
            return next((number for number, line in entry
                         if _STRING_ID.match(line) or line.startswith("msgid_plural ")), None)
    return None


def _entry_faults(entry, source):
    """Faults of one empty-line-separated entry, each field reported at its first bad line."""
    string_id, later_ids, fields = _entry_fields(entry)
    for number, later_id in later_ids:
        # Kodi keeps the first string id of an entry and never loads a later one
        yield number, later_id, "merged", "empty" if source else "english"
    # Kodi reads msgid for the source language, msgstr and msgid for a translation
    wanted = ("msgid",) if source else ("msgid", "msgstr")
    for name, parts in fields:
        effects = _stop_effects(source, name, string_id is not None and name in wanted)
        yield from _field_faults(parts, string_id, effects)


def _entry_fields(entry):
    """An entry's string id, later ids as (line, id), and each field's first copy with its lines."""
    string_id, later_ids, fields, current = None, [], [], None
    for number, line in entry:
        found = _STRING_ID.match(line)
        if found and string_id is None:
            string_id = found.group(1)
        elif found:
            later_ids.append((number, found.group(1)))
        found = _FIELD.match(line)
        if found:
            # Kodi reads the first copy of a field; the text after exactly one space is the string
            current = None if any(name == found.group(1) for name, _ in fields) else (
                found.group(1), [(number, found.group(2), line[len(found.group(1)) + 1:])])
            if current:
                fields.append(current)
        elif line.startswith('"') and current:
            current[1].append((number, line, line))
    return string_id, later_ids, fields


def _stop_effects(source, name, read_by_kodi):
    """Kodi's effects when its field read stops after some text and before any, None for none."""
    if not read_by_kodi:
        return None, None
    if source:
        return "cut", "empty"
    if name == "msgstr":
        return "cut", "english"
    return "english", None


def _field_faults(parts, string_id, effects):
    """Faults of one field's lines: where Kodi's read stops, else the first line it cannot parse."""
    read, stopped = "", False
    for number, value, as_kodi in parts:
        problem = _string_fault(value) if value.startswith('"') else "unclosed"
        if not stopped and not (len(as_kodi) > 1 and as_kodi[0] == as_kodi[-1] == '"'):
            stopped = True
            effect = effects[0] if read else effects[1]
            if effect:
                yield number, string_id, problem or "spaces", effect
                return
        if problem not in (None, "spaces"):
            yield number, string_id, problem, None
            return
        if not stopped:
            read += as_kodi[1:-1]


def get_po_file(po_file_path):
    """Get the parsed PO file, or None when it fails to parse."""
    try:
        return pofile(po_file_path)
    except Exception:
        logger.error("Error in %s", po_file_path, exc_info=True)
        return None


def create_new_po_file(path=None):
    """Create an unsaved PO file with a dated gettext header."""
    po_file = polib.POFile(fpath=path)
    mail = ""
    actual_date = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
    po_file.metadata = {
        'Project-Id-Version': '1.0',
        'Report-Msgid-Bugs-To': '%s' % mail,
        'POT-Creation-Date': actual_date,
        'PO-Revision-Date': actual_date,
        'Last-Translator': 'you <%s>' % mail,
        'Language-Team': 'English <%s>' % mail,
        'MIME-Version': '1.0',
        'Content-Type': 'text/plain; charset=utf-8',
        'Content-Transfer-Encoding': '8bit',
    }
    return po_file


def label_index(po_file, label_id):
    """Index in the PO file after the id before, else ahead of the first higher id, else last."""
    ids = [int(entry.msgctxt[1:]) if re.fullmatch(r"#\d+", entry.msgctxt or "") else None for entry in po_file]
    if label_id - 1 in ids:
        return len(ids) - ids[::-1].index(label_id - 1)
    return next((i for i, other in enumerate(ids) if other is not None and other > label_id), len(ids))


def add_entry(po_file, entry, index):
    """Add an entry at a place among the file's others, the rest kept byte for byte."""
    lines = _file_lines(po_file)
    before = range(_entry_start(po_file, index, lines))
    # comments below the last string are not part of an entry
    last = next((i for i in reversed(before) if re.match(r"\s*(?:[^#\s]|#~)", lines[i])), None)
    if last is None:
        nl = _line_end(lines[0]) if lines else "\n"
        lines.insert(0, str(entry).replace("\n", nl) + nl)
    else:
        end = _line_end(lines[last])
        nl = end or _line_end(lines[0]) or "\n"
        # Kodi tells entries apart by the empty line between them
        gap = nl if last + 1 < len(lines) and lines[last + 1].rstrip("\r\n") else ""
        text = nl + nl + str(entry).rstrip("\n").replace("\n", nl)
        lines[last] = lines[last][:len(lines[last]) - len(end)] + text + gap + end
    _write_lines(po_file, lines)


def add_occurrence(po_file, entry, path):
    """Add a line naming the path to the entry's occurrences, unless they have it."""
    lines = _file_lines(po_file)
    index = next(i for i, other in enumerate(po_file) if other is entry)
    start, stop = _entry_start(po_file, index, lines), _entry_start(po_file, index + 1, lines)
    first = next(i for i in range(start, stop) if lines[i].lstrip().startswith("msg"))
    named = [i for i in range(start, first) if lines[i].lstrip().startswith("#:")]
    # polib splits a path at its spaces
    if any(name == path for name, _ in entry.occurrences) or any(lines[i].strip() == f"#: {path}" for i in named):
        return
    place = named[-1] + 1 if named else next(
        (i for i in range(start, first) if lines[i].lstrip().startswith(("#,", "#|"))), first)
    lines.insert(place, f"#: {path}{_line_end(lines[place - 1]) or _line_end(lines[first])}")
    _write_lines(po_file, lines)


def _file_lines(po_file):
    """The file's lines as they are on disk, line ends included."""
    with open(po_file.fpath, encoding=po_file.encoding, newline="") as f:
        return f.readlines()


def _entry_start(po_file, index, lines):
    """Where an entry's first line sits among the lines; past the last for a missing entry."""
    return max(po_file[index].linenum - 1, 0) if index < len(po_file) else len(lines)


def _line_end(line):
    """The line's own line end, empty when it has none."""
    return line[len(line.rstrip("\r\n")):]


def _write_lines(po_file, lines):
    """Write the lines back in the file's own encoding."""
    # encoded first, since opening empties the file
    data = "".join(lines).encode(po_file.encoding)
    with open(po_file.fpath, "wb") as f:
        f.write(data)
