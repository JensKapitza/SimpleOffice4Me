"""PhaseGrid experiment. A self-contained, lossless compressor written in Python."""
from __future__ import annotations

import argparse
import hashlib
import functools
from pathlib import Path
import struct
import sys

MAGIC = b"SPG1"
EXTENSION = ".phasegrid"
LIMIT = 16 * 1024 * 1024
HEADER = struct.Struct(">4sI32sB")
PERIOD = struct.Struct(">H")
MAX_PERIOD = 512
MAX_PALETTE = 64
RAW, CONSTANT, PALETTE = 0, 1, 2


@functools.lru_cache(maxsize=MAX_PALETTE)
def _radix_group(radix: int) -> tuple[int, int]:
    if not 2 <= radix <= MAX_PALETTE:
        raise ValueError("invalid palette size")
    # Each group is one integer in base K, choosing the fewest whole bytes per symbol.
    best = (1, 1)
    for count in range(2, 97):
        width = _width(radix, count)
        if width * best[0] < best[1] * count:
            best = (count, width)
    return best


def _width(radix: int, n: int) -> int:
    return ((pow(radix, n) - 1).bit_length() + 7) // 8


def _palette_pack(data: bytes, palette: bytes) -> bytes:
    k = len(palette)
    group, width = _radix_group(k)
    rem = len(data) % group
    out = bytearray((PALETTE, k))
    out.extend(palette)
    lookup = {value: i for i, value in enumerate(palette)}
    for start in range(0, len(data), group):
        part = data[start:start + group]
        v = 0
        for octet in part:
            v = v * k + lookup[octet]
        out.extend(v.to_bytes(width if len(part) == group else _width(k, rem), "big"))
    return bytes(out)


def _smallest(data: bytes) -> bytes:
    palette = bytes(sorted(set(data)))
    if len(palette) == 1 and len(data) > 1:
        return bytes((CONSTANT, palette[0]))
    if 2 <= len(palette) <= MAX_PALETTE:
        group, width = _radix_group(len(palette))
        full, last = divmod(len(data), group)
        body_size = 2 + len(palette) + full * width + _width(len(palette), last)
        if body_size < 1 + len(data):
            return _palette_pack(data, palette)
    return bytes((RAW,)) + data


def _unpack_symbols(code: bytes, n: int) -> bytes:
    if not code:
        raise ValueError("missing symbol coding")
    if code[0] == RAW and len(code) == n + 1:
        return code[1:]
    if code[0] == CONSTANT and len(code) == 2 and n > 1:
        return code[1:] * n
    if code[0] != PALETTE or len(code) < 4:
        raise ValueError("invalid symbol coding")
    radix = code[1]
    group, width = _radix_group(radix)
    palette = code[2:2 + radix]
    if len(palette) != radix or bytes(sorted(set(palette))) != palette:
        raise ValueError("noncanonical palette")
    whole, last = divmod(n, group)
    expected = 2 + radix + whole * width + _width(radix, last)
    if len(code) != expected:
        raise ValueError("invalid symbol length")
    at = 2 + radix
    output = bytearray(n)
    for start in range(0, n, group):
        count = min(n - start, group)
        count_bytes = width if count == group else _width(radix, count)
        v = int.from_bytes(code[at:at + count_bytes], "big")
        at += count_bytes
        for j in range(start + count - 1, start - 1, -1):
            v, digit = divmod(v, radix)
            output[j] = palette[digit]
        if v:
            raise ValueError("symbol integer out of range")
    return bytes(output)


def _periods(data: bytes) -> tuple[int, ...]:
    # Integer folding on a bounded prefix. Every period is judged on the same aligned sample.
    sample = data[:4096]
    if len(sample) < 1024:
        return ()
    n = len(sample)
    total = sum(sample)
    scores = []
    cube = sum(x * x for x in sample) * n - total * total
    if not cube:
        return ()
    for period in range(4, MAX_PERIOD + 1):
        folds = [sample[i::period] for i in range(period)]
        lifted = round(sum((n * sum(b) - total * len(b)) ** 2 / len(b) for b in folds) / n)
        # Penalize longer tables to avoid awarding extra freedom and near-multiple periods.
        score = lifted / cube - period / (3 * n)
        if score >= 0.13:
            scores.append((score, period))
    unique: list[int] = []
    for _, period in sorted(scores, key=lambda item: (-item[0], item[1])):
        if not any(period % other == 0 or other % period == 0 for other in unique):
            unique.append(period)
        if len(unique) == 2:
            break
    return tuple(unique)


def _fit(sample: bytes, period: int, signed: bool = False) -> bytes:
    if signed:
        values = tuple(x if x < 128 else x - 256 for x in sample)
    else:
        values = sample
    return bytes(round(sum(values[i::period]) / len(values[i::period])) & 255 for i in range(period))


def _align(data: bytes, tables: tuple[bytes, ...], *, inverse: bool = False) -> bytes:
    # Operating by lanes avoids any floating-point behavior in the file format.
    result = data
    for table in (reversed(tables) if inverse else tables):
        out = bytearray(len(result))
        period = len(table)
        for i, pred in enumerate(table):
            d = pred if inverse else -pred
            mapping = bytes((x + d) & 255 for x in range(256))
            out[i::period] = result[i::period].translate(mapping)
        result = bytes(out)
    return result


def _draw(period: int, points: bytes) -> bytes:
    """The same circular, integer-only drawing rule runs on every decoder."""
    canvas = bytearray(period)
    count = len(points)
    for i in range(period):
        left, fraction = divmod(i * count, period)
        first = points[left]
        second = points[(left + 1) % count]
        delta = ((second - first + 128) & 255) - 128
        canvas[i] = (first + (delta * fraction + period // 2) // period) & 255
    return bytes(canvas)


def _describe(table: bytes) -> tuple[bytes, tuple[int, int]]:
    p = len(table)
    best = PERIOD.pack(p) + table
    report = (0, 0)
    for count in (4, 8, 16, 32, 64):
        if count >= p:
            break
        points = bytes(table[((i * p + count // 2) // count) % p] for i in range(count))
        drawn = _draw(p, points)
        correction = b"" if drawn == table else _smallest(bytes((a - b) & 255 for a, b in zip(table, drawn)))
        description = PERIOD.pack(p | 0x8000) + bytes((count,)) + points + PERIOD.pack(len(correction)) + correction
        if len(description) < len(best):
            best, report = description, (count, len(correction))
    return best, report


def pack(data: bytes, *, trace: list[tuple] | None = None) -> tuple[bytes, dict]:
    if len(data) > LIMIT:
        raise ValueError("input exceeds 16 MiB")
    plain = _smallest(data)
    winner, chosen, symbol, rules = plain, (), plain[0], ()
    if trace is not None:
        trace.append(("raw", (), 0, HEADER.size + 1 + len(data)))
        if plain[0] != RAW:
            trace.append((("raw", "repeat", "radix")[plain[0]], (), 1, HEADER.size + len(plain)))
    sample = data[:65536]
    periods = _periods(sample)
    for p in periods:
        table = _fit(sample, p)
        first = _align(sample, (table,))
        variants = [(table,)]
        for q in _periods(first)[:1]:
            if q != p and q % p and p % q:
                second = _fit(first, q, signed=True)
                first_refit = _fit(_align(sample, (second,)), p)
                variants.append((first_refit, second))
        for tables in variants:
            coded = _smallest(_align(data, tables))
            descriptions = [_describe(t) for t in tables]
            body = b"".join(desc for desc, _ in descriptions) + coded
            if trace is not None:
                trace.append(("wave", tuple(map(len, tables)), 1, HEADER.size + len(body)))
            if len(body) < len(winner):
                winner, chosen, symbol = body, tuple(map(len, tables)), coded[0]
                rules = tuple(rule for _, rule in descriptions)
    if data.startswith(b"time_utc,channel_id,channel,source,source_kind,unit,value,status,error_code\r\n"):
        from . import phasegrid_logger
        try:
            logger_frame, _ = phasegrid_logger.pack(data)
        except (ValueError, OverflowError):
            pass  # A noncanonical export is never silently normalized.
        else:
            if trace is not None:
                trace.append(("logger", (), 1, HEADER.size + len(logger_frame)))
            if len(logger_frame) < len(winner):
                frame = HEADER.pack(MAGIC, len(data), hashlib.sha256(data).digest(), 3) + logger_frame
                return frame, {"periods": (), "rules": (), "coding": "logger-exact" if logger_frame[:4] == b"PGC1" else "logger-grid",
                               "round": 1, "original_size": len(data), "archive_size": len(frame)}
    frame = HEADER.pack(MAGIC, len(data), hashlib.sha256(data).digest(), len(chosen)) + winner
    return frame, {"periods": chosen, "rules": rules, "coding": ("raw", "repeat", "radix")[symbol],
                   "round": int(bool(chosen) or symbol != RAW),
                   "original_size": len(data), "archive_size": len(frame)}


def unpack(frame: bytes) -> bytes:
    if not HEADER.size < len(frame) <= LIMIT + HEADER.size + 1:
        raise ValueError("invalid archive length")
    magic, n, digest, count = HEADER.unpack_from(frame)
    if magic != MAGIC or n > LIMIT or count > 3:
        raise ValueError("invalid header")
    if count == 3:
        from . import phasegrid_logger
        try:
            data = phasegrid_logger.unpack(frame[HEADER.size:])
        except (OverflowError, struct.error) as error:
            raise ValueError("invalid logger frame") from error
        if len(data) != n or hashlib.sha256(data).digest() != digest:
            raise ValueError("digest mismatch")
        return data
    at = HEADER.size
    tables = []
    for _ in range(count):
        if at + PERIOD.size >= len(frame):
            raise ValueError("missing period")
        (tag,) = PERIOD.unpack_from(frame, at)
        at += PERIOD.size
        p = tag & 0x7fff
        if not 4 <= p <= min(MAX_PERIOD, n):
            raise ValueError("invalid period")
        if not tag & 0x8000:
            if at + p >= len(frame):
                raise ValueError("truncated phase")
            tables.append(frame[at:at + p])
            at += p
            continue
        count_points = frame[at]
        at += 1
        if count_points not in (4, 8, 16, 32, 64) or count_points >= p or at + count_points + 2 >= len(frame):
            raise ValueError("invalid curve")
        drawn = _draw(p, frame[at:at + count_points])
        at += count_points
        (correction_size,) = PERIOD.unpack_from(frame, at)
        at += PERIOD.size
        if correction_size > p or at + correction_size >= len(frame):
            raise ValueError("invalid curve correction")
        if correction_size:
            adjustment = _unpack_symbols(frame[at:at + correction_size], p)
            drawn = bytes((a + b) & 255 for a, b in zip(drawn, adjustment))
        tables.append(drawn)
        at += correction_size
    if len(tables) == 2 and len(tables[0]) == len(tables[1]):
        raise ValueError("duplicate period")
    data = _align(_unpack_symbols(frame[at:], n), tuple(tables), inverse=True)
    if hashlib.sha256(data).digest() != digest:
        raise ValueError("digest mismatch")
    return data


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("pack", "unpack"))
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    try:
        # CLI deliberately requires both explicit paths and will never overwrite.
        with args.source.open("rb") as source:
            data = source.read(LIMIT + HEADER.size + 2)
        if args.command == "pack":
            result, profile = pack(data)
        else:
            result, profile = unpack(data), None
        destination = args.destination.open("xb")
        try:
            with destination:
                destination.write(result)
        except OSError:
            args.destination.unlink(missing_ok=True)
            raise
        if profile is not None:
            print(profile)
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        raise SystemExit(1) from error


if __name__ == "__main__":
    main()
