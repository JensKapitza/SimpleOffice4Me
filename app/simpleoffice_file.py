"""Version 1 of the local, lossless SimpleOffice PhasePack archive."""
from __future__ import annotations

import re
import struct
import unicodedata
import zlib

LIMIT = 4 * 1024 * 1024
MAX_ARCHIVE = LIMIT + 1024
EXTENSION = ".simpleoffice-phasepack"
MIME = "application/vnd.simpleoffice.phasepack"
HEADER = struct.Struct(">4sBBHII")
MAGIC = b"SPP1"
BLOCK = 65536
SMALL_BLOCK = 4096
MAX_PERIOD = 512
_DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³])", re.I)


def safe_filename(name: str) -> str:
    name = unicodedata.normalize("NFC", name)
    name = "".join("_" if c in '/\\:<>\"|?*' or unicodedata.category(c) in {"Cc", "Cf", "Cs"}
                   else c for c in name).rstrip(" .").lstrip(" ")
    if _DEVICE.fullmatch(name.partition(".")[0].rstrip(" ")):
        name = "_" + name
    return name if name and len(name.encode("utf-8")) <= 255 else "original.bin"


def _varint(value: int) -> bytes:
    result = bytearray()
    while value >= 128:
        result.append((value & 127) | 128)
        value >>= 7
    result.append(value)
    return bytes(result)


def _phase_candidates(sample: bytes) -> list[int]:
    # Propose lags from repeated symbol positions, independent of symbol
    # ordering. Nearly constant tracks are uninformative; lag 1 explicitly
    # covers that case without comparing every pair of equal bytes.
    upper = min(MAX_PERIOD, len(sample) // 4)
    if not upper:
        return []
    positions = [[] for _ in range(256)]
    for index, value in enumerate(sample):
        positions[value].append(index)
    votes = [0] * (upper + 1)
    for occurrences in positions:
        if len(occurrences) > 128:
            continue
        for offset, index in enumerate(occurrences):
            j = offset - 1
            while j >= 0:
                lag = index - occurrences[j]
                if lag > upper:
                    break
                votes[lag] += 1
                j -= 1
    candidates = sorted(range(2, upper + 1),
                        key=lambda period: (-votes[period] / (len(sample) - period), period))[:10]
    scored = []
    for period in (1, *(period for period in candidates if votes[period] >= 4)):
        hits = sum(a == b for a, b in zip(sample[period:], sample))
        score = hits / (len(sample) - period)
        if score >= 0.30:
            scored.append((-score, period))
    return [period for _, period in sorted(scored)[:6]]


def _phase_block(block: bytes, compete: int) -> bytes | None:
    sample = block[:2048]
    best = None
    for period in _phase_candidates(sample):
        phases = [{} for _ in range(period)]
        for index, value in enumerate(sample):
            counts = phases[index % period]
            counts[value] = counts.get(value, 0) + 1
        table = bytes(max(counts, key=lambda value: (counts[value], -value)) for counts in phases)
        out = bytearray(struct.pack(">H", period))
        out.extend(table)
        # Exact remainder in source order. The first delta is from index -1.
        previous = -1
        for index, value in enumerate(block):
            if value != table[index % period]:
                out.extend(_varint(index - previous - 1))
                out.append(value)
                previous = index
                if len(out) >= compete:
                    break
        if len(out) < compete:
            best, compete = bytes(out), len(out)
    return best


def _block_record(block: bytes) -> tuple[bytes, int]:
    model = _phase_block(block, len(block))
    payload = model if model is not None else block
    return struct.pack(">BI", model is not None, len(payload)) + payload, int(model is not None)


def _phase_streams(data: bytes):
    """Build classic and mixed streams over the same original, without recursion."""
    classic = bytearray()
    mixed = bytearray()
    classic_models = mixed_models = groups = 0
    for start in range(0, len(data), BLOCK):
        raw = data[start:start + BLOCK]
        record, modeled = _block_record(raw)
        classic.extend(record)
        classic_models += modeled
        if len(raw) >= 2 * SMALL_BLOCK:
            small = [raw[pos:pos + SMALL_BLOCK] for pos in range(0, len(raw), SMALL_BLOCK)]
            # Every literal in a distinct value needs at least one payload byte
            # (either in the phase table or in the exact residual).
            lower_bound = 5 + sum(5 + min(len(piece), 2 + len(set(piece))) for piece in small)
            if lower_bound >= len(record):
                mixed.extend(record)
                mixed_models += modeled
                continue
            pieces, models = zip(*(_block_record(piece) for piece in small))
            payload = b"".join(pieces)
            if len(payload) + 5 < len(record):
                mixed.extend(struct.pack(">BI", 2, len(payload)))
                mixed.extend(payload)
                mixed_models += sum(models)
                groups += 1
                continue
        mixed.extend(record)
        mixed_models += modeled
    return bytes(classic), bytes(mixed), classic_models, mixed_models, groups


def _pack_with_profile(content: bytes, filename: str):
    """Return one archive and the sizes before selecting a payload."""
    if len(content) > LIMIT:
        raise ValueError("archive size limit")
    name = safe_filename(filename).encode("utf-8")
    phase, mixed, modeled_blocks, mixed_models, groups = _phase_streams(content)
    candidates = [(0, content), (1, phase), (2, zlib.compress(content, 6)),
                  (3, zlib.compress(phase, 6))]
    if groups:
        candidates += [(4, mixed), (5, zlib.compress(mixed, 6))]
    mode, payload = min(candidates, key=lambda item: len(item[1]))
    archive = HEADER.pack(MAGIC, mode, 0, len(name), len(content), zlib.crc32(content)) + name + payload
    names = ("Originalbytes", "Phase 64 KiB", "Deflate ohne Phase", "Phase 64 KiB + Deflate",
             "Phase adaptiv 4/64 KiB", "Phase adaptiv 4/64 KiB + Deflate")
    overhead = HEADER.size + len(name)
    sizes = {names[key]: overhead + len(value) for key, value in candidates}
    phase_sizes = [size for label, size in sizes.items() if label.startswith("Phase ")]
    return archive, {"mode": names[mode], "sizes": sizes,
                     "modeled_blocks": mixed_models if mode in (4, 5) else modeled_blocks if mode in (1, 3) else 0,
                     "phase_gain": (sizes[names[2]] - min(phase_sizes))
                     if modeled_blocks or mixed_models else None}


def pack(content: bytes, filename: str) -> bytes:
    """Pick the smallest complete payload, without modifying original bytes."""
    return _pack_with_profile(content, filename)[0]


def compare(content: bytes, filename: str, *, phase_profile: dict | None = None
            ) -> list[tuple[str, int | None, float | None]]:
    """Measure actual single-file archives at fixed, documented settings."""
    import gzip
    import io
    import shutil
    import subprocess
    import tarfile
    import tempfile
    import time
    import zipfile
    from pathlib import Path

    filename = safe_filename(filename)
    rows = []

    def measured(label, encode, inherited_ms=0.0):
        start = time.perf_counter()
        archive = encode()
        elapsed = (time.perf_counter() - start) * 1000
        rows.append((label, len(archive) if archive is not None else None,
                     elapsed + inherited_ms if archive is not None else None))
        return archive, elapsed

    def zip_bytes(method, level=None):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=method, compresslevel=level) as archive:
            archive.writestr(filename, content)
        return buffer.getvalue()

    def tar_bytes():
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as archive:
            item = tarfile.TarInfo(filename)
            item.size = len(content)
            archive.addfile(item, io.BytesIO(content))
        return buffer.getvalue()

    def pack_measured():
        archive, profile = _pack_with_profile(content, filename)
        if phase_profile is not None:
            phase_profile.update(profile)
        return archive

    measured("SimpleOffice PhasePack", pack_measured)
    measured("ZIP Store", lambda: zip_bytes(zipfile.ZIP_STORED))
    measured("ZIP Deflate · 1", lambda: zip_bytes(zipfile.ZIP_DEFLATED, 1))
    measured("ZIP Deflate · 9", lambda: zip_bytes(zipfile.ZIP_DEFLATED, 9))
    for label, method, level in (
        ("ZIP Bzip2 · 9", zipfile.ZIP_BZIP2, 9), ("ZIP LZMA", zipfile.ZIP_LZMA, None),
    ):
        try:
            measured(label, lambda: zip_bytes(method, level))
        except (RuntimeError, ImportError):
            rows.append((label, None, None))
    tar, tar_ms = measured("TAR", tar_bytes)
    for level in (1, 9):
        measured(f"TAR.GZ · {level}", lambda: gzip.compress(tar, compresslevel=level, mtime=0), tar_ms)
    try:
        import lzma
        measured("TAR.XZ · 0", lambda: lzma.compress(tar, preset=0), tar_ms)
        xz_filter = {"id": lzma.FILTER_LZMA2, "preset": 9 | lzma.PRESET_EXTREME, "dict_size": LIMIT}
        measured("TAR.XZ · 9e/4MiB", lambda: lzma.compress(tar, filters=[xz_filter]), tar_ms)
    except ImportError:
        rows += [("TAR.XZ · 0", None, None), ("TAR.XZ · 9e/4MiB", None, None)]
    binary = shutil.which("7zz") or shutil.which("7z")

    def seven_zip_size(flags):
        if not binary:
            return None, None
        start = time.perf_counter()
        try:
            with tempfile.TemporaryDirectory(prefix="simpleoffice-format-") as directory:
                work = Path(directory)
                source = work / "source"
                source.mkdir()
                (source / filename).write_bytes(content)
                subprocess.run(
                    [binary, "a", "-t7z", "-m0=lzma2", *flags, "-mmt=1",
                     "-bd", "-y", str(work / "sample.7z"), "--", "./" + filename],
                    cwd=source, timeout=8, check=True, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                size = (work / "sample.7z").stat().st_size
                packed_ms = (time.perf_counter() - start) * 1000
                # Check the real archive after timing the encoding; no file is extracted
                # to disk by a benchmark, and no user-selected archive is passed here.
                restored = subprocess.run(
                    [binary, "x", "-so", str(work / "sample.7z")],
                    timeout=8, check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                ).stdout
                return (size, packed_ms) if restored == content else (None, None)
        except (OSError, subprocess.SubprocessError):
            return None, None

    for profile, flags in (
        ("7z LZMA2 · schnell", ("-mx=1", "-md=1m")),
        ("7z LZMA2 · klein", ("-mx=9", "-md=4m", "-mfb=273")),
    ):
        seven_size, packed_ms = seven_zip_size(flags)
        rows.append((profile, seven_size, packed_ms))
    return sorted(rows, key=lambda row: (row[1] is None, row[1] if row[1] is not None else 0))
