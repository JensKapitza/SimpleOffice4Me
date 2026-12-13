"""Conservative TIFF 6.0 strip hints for PhasePack's existing GRID model."""
from __future__ import annotations

import struct

SIGNATURES = {b"II*\0": "<", b"MM\0*": ">"}
_SUPPORTED_TAGS = frozenset((256, 257, 258, 259, 262, 266, 273, 277, 278, 279, 284, 317, 339))


def raster(data: bytes) -> tuple[int, int, int, int, int] | None:
    """Identify a contiguous single 8-bit image without decoding TIFF data."""
    endian = SIGNATURES.get(data[:4])
    if not endian or len(data) < 14:
        return None

    def short(at):
        return struct.unpack_from(endian + "H", data, at)[0]

    def word(at):
        return struct.unpack_from(endian + "I", data, at)[0]

    directory = word(4)
    if not 8 <= directory <= len(data) - 6:
        return None
    tags = short(directory)
    table_end = directory + 6 + tags * 12
    if not 1 <= tags <= 128 or table_end > len(data) or word(table_end - 4):
        return None
    fields = {}
    external = []
    for i in range(tags):
        pos = directory + 2 + i * 12
        key, kind, num = struct.unpack_from(endian + "HHI", data, pos)
        if key in (322, 323, 324, 325, 330):
            return None  # Tiled image / SubIFDs.
        if key not in _SUPPORTED_TAGS:
            continue
        width = {3: 2, 4: 4}.get(kind)
        allowed_count = 8192 if key in (273, 279) else (4 if key in (258, 339) else 1)
        if width is None or key in fields or not 1 <= num <= allowed_count:
            return None
        size = width * num
        at = pos + 8 if size <= 4 else word(pos + 8)
        if not 8 <= at <= len(data) - size:
            return None
        if size > 4:
            external.append((at, at + size))
        read = short if width == 2 else word
        fields[key] = tuple(read(at + offset) for offset in range(0, size, width))

    def one(tag, default=0):
        return fields.get(tag, (default,))[0]

    cols, rows, group = one(256), one(257), one(277, 1)
    if not cols or not 1 <= rows <= 65536 or group not in (1, 3, 4):
        return None
    if any(one(tag, 1) != 1 for tag in (259, 266, 284, 317)):
        return None  # Compressed, reversed bits, planar or predicted.
    if fields.get(258) != (8,) * group or fields.get(339, (1,) * group) != (1,) * group:
        return None
    if one(262, 65535) not in ((0, 1) if group == 1 else (2,)):
        return None
    offsets, counts = fields.get(273, ()), fields.get(279, ())
    step = one(278, rows)
    if not step or not offsets or len(offsets) != len(counts) or len(offsets) != (rows + step - 1) // step:
        return None
    start, stride = offsets[0], cols * group
    end = start + stride * rows
    if not 8 <= start < end <= len(data) or end - start < 64:
        return None
    if any(start < reserved_end and reserved_start < end
           for reserved_start, reserved_end in [(directory, table_end), *external]):
        return None
    if any(offset != start + index * step * stride or size != min(rows - index * step, step) * stride
           for index, (offset, size) in enumerate(zip(offsets, counts))):
        return None
    return start, rows, cols, stride, group
