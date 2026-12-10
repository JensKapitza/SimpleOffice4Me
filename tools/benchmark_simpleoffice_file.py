"""Reproduce the SimpleOffice PhasePack size and pack-time comparison."""
from __future__ import annotations

import hashlib
import platform
import statistics

from app.simpleoffice_file import compare


def fixtures():
    motif = hashlib.shake_256(b"phase example motif").digest(509)
    config = b"# SimpleOffice example\n[backup]\nenabled=true\nretention_days=14\n"
    yield "Mini-Konfiguration", config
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
        runs = [dict((name, (size, ms)) for name, size, ms in compare(blob, "beispiel.bin")) for _ in range(3)]
        for name, (size, _) in runs[0].items():
            timed = [run[name][1] for run in runs if run[name][1] is not None]
            print(f"| {label} ({len(blob)}) | {name} | "
                  + (f"{size} | {len(blob) - size} | {statistics.median(timed):.2f}" if size is not None
                     else "nicht gemessen | – | –") + " |", flush=True)


if __name__ == "__main__":
    main()
