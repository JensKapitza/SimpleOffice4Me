"""Compare complete archives for the TIFF profile with honest references."""
from __future__ import annotations

import argparse
import hashlib
import statistics

from app.simpleoffice_file import compare
from tests.test_simpleoffice_file_tiff import fixture


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=3, choices=range(1, 6))
    parser.add_argument("--require-7z", action="store_true")
    args = parser.parse_args()
    name = "tiff-rgb.tif"
    data = fixture()
    sizes = {}
    runs = [dict((k, (n, t)) for k, n, t in compare(data, name, phase_profile=sizes)) for _ in range(args.runs)]
    print(f"TIFF SHA-256 {hashlib.sha256(data).hexdigest()}; {len(data)} B; Gewinner {sizes['mode']}")
    print("| TIFF-Profil | Größe (Byte) | Median Packzeit (ms) |\n| --- | ---: | ---: |")
    for profile in ("SimpleOffice PhasePack", "ZIP Deflate · 9", "ZIP LZMA", "7z LZMA2 · schnell", "7z LZMA2 · klein"):
        size = runs[0][profile][0]
        times = [run[profile][1] for run in runs if run[profile][1] is not None]
        if len(times) != len(runs):
            if args.require_7z:
                raise RuntimeError(f"Required reference is unavailable: {profile}")
            print(f"| {profile} | nicht gemessen | – |")
        else:
            print(f"| {profile} | {size} | {statistics.median(times):.2f} |")
    for profile, size in sizes["sizes"].items():
        if profile.startswith("TIFF · ") or profile == "Deflate ohne Strukturmodell · stark":
            print(f"| {profile} | {size} | – |")


if __name__ == "__main__":
    main()
