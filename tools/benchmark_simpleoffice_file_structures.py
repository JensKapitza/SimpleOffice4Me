"""Measure the exact PhasePack archives with and without structure analysis."""
import argparse
import hashlib
from pathlib import Path
import statistics
import time

from app.simpleoffice_file import LIMIT, _pack_with_profile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path)
    args = parser.parse_args()
    print("| Datei | Erkannt | Original (B) | Ohne Analyse (B / ms) | Mit Analyse (B / ms) | Gewinner |")
    print("| --- | --- | ---: | ---: | ---: | --- |")
    for path in args.files:
        with path.open("rb") as source:
            data = source.read(LIMIT + 1)
        if len(data) > LIMIT:
            parser.error(f"{path.name}: input exceeds {LIMIT} bytes")
        runs = []
        for enabled in (False, True):
            times = []
            for _ in range(3):
                start = time.perf_counter()
                packed, profile = _pack_with_profile(data, path.name, use_structure=enabled)
                times.append((time.perf_counter() - start) * 1000)
            runs.append(f"{len(packed)} / {statistics.median(times):.2f}")
        print(f"| {path.name} | {profile['source_type'] or '—'} | {len(data)} | "
              f"{runs[0]} | {runs[1]} | {profile['mode']} |", flush=True)
        for label, size in profile["sizes"].items():
            if label.startswith(f"{profile['source_type']} · "):
                print(f"| {path.name}: Kandidat | — | — | — | {size} | {label} |", flush=True)
        print(f"SHA-256 {path.name}: {hashlib.sha256(data).hexdigest()}", flush=True)


if __name__ == "__main__":
    main()
