"""Reorder fixed SQLite pages without opening or executing a database."""
from __future__ import annotations

import struct

MAGIC = b"SQLite format 3\0"
_HEADER = struct.Struct(">4sIH")
_CLASSES = {2: 1, 5: 2, 10: 3, 13: 4}


def variants(data: bytes):
    if not data.startswith(MAGIC) or len(data) < 100:
        return
    stride = int.from_bytes(data[16:18], "big")
    stride = 65536 if stride == 1 else stride
    if (stride < 512 or stride > 65536 or stride & (stride - 1) or len(data) % stride
            or len(data) < 3 * stride or data[18] not in (1, 2) or data[19] not in (1, 2)
            or data[21:24] != b"\x40\x20\x20"):
        return
    source = memoryview(data)
    groups = [[] for _ in range(5)]
    order = bytearray()
    for start in range(stride, len(data), stride):
        group = _CLASSES.get(data[start], 0)
        order.append(group)
        groups[group].append(source[start:start + stride])
    # First page, group membership in original order, then prefix and body
    # tracks within each group. Group labels are compression hints only.
    for width in (32, 128, 256):
        out = bytearray(_HEADER.pack(b"SQL1", stride, width))
        out.extend(source[:stride])
        out.extend(order)
        for group in groups:
            for page in group:
                out.extend(page[:width])
            for page in group:
                out.extend(page[width:])
        yield f"Seitengruppen {width} B", bytes(out)
