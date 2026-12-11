"""Reproduce the SimpleOffice PhasePack size and pack-time comparison."""
from __future__ import annotations

import argparse
import hashlib
import itertools
import math
import os
import platform
import statistics
import time
from pathlib import Path

from app.simpleoffice_file import LIMIT, _pack_with_profile, compare
from app.simpleoffice_file_generators import GeneratorHint, predict


def fixtures():
    motif = hashlib.shake_256(b"phase example motif").digest(509)
    config = b"# SimpleOffice example\n[backup]\nenabled=true\nretention_days=14\n"
    yield "Mini-Konfiguration", config
    size = 1048576
    waves = bytes(round(127.5 + 110 * math.sin(2 * math.pi * index / 509)) for index in range(size))
    drifted = bytes(round(127.5 + 110 * math.sin(2 * math.pi * index / 509 + 30 * (index / size)**2))
                    for index in range(size))
    yield "1 MiB Sinus", waves
    yield "1 MiB Sinus mit Drift", drifted
    sensor = bytearray(b"sample;temp_c;millivolts\n")
    for i in range(100000):
        sensor.extend(f"{i:07d};{20 + 2 * math.sin(i / 51):.3f};{3300 + (i % 173):04d}\n".encode())
        if len(sensor) >= size:
            break
    yield "1 MiB Sensor-CSV", bytes(sensor[:size])
    yield "1 MiB neue Phase je 4 KiB", b"".join(
        (hashlib.shake_256(f"phase-{index}".encode()).digest(137) * 30)[:4096]
        for index in range(256)
    )
    for size in (1048576, 4194304):
        exact = (motif * (size // len(motif) + 1))[:size]
        changed = bytearray(exact)
        for i in range(233, size, 223):
            changed[i] ^= 251
        yield f"{size // 1048576} MiB periodisch + Abweichungen", bytes(changed)
        yield f"{size // 1048576} MiB Pseudozufall", hashlib.shake_256(b"random benchmark").digest(size)


def generator_fixtures():
    size = 1 << 20
    signal = predict(1, 0x9FE5A025, size)
    yield "1 MiB Xorshift32", signal
    pulse = (0, 12, 21, 12, 0, -12, -21, -12)
    overlay = bytearray((v + (pulse[i % 79] if i % 79 < len(pulse) else 0)) & 255
                        for i, v in enumerate(signal))
    for i in range(0, size, 250007):
        overlay[i] ^= 7
    yield "1 MiB Startwert + Wellenpuls + Korrekturen", bytes(overlay)


def continuous_fixture():
    # A fixed quantized sine: 79 positions, nonzero at 78. Unlike a short pulse,
    # this leaves no complete unchanged word in the phase used by the fixture.
    wave = (
        0, 2, 3, 5, 7, 8, 10, 11, 12, 14, 15, 16, 17, 18, 19, 20, 20, 20, 21, 21,
        21, 21, 21, 20, 20, 19, 18, 18, 17, 16, 14, 13, 12, 10, 9, 7, 6, 4, 2, 1,
        -1, -2, -4, -6, -7, -9, -10, -12, -13, -14, -16, -17, -18, -18, -19, -20,
        -20, -21, -21, -21, -21, -21, -20, -20, -20, -19, -18, -17, -16, -15,
        -14, -12, -11, -10, -8, -7, -5, -3, -2,
    )
    hint = GeneratorHint(1, 0x9FE5A025)
    data = bytes((value + wave[i % len(wave)]) & 255
                 for i, value in enumerate(predict(hint.family, hint.state, 1 << 20)))
    return data, hint


def benchmark_continuous_hint():
    data, hint = continuous_fixture()
    profiles = (
        ("PhasePack ohne Generator-Suche", False, None),
        ("Automatische Generator-Suche", True, None),
        ("Falscher Startwert", True, GeneratorHint(1, 17)),
        ("Passender Startwert", True, hint),
    )
    for label, enable, profile in profiles:
        times = []
        for _ in range(3):
            start = time.perf_counter()
            packed, _ = _pack_with_profile(data, "dauerwelle.bin", use_generators=enable, generator_hint=profile)
            times.append((time.perf_counter() - start) * 1000)
        print(f"| 1 MiB durchgehende Welle + Generator | {label} | {len(packed)} | "
              f"{len(data) - len(packed)} | {statistics.median(times):.2f} |", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hints-only", action="store_true", help="Only compare the reproducible continuous-wave fixture")
    parser.add_argument("--generators-only", action="store_true", help="Run the synthetic generator cases only")
    parser.add_argument("files", nargs="*", type=Path, help="Additional local files, 1–4 MiB")
    args = parser.parse_args()

    def real_files():
        for path in args.files:
            with path.open("rb") as source:
                data = source.read(LIMIT + 1)
            if not (1 << 20) <= len(data) <= LIMIT:
                parser.error(f"{path.name}: expected 1–4 MiB")
            print(f"Echte Datei: {path.name}; {len(data)} B; SHA-256 {hashlib.sha256(data).hexdigest()}")
            yield path.name, data, path.name

    print(f"Python {platform.python_version()}, {platform.machine()}, {platform.system()}; Median aus 3 Packläufen.")
    print("| Datensatz | Format | Archiv (Byte) | Ersparnis (Byte) | Zeit (ms) |")
    print("|---|---|---:|---:|---:|")
    if args.hints_only:
        benchmark_continuous_hint()
        return
    synthetic = itertools.chain(() if args.generators_only else fixtures(), generator_fixtures())
    samples = ((label, blob, "beispiel.bin") for label, blob in synthetic)
    for label, blob, archive_name in itertools.chain(samples, real_files()):
        profile = {}
        runs = [dict((name, (size, ms)) for name, size, ms in compare(blob, archive_name, phase_profile=profile)) for _ in range(3)]
        if os.environ.get("SIMPLEOFFICE_REQUIRE_7Z") == "1" and any(
            run[name][0] is None for run in runs for name in ("7z LZMA2 · schnell", "7z LZMA2 · klein")
        ):
            raise RuntimeError(f"7-Zip benchmark or extraction failed: {label}")
        for name, (size, _) in runs[0].items():
            timed = [run[name][1] for run in runs if run[name][1] is not None]
            print(f"| {label} ({len(blob)}) | {name} | "
                  + (f"{size} | {len(blob) - size} | {statistics.median(timed):.2f}" if size is not None
                     else "nicht gemessen | – | –") + " |", flush=True)
        baseline_ms = []
        for _ in range(3):
            start = time.perf_counter()
            baseline, _ = _pack_with_profile(blob, archive_name, use_generators=False)
            baseline_ms.append((time.perf_counter() - start) * 1000)
        print(f"| {label} ({len(blob)}) | PhasePack ohne Generator-Suche | {len(baseline)} | "
              f"{len(blob) - len(baseline)} | {statistics.median(baseline_ms):.2f} |", flush=True)
        gain = profile["phase_gain"]
        phase_result = f"Phasenvorteil {gain} B" if gain is not None else "kein Phasenmodell"
        generator_gain = profile["generator_gain"]
        generator_result = (f"Generatorvorteil {generator_gain} B; {profile['generator_blocks']} gewählte Blöcke"
                            if generator_gain is not None else "kein Generatormodell")
        print(f"| {label}: PhasePack-Modus | {profile['mode']} | – | {phase_result}; {generator_result} | – |")

        if profile["pdf_gain"] is not None:
            for name, size in profile["sizes"].items():
                print(f"| {label}: PDF-Profil | {name} | {size} | {len(blob) - size} | – |")
    benchmark_continuous_hint()


if __name__ == "__main__":
    main()
