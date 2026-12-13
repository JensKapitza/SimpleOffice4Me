"""Lossless format hints and structure models; no foreign-data execution."""
from __future__ import annotations

import codecs
from dataclasses import dataclass
import re
import struct

from .simpleoffice_file_pcm import variants as _pcm_variants
from .simpleoffice_file_ply import vertex_table as _ply_vertex_table
from .simpleoffice_file_sqlite import MAGIC as _SQLITE_MAGIC, variants as _sqlite_variants
from .simpleoffice_file_stl import facets as _stl_facets, variants as _stl_variants
from .simpleoffice_file_tiff import SIGNATURES as _TIFF_SIGNATURES, raster as _tiff_raster

_MODEL = struct.Struct(">4sBBHIIII")
_SPACE = b" \t\r\n\v\f"
_TEXT_RUNS = re.compile(rb"[A-Za-z_]+|[0-9]+|[ \t\r\n]+|[\x80-\xff]+|[^A-Za-z_0-9 \t\r\n\x80-\xff]+")
_KNOWN = (
    (b"\x89PNG\r\n\x1a\n", "PNG"), (b"\xff\xd8\xff", "JPEG"),
    (b"GIF87a", "GIF"), (b"GIF89a", "GIF"), (b"PK\x03\x04", "ZIP/Office"),
    (b"PK\x05\x06", "ZIP"), (b"\x1f\x8b\x08", "GZIP"), (b"7z\xbc\xaf\x27\x1c", "7z"),
    (b"\xfd7zXZ\x00", "XZ"), (b"fLaC", "FLAC"), (b"OggS", "Ogg"),
    (b"%PDF-", "PDF"), (b"\x7fELF", "ELF"), (b"\x28\xb5\x2f\xfd", "Zstandard"),
    (b"II*\0", "TIFF"), (b"MM\0*", "TIFF"), (b"8BPS", "PSD"),
)


@dataclass(frozen=True)
class Grid:
    """A contiguous section of interleaved byte groups with optional row padding."""

    start: int
    rows: int
    cols: int
    stride: int
    group: int

    def valid(self, length: int) -> bool:
        return (0 <= self.start < length and 1 <= self.rows <= 65536 and self.cols > 0 and 1 <= self.group <= 32
                and self.cols * self.group <= self.stride
                and 64 <= self.rows * self.stride <= length - self.start)


def _u16(data, at, endian="little"):
    return int.from_bytes(data[at:at + 2], endian)


def _u32(data, at, endian="little"):
    return int.from_bytes(data[at:at + 4], endian)


def _chunks(data: bytes, endian: str):
    end = _u32(data, 4, endian) + 8
    if not 12 <= end <= len(data):
        return
    at = 12
    for _ in range(128):
        if at + 8 > end:
            break
        size = _u32(data, at + 4, endian)
        start = at + 8
        if start + size > end:
            break
        yield data[at:at + 4], start, size
        at = start + size + size % 2


def _audio(data: bytes, wav: bool) -> Grid | None:
    endian = "little" if wav else "big"
    group = None
    samples = None
    for key, start, size in _chunks(data, endian):
        if wav and key == b"fmt " and size >= 16:
            kind, channels, align, bits = (_u16(data, start + offset) for offset in (0, 2, 12, 14))
            if kind not in (1, 3) or bits not in (8, 16, 24, 32) or align != channels * (bits // 8):
                return None
            group = align
        elif not wav and key == b"COMM" and size >= 18:
            channels, bits = _u16(data, start, endian), _u16(data, start + 6, endian)
            if bits not in (8, 16, 24, 32):
                return None
            group = channels * (bits // 8)
        elif wav and key == b"data":
            samples = start, size
        elif not wav and key == b"SSND" and size >= 8:
            offset = _u32(data, start, endian)
            if offset <= size - 8:
                samples = start + 8 + offset, size - 8 - offset
        if group and samples:
            start, size = samples
            cols = size // group
            return Grid(start, 1, cols, cols * group, group)
    return None


def _bmp(data: bytes) -> Grid | None:
    if len(data) < 54 or _u32(data, 14) < 40 or _u16(data, 26) != 1 or _u32(data, 30) != 0:
        return None
    start, group_bits = _u32(data, 10), _u16(data, 28)
    if start < 14 + _u32(data, 14) or group_bits not in (8, 24, 32):
        return None
    cols = int.from_bytes(data[18:22], "little", signed=True)
    rows = abs(int.from_bytes(data[22:26], "little", signed=True))
    group = group_bits // 8
    return Grid(start, rows, cols, ((cols * group + 3) // 4) * 4, group)


def _pnm(data: bytes) -> Grid | None:
    header = data[:2048]
    at = 2
    fields = []
    for _ in range(3):
        while at < len(header):
            if header[at] in _SPACE:
                at += 1
            elif header[at] == 35:
                while at < len(header) and header[at] not in b"\r\n":
                    at += 1
            else:
                break
        digits = re.match(rb"[0-9]{1,8}(?=[\t\n\v\f\r #])", header[at:])
        if not digits:
            return None
        fields.append(int(digits.group()))
        at += digits.end()
    if at >= len(header) or header[at] not in _SPACE:
        return None
    cols, rows, limit = fields
    at += 2 if header[at:at + 2] == b"\r\n" else 1
    if not 1 <= limit <= 65535:
        return None
    group = (1 if data[1] == 53 else 3) * (1 if limit < 256 else 2)
    return Grid(at, rows, cols, cols * group, group)


def _csv_rows(data: bytes, sep: int, *, partial: bool = False):
    """Yield raw cell bytes and an LF flag, preserving CR in the final cell.

    Quotes, including doubled quotes, and embedded newlines stay in their
    original bytes. Unsupported quoting aborts this model, not the archive.
    Only bounded format probes may ignore a row cut off at the sample edge.
    """
    token = re.compile(b"[\"\r\n" + bytes([sep]) + b"]")
    at, limit = 0, len(data)
    while at < limit:
        row = []
        while True:
            start = at
            if data[at:at + 1] == b'"':
                at += 1
                while True:
                    end = data.find(b'"', at, min(limit, start + 65536))
                    if end < 0:
                        if partial and limit < start + 65536:
                            return
                        raise ValueError("CSV quote")
                    at = end + 1
                    if data[at:at + 1] != b'"':
                        break
                    at += 1
            else:
                matched = token.search(data, at)
                at = matched.start() if matched else limit
            delim = data[at] if at < limit else None
            if partial and delim == 13 and at + 1 == limit:
                return
            if delim == 13 and data[at:at + 2] == b"\r\n":
                at += 1
                delim = 10
            if (delim not in (sep, 10, None) or at - start > 65535 or len(row) == 32):
                raise ValueError("CSV separator or field size")
            row.append(data[start:at])
            if delim != sep:
                yield row, delim == 10
                at += int(delim == 10)
                break
            at += 1


def _csv_type(sample: bytes, *, partial: bool = False) -> str | None:
    for sep, name in ((9, "TSV"), (59, "CSV"), (44, "CSV")):
        try:
            widths = []
            for fields, newline in _csv_rows(sample, sep, partial=partial):
                if not newline:
                    break
                widths.append(len(fields))
                if widths[0] < 2 or widths[-1] != widths[0] or len(widths) == 8:
                    break
            if len(widths) >= 3 and widths[0] >= 2 and len(set(widths)) == 1:
                return name
        except ValueError:
            continue
    return None


def _text_type(data: bytes) -> str | None:
    sample = data[:4096]
    if b"\0" in sample:
        return None
    try:
        # A sampled last UTF-8 code point can be incomplete.
        decoded = codecs.getincrementaldecoder("utf-8")().decode(sample, final=len(data) == len(sample))
    except UnicodeDecodeError:
        return None
    if not decoded or len(decoded) < len(sample) // 4:
        return None
    if sum(ord(c) < 32 and c not in "\t\r\n" for c in decoded) * 50 > len(decoded):
        return None
    start = decoded.lstrip("\ufeff \t\r\n")
    if start.startswith(("{", "[")):
        return "JSON/JSONL"
    if re.match(r"(?:<\?xml\b|<[A-Za-z_:][\w:.-]*(?:\s|>|/))", start):
        return "XML/HTML/SVG"
    return _csv_type(sample, partial=len(sample) < len(data)) or "UTF-8-Text"


_NPY_MAGIC = b"\x93NUMPY"
_NPY_HEADER = re.compile(
    rb"\{'descr': '([<>|])([uifb])([1248])', 'fortran_order': (True|False), "
    rb"'shape': \(([0-9]{1,7}), *(?:([0-9]{1,7}),?)?\), *\} *\n"
)


def _npy_grid(data: bytes) -> Grid | None:
    version = data[6:8]
    if version not in (b"\x01\0", b"\x02\0", b"\x03\0"):
        return None
    prefix = 10 if version == b"\x01\0" else 12
    if len(data) < prefix:
        return None
    length = int.from_bytes(data[8:prefix], "little")
    start = prefix + length
    if not 0 < length <= 4096 or start > len(data) or start % 16:
        return None
    match = _NPY_HEADER.fullmatch(data[prefix:start])
    if not match:
        return None
    endian, kind, width_text, order, first, second = match.groups()
    width = int(width_text)
    if ((endian == b"|") != (width == 1) or (kind == b"b" and width != 1)
            or (kind == b"f" and width == 1)):
        return None
    if second is None:
        rows, cols = 1, int(first)
    elif order == b"True":
        rows, cols = int(second), int(first)  # contiguous Fortran columns
    else:
        rows, cols = int(first), int(second)
    stride = cols * width
    if stride * rows != len(data) - start:
        return None
    grid = Grid(start, rows, cols, stride, width)
    return grid if grid.valid(len(data)) else None


def identify(data: bytes, filename: str = "") -> tuple[str | None, Grid | None]:
    """Inspect signatures and bounded headers, using a filename hint only for binary STL."""
    magic = data[:4]
    if magic == b"RIFF" and data[8:12] == b"WAVE":
        return "WAV", _audio(data, True)
    if magic == b"FORM" and data[8:12] in (b"AIFF", b"AIFC"):
        return "AIFF", _audio(data, False) if data[8:12] == b"AIFF" else None
    if data.startswith(b"BM"):
        return "BMP", _bmp(data)
    if data[:2] in (b"P5", b"P6") and data[2:3] and data[2] in _SPACE:
        return ("PGM" if data[1] == 53 else "PPM"), _pnm(data)
    if magic == b"RIFF" and data[8:12] == b"WEBP":
        return "WebP", None
    if data[4:8] == b"ftyp":
        return "MP4/ISO-BMFF", None
    if data.startswith(b"MZ") and len(data) >= 64:
        at = _u32(data, 60)
        if data[at:at + 4] == b"PE\0\0":
            return "PE", None
    if data.startswith(_NPY_MAGIC):
        return "NPY", _npy_grid(data)
    if data.startswith(_SQLITE_MAGIC):
        return "SQLite", None
    if data[:4] in _TIFF_SIGNATURES:
        shape = _tiff_raster(data)
        return "TIFF", Grid(*shape) if shape else None
    for signature, label in _KNOWN:
        if data.startswith(signature):
            return label, None
    for encodings, width in (((b"\xff\xfe\0\0", b"\0\0\xfe\xff"), 4),
                             ((b"\xff\xfe", b"\xfe\xff"), 2)):
        if data.startswith(encodings):
            cols = (len(data) - width) // width
            return f"UTF-{width * 8}", Grid(width, 1, cols, cols * width, width)
    if data.startswith((b"ply\nformat binary_", b"ply\r\nformat binary_")):
        table = _ply_vertex_table(data)
        if table is None:
            return "PLY", None
        start, vertices, stride = table
        return "PLY", Grid(start, 1, vertices, vertices * stride, stride)
    if filename.lower().endswith(".stl") and _stl_facets(data):
        return "STL", None
    return _text_type(data), None


def _grid_layout(data: bytes, grid: Grid, predictor: int) -> bytes:
    g = grid
    size = g.stride * g.rows
    section = data[g.start:g.start + size]
    tight = g.group * g.cols
    if tight == g.stride:
        pixels, padding = section, b""
    else:
        pixels = b"".join(section[i:i + tight] for i in range(0, size, g.stride))
        padding = b"".join(section[i + tight:i + g.stride] for i in range(0, size, g.stride))
    out = bytearray()
    for channel in range(g.group):
        lane = pixels[channel::g.group]
        if predictor == 1:
            lane = b"".join(row[:1] + bytes((b - a) & 255 for a, b in zip(row, row[1:]))
                            for i in range(0, len(lane), g.cols) if (row := lane[i:i + g.cols]))
        elif predictor == 2:
            lane = lane[:g.cols] + bytes((b - a) & 255 for a, b in zip(lane, lane[g.cols:]))
        out.extend(lane)
    head = _MODEL.pack(b"GRID", predictor, g.group, 0, g.start, g.rows, g.cols, g.stride)
    return head + data[:g.start] + data[g.start + size:] + out + padding


def _text_layout(data: bytes) -> bytes:
    lanes = [bytearray() for _ in range(5)]
    runs = bytearray()
    for m in _TEXT_RUNS.finditer(data):
        value = m.group()
        first = value[0]
        if 65 <= first <= 90 or 97 <= first <= 122 or first == 95:
            kind = 0
        elif 48 <= first <= 57:
            kind = 1
        elif first in b" \t\r\n":
            kind = 2
        elif first >= 128:
            kind = 3
        else:
            kind = 4
        for offset in range(0, len(value), 32):
            runs.append((kind << 5) | (min(32, len(value) - offset) - 1))
        lanes[kind].extend(value)
    return b"TEXT" + struct.pack(">I", len(runs)) + runs + b"".join(lanes)


def _delimited_layout(data: bytes, kind: str) -> bytes | None:
    for sep in (9,) if kind == "TSV" else (59, 44):
        sizes, cells = [], []
        rows, trailing = 0, False
        try:
            for fields, trailing in _csv_rows(data, sep):
                if not rows:
                    if len(fields) < 2:
                        break
                    sizes = [bytearray() for _ in fields]
                    cells = [bytearray() for _ in fields]
                if len(fields) != len(sizes) or rows >= 65536:
                    rows = 0
                    break
                for column, cell in enumerate(fields):
                    sizes[column].extend(struct.pack(">H", len(cell)))
                    cells[column].extend(cell)
                rows += 1
        except ValueError:
            continue
        if rows >= 3:
            return struct.pack(">4sBBHI", b"COLS", sep, len(sizes), trailing, rows) + b"".join(sizes + cells)
    return None


def variants(data: bytes, label: str | None, grid: Grid | None):
    if label == "STL":
        yield from _stl_variants(data)
    if label == "SQLite":
        yield from _sqlite_variants(data)
    if label == "WAV" and grid is not None and grid.valid(len(data)):
        yield from _pcm_variants(data, _chunks(data, "little"))
    if grid is not None and grid.valid(len(data)):
        for mode, name in enumerate(("Byte-Spuren", "Nachbar-Differenz", "Zeilen-Differenz")):
            if mode != 2 or grid.rows > 1:
                if mode != 1 or grid.cols > 1:
                    yield name, _grid_layout(data, grid, mode)
    elif label in {"UTF-8-Text", "JSON/JSONL", "XML/HTML/SVG", "CSV", "TSV"} and len(data) >= 256:
        yield "Zeichen-Spuren", _text_layout(data)
        if label in {"CSV", "TSV"}:
            columns = _delimited_layout(data, label)
            if columns is not None:
                yield "Feld-Spuren", columns
