"""Bounded extra compression passes over an existing compressed payload."""
from __future__ import annotations

import struct
import zlib

MODE = 12  # 11 is reserved by layered CSV phase packing.
MIN_PAYLOAD = 64
MAX_PAYLOAD = 4 * 1024 * 1024
MAX_EXTRA_PASSES = 3
COMPRESSED_INNER_MODES = frozenset((2, 3, 5, 7, 8, 9, 10))


def _delta(data: bytes) -> bytes:
    return data[:1] + bytes((right - left) & 255 for left, right in zip(data, memoryview(data)[1:]))


def candidates(mode: int, payload: bytes):
    """Try Deflate and delta+Deflate per round; keep one path per depth.

    Return the actual framed body for each viable depth, not an estimate.
    Intermediate growth is allowed within the cap so further rounds can compete.
    """
    if mode not in COMPRESSED_INNER_MODES or not MIN_PAYLOAD <= len(payload) <= MAX_PAYLOAD:
        return
    steps = bytearray()
    for depth in range(1, MAX_EXTRA_PASSES + 1):
        next_payload, transform = min(
            ((zlib.compress(payload, 9), 0), (zlib.compress(_delta(payload), 9), 1)),
            key=lambda candidate: len(candidate[0]),
        )
        if len(next_payload) > MAX_PAYLOAD:
            break
        steps.extend(struct.pack(">BI", transform, len(payload)))
        payload = next_payload
        yield depth + 1, bytes((mode, depth)) + steps + payload
