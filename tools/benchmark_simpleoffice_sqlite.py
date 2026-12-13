"""Measure archives of SQLite-produced fixtures; no production DB access."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import statistics
import tempfile
import time

from app.simpleoffice_file import _pack_with_profile, compare
from tests.test_simpleoffice_file_sqlite import fixture

PROFILES = ("SimpleOffice PhasePack", "ZIP Deflate · 9", "ZIP LZMA", "7z LZMA2 · schnell", "7z LZMA2 · klein")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=3, choices=range(1, 6))
    parser.add_argument("--require-7z", action="store_true")
    parser.add_argument("--page-size", type=int, choices=(1024, 4096, 8192))
    args = parser.parse_args()
    print("| Dateiname | Format | Größe (Byte) | Median Packzeit (ms) |")
    print("| --- | --- | ---: | ---: |")
    with tempfile.TemporaryDirectory() as work:
        for page in (args.page_size,) if args.page_size else (1024, 4096, 8192):
            path = Path(work) / f"snapshot-{page}.db"
            data = fixture(path, page)
            profile, basetimes = {}, []
            modes = [dict((name, (size, ms)) for name, size, ms in compare(data, path.name, phase_profile=profile))
                     for _ in range(args.runs)]
            for _ in range(args.runs):
                start = time.perf_counter()
                baseline, _ = _pack_with_profile(data, path.name, use_structure=False)
                basetimes.append((time.perf_counter() - start) * 1000)
            for name in PROFILES:
                size, _ = modes[0][name]
                times = [run[name][1] for run in modes if run[name][1] is not None]
                if len(times) != len(modes):
                    if args.require_7z:
                        raise RuntimeError(f"{path.name}: required profile unavailable: {name}")
                    print(f"| {path.name} | {name} | nicht gemessen | – |")
                else:
                    print(f"| {path.name} | {name} | {size} | {statistics.median(times):.2f} |")
            print(f"| {path.name} | PhasePack ohne Struktur | {len(baseline)} | {statistics.median(basetimes):.2f} |")
            print(f"| {path.name} | Deflate ohne Strukturmodell · stark | "
                  f"{profile['sizes']['Deflate ohne Strukturmodell · stark']} | – |")
            print(f"SHA-256 {path.name}: {hashlib.sha256(data).hexdigest()}; Original {len(data)} B; "
                  f"Gewinner {profile['mode']}", flush=True)


if __name__ == "__main__":
    main()
