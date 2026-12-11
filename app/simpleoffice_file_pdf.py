"""Reorder PDF LZW code bits without decoding PDF objects or expanding LZW."""
from __future__ import annotations

import re
import struct

HEADER = struct.Struct(">4sB3xIIIII")
RECORD = struct.Struct(">III")
_LIMIT_RECORDS = 4096
_MAX_OBJECT_STARTS = 16384
_MAX_HEADER = 2048
_OBJECT = re.compile(rb"(?m)^[\t ]*\d{1,10}[\t ]+\d{1,5}[\t ]+obj[\t ]*\r?$")
_STREAM = re.compile(rb"\bstream(?:\r\n|\n|\r)")
_END = re.compile(rb"(?:\r\n|\r|\n)?endstream[\t \r\n]+endobj\b")
_FILTER = re.compile(rb"/Filter[\t \r\n]*/LZWDecode(?=[\t \r\n/>])")
_LENGTH = re.compile(rb"/Length[\t \r\n]+([0-9]{1,8})(?=[\t \r\n/>])")
_PARAM = re.compile(rb"/(?:DecodeParms|DP|F|FFilter|FDecodeParms)\b")


def _codes(data: bytes):
    """Split PDF EarlyChange=1 codes, preserving the bits after the EOD."""
    acc = bits = 0
    width, next_code, first = 9, 258, True
    low, high = bytearray(), bytearray()
    for pos, byte in enumerate(data):
        acc = (acc << 8) | byte
        bits += 8
        while bits >= width:
            bits -= width
            code = acc >> bits
            acc &= (1 << bits) - 1
            if (not low and code != 256) or code > next_code or (first and code > 257):
                return None
            low.append(code & 255)
            high.append(code >> 8)
            if code == 257:
                return low, high, (bytes([acc]) if bits else b"") + data[pos + 1:]
            if code == 256:
                width, next_code, first = 9, 258, True
            elif first:
                first = False
            elif next_code < 4096:
                next_code += 1
                if width < 12 and next_code == (1 << width) - 1:
                    width += 1
    return None


def _streams(data: bytes):
    """Recognize only bounded direct-length PDF dictionaries with a single LZW filter."""
    tail = 0
    for index, obj in enumerate(_OBJECT.finditer(data)):
        if index >= _MAX_OBJECT_STARTS:
            break
        if obj.start() < tail:
            continue
        header = data[obj.end():obj.end() + _MAX_HEADER]
        marker = _STREAM.search(header)
        if not marker:
            continue
        dictionary = header[:marker.start()].strip()
        if (not dictionary.startswith(b"<<") or not dictionary.endswith(b">>")
                or dictionary.count(b"<<") != 1 or dictionary.count(b">>") != 1
                or b"endobj" in dictionary or _PARAM.search(dictionary)
                or len(re.findall(rb"/Filter\b", dictionary)) != 1 or not _FILTER.search(dictionary)):
            continue
        lengths = list(_LENGTH.finditer(dictionary))
        if len(lengths) != 1 or re.match(rb"\s+[0-9]+\s+R\b", dictionary[lengths[0].end():]):
            continue
        length = int(lengths[0].group(1))
        start = obj.end() + marker.end()
        if length < 64 or start + length > len(data):
            continue
        if not _END.match(data, start + length, min(start + length + 48, len(data))):
            continue
        tail = start + length
        parsed = _codes(data[start:tail])
        if parsed is not None:
            yield start, tail, parsed


def _bitplanes(values: bytes) -> bytes:
    stride = (len(values) + 7) // 8
    out = bytearray(stride * 4)
    for index, value in enumerate(values):
        for bit in range(4):
            out[bit * stride + index // 8] |= ((value >> bit) & 1) << (7 - index % 8)
    return bytes(out)


def variants(data: bytes):
    """Yield byte lanes, nibble lanes and bit planes for the same recognized streams."""
    if not data.startswith(b"%PDF-") or b"/LZWDecode" not in data:
        return
    gaps, low, high, tails, meta = bytearray(), bytearray(), bytearray(), bytearray(), bytearray()
    last, count = 0, 0
    for start, end, (lo, hi, tail) in _streams(data):
        if count == _LIMIT_RECORDS:
            break
        meta.extend(RECORD.pack(start - last, len(lo), len(tail)))
        gaps.extend(data[last:start])
        low.extend(lo)
        high.extend(hi)
        tails.extend(tail)
        last, count = end, count + 1
    if not count:
        return
    gaps.extend(data[last:])
    nibble = bytes((a << 4) | b for a, b in zip(high[::2], high[1::2] + b"\x00"))
    for kind, encoded in enumerate((bytes(high), nibble, _bitplanes(high))):
        head = HEADER.pack(b"LZWP", kind, count, len(gaps), len(low), len(encoded), len(tails))
        yield kind, head + meta + gaps + low + encoded + tails
