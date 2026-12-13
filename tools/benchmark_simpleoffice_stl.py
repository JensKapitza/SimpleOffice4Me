"""Measure selected STL models, untransformed PhasePack and real archive alternatives."""
import argparse
import hashlib
from pathlib import Path
import time

from app.simpleoffice_file import LIMIT, _pack_with_profile, compare
from tests.test_simpleoffice_file_stl import fixture


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="*", type=Path)
    parser.add_argument("--require-7z", action="store_true")
    args = parser.parse_args()
    if args.files:
        for path in args.files:
            if path.stat().st_size > LIMIT:
                parser.error(f"{path}: PhasePack limit is {LIMIT} bytes")
    inputs = ((p.name, p.read_bytes()) for p in args.files) if args.files else (
        ("mesh-small.stl", fixture(180)), ("mesh-1mib.stl", fixture(22_000)))
    for name, raw in inputs:
        profile = {}
        rows = compare(raw, name, phase_profile=profile)
        start = time.perf_counter()
        baseline, _ = _pack_with_profile(raw, name, use_structure=False)
        print(f"{name}: {len(raw)} bytes, SHA256 {hashlib.sha256(raw).hexdigest()}")
        print(f"  PhasePack ohne Struktur: {len(baseline)} B / {(time.perf_counter()-start)*1000:.1f} ms")
        print(f"  Gewählt: {profile['mode']}")
        for label, size in profile["sizes"].items():
            if label.startswith("STL ·"):
                print(f"  {label}: {size} B")
        for label, size, ms in rows:
            if size is not None:
                print(f"  {label}: {size} B / {ms:.1f} ms")
            elif args.require_7z and label.startswith("7z "):
                raise SystemExit(f"{label} missing exact 7-Zip round trip")


if __name__ == "__main__":
    main()
