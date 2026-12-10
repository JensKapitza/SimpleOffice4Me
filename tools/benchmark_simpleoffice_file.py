"""Reproduce the SimpleOffice PhasePack size and pack-time comparison."""
from __future__ import annotations

import hashlib
import math
import os
import platform
import statistics

from app.simpleoffice_file import compare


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


def main():
    print(f"Python {platform.python_version()}, {platform.machine()}, {platform.system()}; Median aus 3 Packläufen.")
    print("| Datensatz | Format | Archiv (Byte) | Ersparnis (Byte) | Zeit (ms) |")
    print("|---|---|---:|---:|---:|")
    for label, blob in fixtures():
        profile = {}
        runs = [dict((name, (size, ms)) for name, size, ms in compare(blob, "beispiel.bin", phase_profile=profile)) for _ in range(3)]
        if os.environ.get("SIMPLEOFFICE_REQUIRE_7Z") == "1" and any(
            run[name][0] is None for run in runs for name in ("7z LZMA2 · schnell", "7z LZMA2 · klein")
        ):
            raise RuntimeError(f"7-Zip benchmark or extraction failed: {label}")
        for name, (size, _) in runs[0].items():
            timed = [run[name][1] for run in runs if run[name][1] is not None]
            print(f"| {label} ({len(blob)}) | {name} | "
                  + (f"{size} | {len(blob) - size} | {statistics.median(timed):.2f}" if size is not None
                     else "nicht gemessen | – | –") + " |", flush=True)
        gain = profile["phase_gain"]
        phase_result = f"Phasenvorteil {gain} B" if gain is not None else "kein Phasenmodell"
        print(f"| {label}: PhasePack-Modus | {profile['mode']} | – | {phase_result} | – |")


if __name__ == "__main__":
    main()
