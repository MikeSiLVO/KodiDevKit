"""Image metadata helpers using only the Python standard library."""

from __future__ import annotations

import functools
import os
import re
import struct
import zlib
from typing import Iterator, List, Tuple

_InfoList = List[Tuple[str, str]]


def _image_kind(head: bytes) -> str | None:
    """Image format read from the file header, None when unrecognized."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if head[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if head[:2] == b"BM":
        return "bmp"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return "tiff"
    return None


def get_image_info(fname: str) -> _InfoList:
    """Get an image's type, dimensions and size as (key, value) pairs, empty when unreadable."""
    if not fname:
        return []
    try:
        stat = os.stat(fname)
    except (OSError, ValueError):
        return []
    return _read_image_info(fname, stat.st_mtime_ns, stat.st_size)


@functools.lru_cache(maxsize=128)
def _read_image_info(fname: str, mtime_ns: int, size_bytes: int) -> _InfoList:
    """Read the image's info, cached per version of the file on disk."""
    info: _InfoList = []

    try:
        with open(fname, "rb") as fh:
            # room for a PGM header with comments
            head = fh.read(2048)
            kind = _image_kind(head)

            if kind == "png":
                # IHDR width and height
                width, height = struct.unpack(">II", head[16:24])
                info = [("Type", "png"), ("Dimensions", f"{width}x{height}")]

            elif kind == "gif":
                # logical screen width and height
                width, height = struct.unpack("<HH", head[6:10])
                info = [("Type", "gif"), ("Dimensions", f"{width}x{height}")]

            elif kind == "jpeg":
                fh.seek(0)
                width, height = _read_jpeg_size(fh)
                fh.seek(0)
                progressive = _is_jpeg_progressive(fh)
                info = [
                    ("Type", "jpeg"),
                    ("Dimensions", f"{width}x{height}"),
                    ("Progressive", str(progressive)),
                ]

            elif kind == "bmp":
                fh.seek(0)
                width, height, bpp = _read_bmp_header(fh)
                info = [
                    ("Type", "bmp"),
                    ("Dimensions", f"{width}x{height}"),
                    ("Depth", str(bpp)),
                ]

            else:
                pgm = _match_pgm_header(head)
                if pgm:
                    width, height, maxval = pgm
                    info = [
                        ("Type", "pgm"),
                        ("Dimensions", f"{width}x{height}"),
                        ("Maxval", str(maxval)),
                    ]
                elif kind:
                    info = [("Type", str(kind))]
                else:
                    info = []

    except Exception:
        return []

    units = ("B", "KB", "MB")
    size = float(size_bytes)
    u = 0
    while size >= 1024 and u < len(units) - 1:
        size /= 1024.0
        u += 1
    if u == 0:
        info.append(("FileSize", f"{size_bytes} b"))
    else:
        info.append(("FileSize", f"{size:.1f} {units[u]}"))

    return info


def _match_pgm_header(head: bytes) -> Tuple[int, int, int] | None:
    """Parse a P5 PGM header, comments allowed, into (width, height, maxval); None if no match."""
    m = re.search(
        rb"(^P5\s+(?:#.*[\r\n])*\s*"
        rb"(\d+)\s+(?:#.*[\r\n])*\s*"
        rb"(\d+)\s+(?:#.*[\r\n])*\s*"
        rb"(\d+)\s)",
        head,
        flags=re.MULTILINE,
    )
    if not m:
        return None
    width = int(m.group(2))
    height = int(m.group(3))
    maxval = int(m.group(4))
    return width, height, maxval


def _read_bmp_header(fh) -> Tuple[int, int, int]:
    """Return (width, height, bits_per_pixel) from an open BMP file object."""
    fh.seek(0)
    header = fh.read(54)
    if len(header) < 54 or header[:2] != b"BM":
        raise ValueError("Not a BMP file")
    # Width @ 0x12, Height @ 0x16 (signed int), BitsPerPixel @ 0x1C (unsigned short).
    width, height = struct.unpack("<ii", header[18:26])
    bpp = struct.unpack("<H", header[28:30])[0]
    return width, height, bpp


def _jpeg_markers(fh) -> Iterator[int]:
    """Yield each JPEG marker after SOI until EOI, fill bytes and restart markers skipped."""
    fh.seek(0)
    if fh.read(2) != b"\xff\xd8":  # SOI
        raise ValueError("Not a JPEG file")

    while True:
        b = fh.read(1)
        if not b:
            raise ValueError("Unexpected EOF in JPEG")
        if b != b"\xff":
            continue

        marker = fh.read(1)
        while marker == b"\xff":
            marker = fh.read(1)
        if not marker:
            raise ValueError("Truncated JPEG")
        m = marker[0]

        # Restart markers have no length.
        if 0xD0 <= m <= 0xD7:
            continue
        if m == 0xD9:  # EOI
            return
        yield m


def _jpeg_segment_length(fh) -> int:
    """Read the two-byte length after a segment marker; the length counts those two bytes."""
    seg_len_bytes = fh.read(2)
    if len(seg_len_bytes) != 2:
        raise ValueError("Truncated JPEG segment")
    return struct.unpack(">H", seg_len_bytes)[0]


def _read_jpeg_size(fh) -> Tuple[int, int]:
    """Read (width, height) from the JPEG frame header."""
    for m in _jpeg_markers(fh):
        seg_len = _jpeg_segment_length(fh)
        if m in (0xC0, 0xC1, 0xC2, 0xC3):  # SOF0..SOF3
            # Precision (1), Height(2), Width(2), Components(1)...
            sof = fh.read(5)
            if len(sof) != 5:
                raise ValueError("Truncated SOF segment")
            height, width = struct.unpack(">HH", sof[1:5])
            return width, height
        fh.seek(seg_len - 2, os.SEEK_CUR)
    raise ValueError("No frame header found")


def _is_jpeg_progressive(fh) -> bool:
    """Whether the open JPEG is progressive, False when unreadable; file position kept."""
    pos = fh.tell()
    try:
        for m in _jpeg_markers(fh):
            if m in (0xC0, 0xC2):  # SOF0 baseline, SOF2 progressive
                return m == 0xC2
            fh.seek(_jpeg_segment_length(fh) - 2, os.SEEK_CUR)
        return False
    except ValueError:
        return False
    finally:
        fh.seek(pos)


# PNG color type and bit depth the add-on checker's image reader opens as RGBA, to channel count
_RGBA_READ = {(6, 8): 4, (6, 16): 4, (4, 16): 2}
# Adam7 passes as x start, y start, x step, y step
_ADAM7 = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4), (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2))


def has_transparent_pixels(fname: str) -> bool | None:
    """True when a PNG read as RGBA has any transparent pixel; False if none has, else None."""
    chunks = _png_header_and_data(fname)
    if chunks is None:
        return None
    header, data = chunks
    width, height, depth, color, _, _, interlace = header
    channels = _RGBA_READ.get((color, depth))
    if channels is None:
        return None
    sample = depth // 8
    pixel = channels * sample
    passes = _png_passes(width, height, interlace)
    size = sum(h * (1 + w * pixel) for w, h in passes)
    try:
        raw = zlib.decompressobj().decompress(b"".join(data), size)
    except zlib.error:
        return None
    if len(raw) < size:
        return None
    return _rows_transparent(raw, passes, channels, sample)


def _png_header_and_data(fname: str):
    """The PNG's IHDR fields and IDAT bodies up to IEND; None if unreadable or without IHDR."""
    try:
        with open(fname, "rb") as fh:
            if fh.read(8) != b"\x89PNG\r\n\x1a\n":
                return None
            header, data = None, []
            while True:
                length, kind = struct.unpack(">I4s", fh.read(8))
                body = fh.read(length + 4)[:length]
                if kind == b"IHDR":
                    header = struct.unpack(">IIBBBBB", body)
                elif kind == b"IDAT":
                    data.append(body)
                elif kind == b"IEND":
                    break
    except (OSError, struct.error):
        return None
    return None if header is None else (header, data)


def _png_passes(width: int, height: int, interlace: int) -> List[Tuple[int, int]]:
    """Width and height of each non-empty pass: seven Adam7 passes when interlaced, else one."""
    if interlace:
        passes = [((width - x + dx - 1) // dx, (height - y + dy - 1) // dy) for x, y, dx, dy in _ADAM7]
    else:
        passes = [(width, height)]
    return [(w, h) for w, h in passes if w > 0 and h > 0]


def _rows_transparent(raw: bytes, passes, channels: int, sample: int) -> bool | None:
    """True when a row's alpha is not fully opaque; None at an unknown filter, else False."""
    pixel = channels * sample
    pos = 0
    for w, h in passes:
        stride = 1 + w * pixel
        for y in range(h):
            row = raw[pos:pos + stride]
            pos += stride
            if row[0] > 4:
                return None
            # high byte of each alpha sample, all an 8-bit reading keeps
            if row[1 + (channels - 1) * sample::pixel] != _opaque_alphas(row[0], y > 0, w):
                return True
    return False


@functools.lru_cache(maxsize=16)
def _opaque_alphas(filter_type: int, below_row: bool, count: int) -> bytes:
    """Filtered alpha bytes of a row whose pixels, and every one before them, are fully opaque."""
    up = 255 if below_row else 0
    first = (255 - _png_predictor(filter_type, 0, up, 0)) & 255
    rest = (255 - _png_predictor(filter_type, 255, up, up)) & 255
    return bytes((first,)) + bytes((rest,)) * (count - 1)


def _png_predictor(filter_type: int, left: int, up: int, up_left: int) -> int:
    """Value the PNG filter type predicts a byte from its left, upper and upper-left neighbors."""
    if filter_type == 1:
        return left
    if filter_type == 2:
        return up
    if filter_type == 3:
        return (left + up) // 2
    if filter_type == 4:
        guess = left + up - up_left
        near_left, near_up, near_corner = abs(guess - left), abs(guess - up), abs(guess - up_left)
        if near_left <= near_up and near_left <= near_corner:
            return left
        return up if near_up <= near_corner else up_left
    return 0
