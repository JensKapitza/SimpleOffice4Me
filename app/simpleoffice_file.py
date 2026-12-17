"""Version 1 of the local, lossless SimpleOffice PhasePack archive."""
from __future__ import annotations

import re
import struct
import unicodedata
import zlib

from .simpleoffice_file_generators import GeneratorHint, candidates as _generator_candidates, predict as _predict
from .simpleoffice_file_pdf import variants as _pdf_variants
from .simpleoffice_file_passes import MODE as _PASSES_MODE, candidates as _repeat_candidates
from .simpleoffice_file_quantized import variants as _quantized_variants
from .simpleoffice_file_structures import identify, variants as _structure_variants
from .simpleoffice_file_zstd import MODE as _ZSTD_MODE, encode as _encode_zstd, encoder as _zstd_encoder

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


def _differences(left: bytes, right: bytes) -> int:
    """Count unequal positions in equal-length byte strings."""
    xor = int.from_bytes(left, "little") ^ int.from_bytes(right, "little")
    # The low bit of each byte receives only bits from that same byte.
    xor |= xor >> 1
    xor |= xor >> 2
    xor |= xor >> 4
    mask = int.from_bytes(b"\x01" * len(left), "little")
    return (xor & mask).bit_count()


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
        length = len(sample) - period
        hits = length - _differences(sample[period:], sample[:length])
        score = hits / length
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
        prediction = (table * ((len(block) + period - 1) // period))[:len(block)]
        patched = _add_corrections(out, block, prediction, compete)
        if patched is not None:
            best, compete = patched, len(patched)
    return best


def _add_corrections(prefix: bytearray, block: bytes, prediction: bytes, compete: int) -> bytes | None:
    # Exact remainder in source order. The first delta is from index -1.
    # A delta and a value require at least two bytes per correction.
    # This rejects provably losing candidates without visiting every pair in Python.
    if len(block) == len(prediction) and len(prefix) + 2 * _differences(block, prediction) >= compete:
        return None
    previous = -1
    for index, (value, predicted) in enumerate(zip(block, prediction)):
        if value != predicted:
            delta = index - previous - 1
            if delta < 128:
                prefix.append(delta)
            else:
                prefix.extend(_varint(delta))
            prefix.append(value)
            previous = index
            if len(prefix) >= compete:
                return None
    return bytes(prefix) if len(prefix) < compete else None


def _generator_record(block: bytes, fallback: bytes, hint: tuple[int, int] | None = None) -> tuple[bytes, int]:
    best, models = fallback, 0
    if len(fallback) <= 10 or len(block) < 64:
        return best, models
    models_to_try = list(_generator_candidates(block))
    if hint is not None and hint not in models_to_try:
        models_to_try.append(hint)
    for family, state in models_to_try:
        prefix = struct.pack(">BI", family, state)
        prediction = _predict(family, state, len(block))
        plain = _add_corrections(bytearray(prefix), block, prediction, len(best) - 5)
        if plain is not None:
            best, models = struct.pack(">BI", 3, len(plain)) + plain, 1
        # A generator can model one component and a periodic table the other.
        # Corrections apply to their exact difference, not approximate output.
        if len(best) > 13 and prediction != block:
            residual = bytes((value - predicted) & 255 for value, predicted in zip(block, prediction))
            wave = _phase_block(residual, len(best) - 10)
            if wave is not None:
                payload = prefix + wave
                best, models = struct.pack(">BI", 4, len(payload)) + payload, 1
    return best, models


def _block_record(block: bytes) -> tuple[bytes, int]:
    model = _phase_block(block, len(block))
    payload = model if model is not None else block
    return struct.pack(">BI", model is not None, len(payload)) + payload, int(model is not None)


def _phase_streams(data: bytes, *, use_generators: bool, generator_hint: GeneratorHint | None):
    """Build classic, adaptive and generator streams over the same original."""
    classic, mixed, generated = bytearray(), bytearray(), bytearray()
    classic_models = mixed_models = groups = generator_models = 0
    known_states = generator_hint.block_states(len(data), SMALL_BLOCK) if use_generators and generator_hint else {}
    for start in range(0, len(data), BLOCK):
        raw = data[start:start + BLOCK]
        record, modeled = _block_record(raw)
        classic.extend(record)
        classic_models += modeled
        adapted, adapted_models = record, modeled
        gen_record, gen_count = (
            _generator_record(raw, record, known_states.get(start)) if use_generators else (record, 0)
        )
        if len(raw) >= 2 * SMALL_BLOCK:
            small = [raw[pos:pos + SMALL_BLOCK] for pos in range(0, len(raw), SMALL_BLOCK)]
            # Every literal in a distinct value needs at least one payload byte
            # (either in the phase table or in the exact residual).
            lower_bound = 5 + sum(5 + min(len(piece), 2 + len(set(piece))) for piece in small)
            if lower_bound < len(record):
                pieces, models = zip(*(_block_record(piece) for piece in small))
                payload = b"".join(pieces)
                if len(payload) + 5 < len(record):
                    adapted = struct.pack(">BI", 2, len(payload)) + payload
                    adapted_models = sum(models)
                    groups += 1
            else:
                pieces = None
            if use_generators and 5 + 6 * len(small) < min(len(gen_record), len(adapted)):
                # Probe split pieces with their existing phase/literal fallback.
                # If the phase lower bound pruned it, avoid another phase search;
                # use literals for pieces that do not match a generator.
                fallbacks = pieces or tuple(struct.pack(">BI", 0, len(piece)) + piece for piece in small)
                gen_pieces, counts = zip(*(
                    _generator_record(piece, fallback, known_states.get(start + index * SMALL_BLOCK))
                    for index, (piece, fallback) in enumerate(zip(small, fallbacks))
                ))
                body = b"".join(gen_pieces)
                if any(counts) and len(body) + 5 < min(len(gen_record), len(adapted)):
                    gen_record, gen_count = struct.pack(">BI", 2, len(body)) + body, sum(counts)
        mixed.extend(adapted)
        mixed_models += adapted_models
        if gen_count and len(gen_record) < len(adapted):
            generated.extend(gen_record)
            generator_models += gen_count
        else:
            generated.extend(adapted)
    return bytes(classic), bytes(mixed), bytes(generated), classic_models, mixed_models, groups, generator_models


def _strong_deflate(data: bytes, strategy: int = zlib.Z_DEFAULT_STRATEGY) -> bytes:
    codec = zlib.compressobj(9, zlib.DEFLATED, 15, 9, strategy)
    return codec.compress(data) + codec.flush()


def _pdf_candidates(content: bytes, *, use_generators: bool):
    labels = ("LZW-Bytes", "LZW-Halbbytes", "LZW-Bitebenen")
    candidates = []
    for kind, layout in _pdf_variants(content):
        if len(layout) > 2 * len(content) + 4096:
            continue
        direct = _strong_deflate(layout)
        candidates.append((8, direct, f"PDF {labels[kind]} + Deflate"))
        # Treat each layout independently. An original producer hint has its
        # offsets in the original bytes and must not be used after reordering.
        phase, mixed, gen, model_count, _, groups, generators = _phase_streams(
            layout, use_generators=use_generators, generator_hint=None
        )
        for mode, value, enabled, title in (
            (1, phase, model_count, "Phase 64 KiB"),
            (4, mixed, groups, "Phase adaptiv 4/64 KiB"),
            (6, gen, generators, "Generator + exakter Rest"),
        ):
            if enabled:
                payload = struct.pack(">IB", len(layout), mode) + _strong_deflate(value)
                candidates.append((9, payload, f"PDF {labels[kind]} + {title} + Deflate"))
    return candidates


def _column_phase_candidates(layout: bytes, source_type: str):
    """Layer classic or adaptive block phases over a reversible column layout."""
    phase, mixed, _, modeled, _, groups, _ = _phase_streams(
        layout, use_generators=False, generator_hint=None
    )
    for mode, value, enabled, title in (
        (1, phase, modeled, "Phase 64 KiB"),
        (4, mixed, groups, "Phase adaptiv 4/64 KiB"),
    ):
        if enabled:
            payload = struct.pack(">IB", len(layout), mode) + _strong_deflate(value)
            yield (11, payload, f"{source_type} · Feld-Spuren + {title} + Deflate")


def _pack_with_profile(content: bytes, filename: str, *, use_generators: bool = True,
                       generator_hint: GeneratorHint | None = None, use_pdf: bool = True, use_structure: bool = True,
                       use_column_phases: bool = True, use_passes: bool = False, use_zstd: bool = False):
    """Return one archive and the sizes before selecting a payload."""
    if len(content) > LIMIT:
        raise ValueError("archive size limit")
    name = safe_filename(filename).encode("utf-8")
    phase, mixed, generated, modeled_blocks, mixed_models, groups, generators = _phase_streams(
        content, use_generators=use_generators, generator_hint=generator_hint
    )
    candidates = [(0, content), (1, phase), (2, zlib.compress(content, 6)),
                  (3, zlib.compress(phase, 6))]
    if groups:
        candidates += [(4, mixed), (5, zlib.compress(mixed, 6))]
    if generators:
        candidates += [(6, generated), (7, zlib.compress(generated, 6))]
    names = ("Originalbytes", "Phase 64 KiB", "Deflate ohne Phase", "Phase 64 KiB + Deflate",
             "Phase adaptiv 4/64 KiB", "Phase adaptiv 4/64 KiB + Deflate",
             "Generator + exakter Rest", "Generator + exakter Rest + Deflate")
    overhead = HEADER.size + len(name)
    sizes = {names[key]: overhead + len(value) for key, value in candidates}
    phase_sizes = [size for label, size in sizes.items() if label.startswith("Phase ")]
    baseline = min(size for label, size in sizes.items() if not label.startswith("Generator "))
    options = [(key, value, names[key]) for key, value in candidates]
    pdf_options = _pdf_candidates(content, use_generators=use_generators) if use_pdf else []
    pdf_gain = None
    if pdf_options:
        plain_strong = _strong_deflate(content)
        options.append((2, plain_strong, "Deflate ohne PDF-Vorstufe · stark"))
        pdf_gain = min(len(value) for _, value, _ in options) - min(len(value) for _, value, _ in pdf_options)
        options.extend(pdf_options)
        sizes.update({label: overhead + len(value) for _, value, label in options})
    source_type, grid = identify(content, filename)
    structure_gain = None
    fields_layout = None
    zstd_binary = _zstd_encoder() if use_zstd else None
    zstd_trials = []
    if use_structure:
        models = []
        for kind, body in _structure_variants(content, source_type, grid):
            ordinary = _strong_deflate(body)
            models.append((10, ordinary, f"{source_type} · {kind} + Deflate"))
            if zstd_binary and len(body) <= 2 * len(content) + 24:
                zstd_trials.append((len(ordinary), f"{source_type} · {kind}", body))
                zstd_trials.sort(key=lambda item: item[0])
                del zstd_trials[2:]
            if use_passes and body.startswith(b"COLS"):
                fields_layout = body
            if (use_column_phases and source_type in ("CSV", "TSV") and kind == "Feld-Spuren"
                    and len(content) >= BLOCK and len(body) <= 2 * len(content) + 24):
                models.extend(_column_phase_candidates(body, source_type))
        models.extend((10, _strong_deflate(body), f"{kind} + Deflate")
                      for kind, body in _quantized_variants(content))
        if models:
            if not pdf_options:
                options.append((2, _strong_deflate(content), "Deflate ohne Strukturmodell · stark"))
            structure_gain = min(len(value) for _, value, _ in options) - min(len(value) for _, value, _ in models)
            options.extend(models)
            sizes.update({label: overhead + len(value) for _, value, label in options})
    mode, payload, label = min(options, key=lambda item: len(item[1]))
    chosen_phase = label.removesuffix(" + Deflate") if mode not in (0, 2) else None
    chosen_round = int(mode != 0)
    chosen_packer = "Deflate" if mode not in (0, 1, 4, 6) else None
    transforms = ()
    if use_passes:
        # Keep the new column-phase format as a standalone candidate. Older
        # multipass decoders can still read every permitted inner mode.
        first = min((item for item in options if item[0] != 11), key=lambda item: len(item[1]))
        start_mode, start_payload, start_label = first
        phase = start_label.removesuffix(" + Deflate") if start_mode not in (0, 2) else None
        packer = "Deflate" if start_mode not in (0, 1, 4, 6) else None
        starts = [(start_mode, start_payload, "Mehrfachkompression", packer, phase)]
        if fields_layout is not None and source_type == "CSV":
            filtered = _strong_deflate(fields_layout, zlib.Z_FILTERED)
            strategy = "CSV-Feldspuren mit Deflate-Filter"
            sizes[strategy] = overhead + len(filtered)
            starts.append((10, filtered, strategy, "Deflate (Z_FILTERED)", "CSV · Feld-Spuren"))
            if len(filtered) < len(payload):
                mode, payload, label = 10, filtered, strategy
                chosen_round, chosen_packer, chosen_phase = 1, "Deflate (Z_FILTERED)", "CSV · Feld-Spuren"
        for first_mode, first_payload, strategy, first_packer, first_phase in starts:
            for rounds, framed in _repeat_candidates(first_mode, first_payload):
                candidate = f"{strategy} · {rounds} Durchläufe"
                sizes[candidate] = overhead + len(framed)
                if len(framed) < min(len(first_payload), len(payload)):
                    mode, payload, label = _PASSES_MODE, framed, candidate
                    chosen_round, chosen_packer, chosen_phase = rounds, first_packer, first_phase
                    transforms = tuple(framed[2:2 + 5 * framed[1]:5])
    zstd_measured = 0
    for _, structure, layout in zstd_trials:
        encoded = _encode_zstd(layout, zstd_binary)
        if encoded is None:
            continue
        zstd_measured += 1
        candidate = structure + " + Zstd"
        sizes[candidate] = overhead + len(encoded)
        if len(encoded) < len(payload):
            mode, payload, label = _ZSTD_MODE, encoded, candidate
            chosen_phase, chosen_round, chosen_packer, transforms = structure, 1, "Zstd", ()
    rounded_passes = tuple(i + 2 for i, transform in enumerate(transforms) if transform in (2, 3))
    archive = HEADER.pack(MAGIC, mode, 0, len(name), len(content), zlib.crc32(content)) + name + payload
    return archive, {"mode": label, "sizes": sizes, "pdf_gain": pdf_gain,
                     "selection": {"phase": chosen_phase, "round": chosen_round,
                                   "packer": chosen_packer, "steps": transforms},
                     "zstd_available": zstd_binary is not None, "zstd_measured": zstd_measured,
                     "source_type": source_type, "structure_gain": structure_gain, "rounded_passes": rounded_passes,
                     "generator_blocks": generators if mode in (6, 7) else 0,
                     "generator_gain": baseline - min(sizes[names[6]], sizes[names[7]]) if generators else None,
                     "modeled_blocks": mixed_models if mode in (4, 5) else modeled_blocks if mode in (1, 3) else 0,
                     "phase_gain": (sizes[names[2]] - min(phase_sizes))
                     if modeled_blocks or mixed_models else None}


def pack(content: bytes, filename: str, *, generator_hint: GeneratorHint | None = None,
         use_passes: bool = False, use_zstd: bool = False) -> bytes:
    """Pick the smallest complete payload; a producer hint is only a prediction."""
    return _pack_with_profile(content, filename, generator_hint=generator_hint, use_passes=use_passes,
                              use_zstd=use_zstd)[0]


def compare(content: bytes, filename: str, *, phase_profile: dict | None = None, use_passes: bool = False,
            use_zstd: bool = False, include_phasepack: bool = True,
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
        archive, profile = _pack_with_profile(content, filename, use_passes=use_passes, use_zstd=use_zstd)
        if phase_profile is not None:
            phase_profile.update(profile)
        return archive

    if include_phasepack:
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
