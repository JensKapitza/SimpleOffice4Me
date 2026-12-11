"""Lossless quantized byte model: store a coarse picture plus every correction."""
from __future__ import annotations

import zlib

_MAGIC = b"QNT1"
_WIDTHS = (1, 2, 3, 4)
_SAMPLE = 4096
_TABLES = {width: bytes(i >> width for i in range(256)) for width in _WIDTHS}


def layout(data: bytes, width: int) -> bytes:
    """Quantize to bins, then pack the exact low bits, least-significant first."""
    if width not in _TABLES:
        raise ValueError("unsupported correction width")
    if width == 3:
        # Keep the ordinary-width paths fast; only 3-bit fields cross octets.
        tail = bytearray()
        pending = bits = 0
        for value in data:
            pending |= (value & 7) << bits
            bits += 3
            if bits >= 8:
                tail.append(pending & 255)
                pending >>= 8
                bits -= 8
        if bits:
            tail.append(pending)
        return _MAGIC + b"\x03" + data.translate(_TABLES[3]) + tail
    mask = (1 << width) - 1
    per_octet = 8 // width
    tail = bytearray((len(data) + per_octet - 1) // per_octet)
    for i, value in enumerate(data):
        tail[i // per_octet] |= (value & mask) << ((i % per_octet) * width)
    return _MAGIC + bytes((width,)) + data.translate(_TABLES[width]) + tail


def variants(data: bytes):
    """Probe three regions cheaply, then offer at most one complete candidate."""
    if len(data) < 3 * _SAMPLE:
        return
    middle = (len(data) - _SAMPLE) // 2
    sample = data[:_SAMPLE] + data[middle:middle + _SAMPLE] + data[-_SAMPLE:]
    plain = len(zlib.compress(sample, 6))
    score, width = min((len(zlib.compress(layout(sample, k), 6)), k) for k in _WIDTHS)
    if score + 16 < plain:
        yield f"Näherung ({width} Korrekturbits) + exakter Rest", layout(data, width)
