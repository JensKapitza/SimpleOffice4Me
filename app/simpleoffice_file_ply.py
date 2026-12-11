"""Recognize bounded, fixed-width first vertex tables in binary PLY."""
from __future__ import annotations

import re

_MAX_HEADER = 4096
_FORMATS = (b"format binary_little_endian 1.0", b"format binary_big_endian 1.0")
_END = re.compile(rb"^end_header\r?\n", re.MULTILINE)
_WIDTHS = {b"char": 1, b"uchar": 1, b"int8": 1, b"uint8": 1,
           b"short": 2, b"ushort": 2, b"int16": 2, b"uint16": 2,
           b"int": 4, b"uint": 4, b"int32": 4, b"uint32": 4,
           b"float": 4, b"float32": 4, b"double": 8, b"float64": 8}


def vertex_table(data: bytes) -> tuple[int, int, int] | None:
    header = data[:_MAX_HEADER]
    end = _END.search(header)
    if end is None:
        return None
    lines = header[:end.start()].splitlines()
    if len(lines) < 4 or lines[0] != b"ply" or lines[1] not in _FORMATS:
        return None
    vertices = stride = 0
    for line in lines[2:]:
        fields = line.split()
        if not fields or fields[0] in (b"comment", b"obj_info"):
            continue
        if fields[0] == b"element":
            if vertices:
                break  # Other elements and the payload that follows stay opaque.
            if (len(fields) != 3 or fields[1] != b"vertex" or not 1 <= len(fields[2]) <= 7
                    or not fields[2].isdigit()):
                return None
            vertices = int(fields[2])
            if not vertices:
                return None
        elif fields[0] == b"property" and vertices and len(fields) == 3 and fields[1] in _WIDTHS:
            stride += _WIDTHS[fields[1]]
            if stride > 32:
                return None
        else:
            return None
    size = stride * vertices
    if not stride or not 64 <= size <= len(data) - end.end():
        return None
    return end.end(), vertices, stride
