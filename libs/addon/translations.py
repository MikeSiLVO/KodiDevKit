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
