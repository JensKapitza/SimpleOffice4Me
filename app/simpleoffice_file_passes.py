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


def _rounded_planes(data: bytes, bits: int) -> bytes:
    """A coarse byte per sample, followed by its exact packed low bits."""
    group = 8 // bits
    mask = (1 << bits) - 1
    coarse = data.translate(bytes(value & ~mask for value in range(256)))
    rest = bytearray((len(data) + group - 1) // group)
    for position, value in enumerate(data):
        rest[position // group] |= (value & mask) << ((position % group) * bits)
    return coarse + rest


def _rounding_candidates(payload: bytes):
    # Already compressed data is usually close to uniform. Skip expensive byte
    # splitting unless a bounded sample has noticeable structure in coarse bits.
    sample = payload[::max(1, (len(payload) + 4095) // 4096)]
    for transform, bits in ((2, 2), (3, 4)):
        counts = [0] * (256 >> bits)
        for value in sample:
            counts[value >> bits] += 1
        if sum(sorted(counts, reverse=True)[:len(counts) // 4]) * 2 >= len(sample):
            yield zlib.compress(_rounded_planes(payload, bits), 9), transform


def _step(payload: bytes, allow_rounding: bool, baseline: tuple[bytes, int] | None = None) -> tuple[bytes, int]:
    if baseline is None:
        baseline = min(((zlib.compress(payload, 9), 0), (zlib.compress(_delta(payload), 9), 1)),
                       key=lambda candidate: len(candidate[0]))
    if not allow_rounding:
        return baseline
    return min((baseline, *_rounding_candidates(payload)), key=lambda candidate: len(candidate[0]))


def candidates(mode: int, payload: bytes, *, try_rounded: bool = True):
    """Compare complete frames at each depth, preserving the unrounded path."""
    if mode not in COMPRESSED_INNER_MODES or not MIN_PAYLOAD <= len(payload) <= MAX_PAYLOAD:
        return
    ordinary = (payload, b"")
    rounded = ordinary
    for depth in range(1, MAX_EXTRA_PASSES + 1):
        next_paths = []
        chosen = None
        baseline = None
        for path, allow_rounding in ((ordinary, False), (rounded, True)):
            if path is None or (allow_rounding and not try_rounded):
                next_paths.append(None)
                continue
            current, steps = path
            reuse = baseline if allow_rounding and ordinary is not None and current is ordinary[0] else None
            packed, transform = _step(current, allow_rounding, reuse)
            if not allow_rounding:
                baseline = (packed, transform)
            if len(packed) > MAX_PAYLOAD:
                next_paths.append(None)
                continue
            steps += struct.pack(">BI", transform, len(current))
            next_paths.append((packed, steps))
            if chosen is None or len(packed) < len(chosen[0]):
                chosen = (packed, steps)
        if chosen is None:
            break
        ordinary, rounded = next_paths
        yield depth + 1, bytes((mode, depth)) + chosen[1] + chosen[0]
