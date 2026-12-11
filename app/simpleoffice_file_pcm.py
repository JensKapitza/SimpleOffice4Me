"""Reversible predictor for ordinary little-endian 16-bit RIFF PCM."""
from array import array
import struct
import sys
import zlib

_HEAD = struct.Struct("<4sIIBBB")
_OPTIONS = ((1, 0), (2, 0), (1, 1), (2, 1))


def planes(raw, channels: int, order: int, coupled: int) -> bytes:
    words = array("h")
    words.frombytes(raw)
    if sys.byteorder != "little":
        words.byteswap()
    frames = len(words) // channels
    output = bytearray(len(raw))
    for channel in range(channels):
        track = words[channel::channels]
        stereo_difference = coupled and channel == 1
        base = 2 * frames * channel
        prior = older = 0
        for i, current in enumerate(track):
            if stereo_difference:
                current = (current - words[i * channels] + 32768) % 65536 - 32768
            pred = 2 * prior - older if order == 2 and i >= 2 else prior
            diff = (current - pred + 32768) % 65536 - 32768
            value = (diff << 1) ^ (diff >> 15)
            output[base + i] = value & 255
            output[base + frames + i] = value >> 8
            older, prior = prior, current
    return bytes(output)


def variants(data: bytes, chunks):
    fmt = sample = None
    for name, start, size in chunks:
        if name == b"fmt ":
            if fmt is not None or size < 16:
                return
            fmt = struct.unpack_from("<HHIIHH", data, start)
        if name == b"data":
            if sample is not None:
                return
            sample = start, size
    if fmt is None or sample is None:
        return
    kind, channels, _, _, align, bits = fmt
    start, size = sample
    if kind != 1 or channels not in (1, 2) or bits != 16 or align != channels * 2 or size < 1024 or size % align:
        return
    raw = memoryview(data)[start:start + size]
    # Score three windows separately; always measure the two best full
    # candidates against the current encoder, including archive overhead.
    span = min(8192 // align, size // align) * align
    offsets = {0, ((size - span) // (2 * align)) * align, size - span}
    choices = _OPTIONS if channels == 2 else _OPTIONS[:2]
    ranked = sorted(choices, key=lambda mode: sum(
        len(zlib.compress(planes(raw[at:at + span], channels, *mode), 6)) for at in offsets
    ))
    for order, coupled in ranked[:2]:
        head = _HEAD.pack(b"PCM1", start, size, channels, order, coupled)
        title = f"PCM-Vorhersage {order}" + (" mit Stereo-Differenz" if coupled else "")
        yield title, head + data[:start] + planes(raw, channels, order, coupled) + data[start + size:]
