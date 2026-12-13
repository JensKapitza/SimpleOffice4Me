"""Lossless structure models for fixed-record binary STL files."""
from __future__ import annotations

import struct

_HEADER = 84
_FACET = 50
_MAX_FACETS = ((4 << 20) - _HEADER) // _FACET
_LAYOUT = b"STL1"


def facets(data: bytes) -> int:
    if len(data) < _HEADER + 2 * _FACET:
        return 0
    count, = struct.unpack_from("<I", data, 80)
    if 2 <= count <= _MAX_FACETS and len(data) == _HEADER + count * _FACET:
        return count
    return 0


def _lanes(data: bytes | bytearray, width: int) -> bytes:
    return b"".join(data[column::width] for column in range(width))


def variants(data: bytes):
    """Retain every coordinate bit, even signed zeros, and all 2-byte attributes."""
    count = facets(data)
    if not count:
        return
    vertices: dict[bytes, int] = {}
    refs = []
    side = bytearray()
    for pos in range(_HEADER, len(data), _FACET):
        side += data[pos:pos + 12] + data[pos + 48:pos + 50]
        for offset in (12, 24, 36):
            point = data[pos + offset:pos + offset + 12]
            refs.append(vertices.setdefault(point, len(vertices)))
    n = len(vertices)
    width = max(1, ((n - 1).bit_length() + 7) // 8)
    indices = b"".join(index.to_bytes(width, "little") for index in refs)
    table = b"".join(vertices)
    prefix = _LAYOUT + data[:_HEADER] + struct.pack("<I", n)
    yield "Eckpunkttabelle", prefix + b"\0" + side + table + indices
    yield ("Eckpunkttabelle + Byte-Spuren",
           prefix + b"\1" + _lanes(side, 14) + _lanes(table, 12) + _lanes(indices, width))
