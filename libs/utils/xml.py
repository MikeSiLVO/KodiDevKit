"""Cached XML parsing, with a tag-balance pass that locates the real error line."""

import os
import re
import time
import logging
from bisect import bisect_right
from lxml import etree as ET
from lxml.etree import XMLSyntaxError

logger = logging.getLogger(__name__)
if not logger.handlers:
    logger.addHandler(logging.NullHandler())
logger.propagate = True

PARSER = ET.XMLParser(remove_blank_text=True, remove_comments=True, remove_pis=True,
                      resolve_entities=False, no_network=True, load_dtd=False)
FILE_PREVIEW_SIZE = 50_000

last_xml_errors = []
tolerated_xml_errors = {}
_xml_parse_cache = {}
_tag_start_cache = {}

_ENTITY = re.compile(r"&(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);")
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_DECLARATION = re.compile(r"<\?xml\s")
_START_TAG = re.compile(r"""<[A-Za-z_][\w:.-]*(?:\s+[^\s=/>]+\s*=\s*(?:"[^"]*"|'[^']*'))*\s*/?>""")
# a comment body stops at its first "-->", or one match runs on into the next element
_COMMENT_ONLY = re.compile(r"""(?P<start><(?P<tag>[A-Za-z_][\w:.-]*)(?:\s+[^\s=/>]+\s*=\s*(?:"[^"]*"|'[^']*'))*\s*>)"""
                           r"(?:\s*<!--(?:(?!-->).)*-->)+\s*</(?P=tag)\s*>", re.DOTALL)
_NOT_BRACKET = re.compile(r"[^()\[\]]+")

_PARSE_MESSAGES = (
    (re.compile(r"(?:EntityRef: expecting ';'|xmlParseEntityRef: no name)$"),
     "Unescaped '&', write '&amp;'; Kodi drops a bare '&'"),
    (re.compile(r"Entity '([^']*)' not defined$"),
     "Unknown entity '&{0};', Kodi drops the '&'; write '&amp;' for a literal '&'"),
    (re.compile(r"StartTag: invalid element name$"),
     "Unescaped '<', write '&lt;'; Kodi cannot load the file"),
    (re.compile(r"error parsing attribute name$"),
     "Broken tag or unescaped '<'; write '&lt;' for a literal '<'"),
    (re.compile(r"Unescaped '<' not allowed in attributes values$"),
     "Unescaped '<' in an attribute, write '&lt;'"),
    (re.compile(r"attributes construct error$"),
     "Broken attribute, a quote inside the value ends it early; write '&quot;' or '&apos;'"),
    (re.compile(r"Sequence ']]>' not allowed in content$"),
     "Unescaped ']]>' in text, write ']]&gt;'"),
    (re.compile(r"XML declaration allowed only at the start of the document$"),
     "Text before <?xml, the declaration has to open the file"),
    (re.compile(r"Double hyphen within comment"),
     "'--' inside a comment, XML does not allow it"),
)


def _parse_xml_file(xml_file):
    """Parse a file into its root, recording any error; Kodi-tolerated faults still load."""
    try:
        root = ET.parse(xml_file, PARSER).getroot()
        tolerated_xml_errors.pop(xml_file, None)
        return root
    except XMLSyntaxError as e:
        error = _syntax_error(xml_file, e)
    except Exception:
        logger.exception("Unexpected error parsing %s", xml_file)
        return None

    root = _parse_as_tinyxml(xml_file)
    if root is not None:
        tolerated_xml_errors[xml_file] = error
        return root
    logger.error("Parse error in %s (line %d): %s", os.path.basename(xml_file), error["line"],
                 error["message"])
    last_xml_errors[:] = [error]
    return None


def _syntax_error(xml_file, e):
    """The parse error as {message, line, file}, in plain words and at the line to fix."""
    line = getattr(e, "position", (0, 0))[0]
    message = re.sub(r"\sline\s\d+(?:,\scolumn\s\d+)?", "", e.msg, flags=re.IGNORECASE).strip()
    message = message.rstrip(" ,")
    for pattern, plain in _PARSE_MESSAGES:
        found = pattern.match(message)
        if found:
            return {"message": plain.format(*found.groups()), "line": line, "file": xml_file}
    # the tag-balance pass finds the real line; lxml reports where it gave up
    better = _check_tag_balance(xml_file)
    if better:
        return {"message": better["message"], "line": better["line"], "file": xml_file}
    return {"message": message, "line": line, "file": xml_file}


def _parse_as_tinyxml(xml_file):
    """Root of the file with its Kodi-tolerated faults rewritten, None when others remain."""
    try:
        with open(xml_file, "rb") as f:
            text = f.read().decode("utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return None
    rewritten = _as_tinyxml(text)
    if rewritten == text:
        return None
    try:
        return ET.fromstring(rewritten.encode("utf-8"), PARSER)
    except XMLSyntaxError:
        return None


def _as_tinyxml(text):
    """Rewrite faults Kodi's parser forgives: stray '&', late <?xml dropped; '<', ']]>' escaped."""
    out = []
    lead = re.match(r"\s+(?=<\?xml)", text)
    i = lead.end() if lead else 0
    if lead:
        out.append("\n" * lead.group().count("\n"))
    n = len(text)
    while i < n:
        if text.startswith("<!--", i):
            i = _copy_comment(text, i, out)
        elif text.startswith("<!", i) or text.startswith("<?", i):
            i = _copy_markup(text, i, out)
        elif text[i] == "<":
            i = _copy_tag(text, i, out)
        elif text[i] == "&" and not _ENTITY.match(text, i):
            i += 1
        elif text.startswith("]]>", i):
            out.append("]]&gt;")
            i += 3
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def _copy_comment(text, i, out):
    """Copy the comment at the index as its line breaks alone, unclosed as is; index after."""
    end = text.find("-->", i + 4)
    if end == -1:
        out.append(text[i:])
        return len(text)
    out.append("<!--" + "\n" * text.count("\n", i, end) + "-->")
    return end + 3


def _copy_markup(text, i, out):
    """Copy the CDATA, <!...> or <?...> at the index, a late <?xml blanked; index after."""
    closer = "]]>" if text.startswith("<![CDATA[", i) else ">"
    end = text.find(closer, i + 2)
    if end == -1:
        out.append(text[i:])
        return len(text)
    piece = text[i:end + len(closer)]
    # a declaration after anything else would fail the strict parse
    if _DECLARATION.match(piece) and any(out):
        piece = "\n" * piece.count("\n")
    out.append(piece)
    return end + len(closer)


def _copy_tag(text, i, out):
    """Copy the tag at the index into the output with its values fixed; index after the tag."""
    quote = None
    j = i
    while j < len(text):
        ch = text[j]
        if quote:
            if ch == quote:
                quote = None
                out.append(ch)
            elif ch == "<":
                out.append("&lt;")
            elif ch != "&" or _ENTITY.match(text, j):
                out.append(ch)
        else:
            out.append(ch)
            if ch in "\"'":
                quote = ch
            elif ch == ">" and j > i:
                return j + 1
        j += 1
    return j


def parse_error_issue(xml_file):
    """Error row for a file that failed to parse or loaded only once its faults were rewritten."""
    err = tolerated_xml_errors.get(xml_file) or next(
        (e for e in last_xml_errors if e["file"] == xml_file), None)
    reason = err["message"] if err else "file could not be parsed"
    return {
        "message": f"XML parse error: {reason}",
        "line": err["line"] if err else 1,
        "file": xml_file,
        "severity": "error",
        "type": "XML",
        "rule": "xml.parse-error",
        "subject": reason,
    }


def _extract_type_attr(text, attr_start, attr_end):
    """Extract the type attribute inside the tag span, empty when it has none."""
    idx = text.find('type=', attr_start, attr_end)
    if idx == -1:
        return ""
    q = idx + 5
    if q < attr_end and text[q] in ('"', "'"):
        quote = text[q]
        end = text.find(quote, q + 1, attr_end)
        if end != -1:
            return text[q + 1:end]
    return ""


def _check_tag_balance(xml_file):
    """Check tag balance: first fault as {message, line}; None when all match or unreadable."""
    try:
        with open(xml_file, 'r', encoding='utf-8', errors='replace') as f:
            text = f.read()
    except Exception:
        return None
    return _TagBalance(text).first_fault()


_SKIPPED =(("<!--", "-->", "Unterminated comment"),
            ("<![CDATA[", "]]>", "Unterminated CDATA section"),
            ("<?", "?>", "Unterminated processing instruction"))

_NAME_END = (' ', '\t', '\n', '\r', '>', '/')


class _TagBalance:
    """Scanner pairing each opening tag with its closing one, counting lines as it goes."""

    def __init__(self, text):
        self.text = text
        self.pos = 0
        self.line = 1
        self.stack = []

    def first_fault(self):
        """The first unbalanced or unterminated markup as {message, line}; None when all match."""
        while self.pos < len(self.text):
            if self.text[self.pos] != '<':
                if self.text[self.pos] == '\n':
                    self.line += 1
                self.pos += 1
                continue
            fault = self._markup()
            if fault:
                return fault
        if self.stack:
            open_name, open_line, _ = self.stack[-1]
            return {"message": f"Unclosed <{open_name}> at end of file", "line": open_line}
        return None

    def _markup(self):
        """Move past the markup at the position; a fault when it breaks the balance."""
        for opener, closer, message in _SKIPPED:
            if self.text.startswith(opener, self.pos):
                return self._skip(len(opener), closer, message)
        if self.text.startswith('</', self.pos):
            return self._close_tag()
        return self._open_tag()

    def _skip(self, start, closer, message):
        """Skip a comment, CDATA section or instruction; the fault when it never ends."""
        end = self.text.find(closer, self.pos + start)
        if end == -1:
            return {"message": message, "line": self.line}
        end += len(closer)
        self.line += self.text.count('\n', self.pos, end)
        self.pos = end
        return None

    def _close_tag(self):
        """Pop the tag a closing tag ends; a fault when it is unterminated or not the innermost."""
        start_line = self.line
        end = self.text.find('>', self.pos + 2)
        if end == -1:
            return {"message": "Unterminated closing tag", "line": self.line}
        self.line += self.text.count('\n', self.pos, end + 1)
        name = self.text[self.pos + 2:end].strip()
        self.pos = end + 1
        if not self.stack:
            return {"message": f"Unexpected closing tag </{name}>", "line": start_line}
        open_name, open_line, _ = self.stack[-1]
        if name != open_name:
            return {"message": f"Unclosed <{open_name}> (expected </{open_name}>, got </{name}>)",
                    "line": open_line}
        self.stack.pop()
        return None

    def _open_tag(self):
        """Push an opening tag; a fault when it never ends or is a control in a non-group one."""
        text, start_line = self.text, self.line
        name_end = self.pos + 1
        while name_end < len(text) and text[name_end] not in _NAME_END:
            name_end += 1
        name = text[self.pos + 1:name_end]
        if not name or not name[0].isalpha():
            self.pos = name_end
            return None
        end = self._tag_end(name_end)
        if end >= len(text):
            return {"message": f"Unterminated tag <{name}>", "line": start_line}
        self.pos = end + 1
        if end > 0 and text[end - 1] == '/':
            return None
        type_attr = ""
        if name == "control":
            type_attr = _extract_type_attr(text, name_end, end)
            fault = self._nested_control_fault()
            if fault:
                return fault
        self.stack.append((name, start_line, type_attr))
        return None

    def _tag_end(self, start):
        """Index of the '>' ending a tag, or past the text; counts the lines up to it."""
        text, k = self.text, start
        # attribute values may hold > or a newline
        while k < len(text):
            if text[k] in ('"', "'"):
                quote = text[k]
                k += 1
                while k < len(text) and text[k] != quote:
                    if text[k] == '\n':
                        self.line += 1
                    k += 1
            elif text[k] == '>':
                break
            elif text[k] == '\n':
                self.line += 1
            k += 1
        return k

    def _nested_control_fault(self):
        """Fault for a control opened inside a typed control that is not a group type."""
        if self.stack and self.stack[-1][0] == "control" and self.stack[-1][2]:
            top_type = self.stack[-1][2]
            # only the group types nest controls
            if top_type not in ("group", "grouplist", "groupmask"):
                return {"message": f"Unclosed <control type=\"{top_type}\">", "line": self.stack[-1][1]}
        return None


def get_root_from_file(xml_file):
    """Get a file's root node, cached on mtime and size; None when it cannot be parsed."""
    if not os.path.isfile(xml_file):
        # callers pass XML strings by mistake, so do not log the whole value
        preview = repr(xml_file)[:80]
        logger.debug("get_root_from_file: not a file path: %s...", preview)
        return None

    try:
        stat_info = os.stat(xml_file)
        mtime = stat_info.st_mtime
        size = stat_info.st_size
    except OSError:
        mtime = 0
        size = 0

    cached_mtime, cached_size, cached_root = _xml_parse_cache.get(xml_file, (None, None, None))
    if cached_mtime == mtime and cached_size == size and cached_root is not None:
        return cached_root

    start_time = time.time()

    root = _parse_xml_file(xml_file)

    parse_duration = time.time() - start_time
    if root is not None:
        _xml_parse_cache[xml_file] = (mtime, size, root)
        if parse_duration > 0.1:
            logger.debug("get_root_from_file SUCCESS: file=%s duration=%.3fs", os.path.basename(xml_file), parse_duration)
    else:
        logger.warning("get_root_from_file FAILED: file=%s duration=%.3fs", os.path.basename(xml_file), parse_duration)

    return root


def blank_xml_comments(content):
    """Blank out `<!-- ... -->`, keeping every newline."""
    return _COMMENT.sub(lambda m: "\n" * m.group(0).count("\n"), content)


def comment_only_lines(xml_file):
    """Source lines of the elements whose only content is comments, which parsing leaves empty."""
    try:
        with open(xml_file, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return frozenset()
    return frozenset(text.count("\n", 0, match.end("start")) + 1 for match in _COMMENT_ONLY.finditer(text))


def tag_start_line(xml_file, line):
    """Opening line of the tag that ends on the line, unless another opens there; else the line."""
    try:
        stat = os.stat(xml_file)
    except OSError:
        return line
    key = (stat.st_mtime_ns, stat.st_size)
    cached = _tag_start_cache.get(xml_file)
    if cached is None or cached[0] != key:
        cached = (key, _tag_start_lines(xml_file))
        _tag_start_cache[xml_file] = cached
    return cached[1].get(line, line)


def _tag_start_lines(xml_file):
    """First line of each start tag spanning lines, by its last, unless another tag opens there."""
    try:
        with open(xml_file, encoding="utf-8", errors="replace") as f:
            text = blank_xml_comments(f.read())
    except OSError:
        return {}
    newlines = [m.start() for m in re.finditer("\n", text)]
    spans, opened = {}, set()
    for match in _START_TAG.finditer(text):
        first = bisect_right(newlines, match.start()) + 1
        last = bisect_right(newlines, match.end() - 1) + 1
        opened.add(first)
        if last > first:
            spans[last] = first
    return {last: first for last, first in spans.items() if last not in opened}


def check_brackets(label):
    """True when every round and square bracket in the text is closed by its own kind, in order."""
    stack = []
    for c in _NOT_BRACKET.sub("", label):
        if c in "([":
            stack.append(c)
        elif not stack or stack.pop() != ("(" if c == ")" else "["):
            return False
    return not stack


def param_value(param, value_attr):
    """Value of one <param>, the attribute before the text."""
    value = param.get(value_attr)
    if value is None:
        value = (param.text or "").strip()
    return value


def get_params(include, value_attr):
    """Get an include's named <param> values; the first of each name wins."""
    params = {}
    for param in include.findall("param"):
        name = param.get("name")
        if name and name not in params:
            params[name] = param_value(param, value_attr)
    return params


def file_needs_expansion(path, max_bytes=FILE_PREVIEW_SIZE):
    """True when the file's first bytes hold an include or a $PARAM, so it may need resolving."""
    try:
        with open(path, 'r', encoding='utf-8', errors='ignore') as f:
            content = f.read(max_bytes)
            return '$PARAM[' in content or '<include' in content
    except Exception:
        # unreadable, so assume it needs the pass
        return True


def tree_needs_expansion(root):
    """True when a parsed tree holds an include or a dynamic value, so it may need resolving."""
    if root is None:
        return False

    if root.find('.//include') is not None:
        return True

    dynamic_patterns = ('$param', '$var', '$constant', '$exp')

    for elem in root.iter():
        if elem.text:
            text_lower = elem.text.casefold()
            if any(pattern in text_lower for pattern in dynamic_patterns):
                return True

        for attr_value in elem.attrib.values():
            if attr_value:
                value_lower = attr_value.casefold()
                if any(pattern in value_lower for pattern in dynamic_patterns):
                    return True

    return False
