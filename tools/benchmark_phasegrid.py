"""Reproduce the PhaseGrid comparison on deterministic data and optional local inputs."""
from __future__ import annotations

import argparse
import bz2
import hashlib
import math
from pathlib import Path
import shutil
import statistics
import subprocess
import time
import zlib

from tools.phasegrid_codec import LIMIT, pack, unpack


def make_wave(periods, size=1 << 20):
    noise = hashlib.shake_256(b"noise").digest(size)
    amplitudes = (75,) if len(periods) == 1 else (50, 29)
    return bytes(120 + sum(round(amp * math.sin(2 * math.pi * i / p))
                           for p, amp in zip(periods, amplitudes)) + noise[i] % 5 - 2 for i in range(size))


def sample(name, raw, repeat):
    all_runs = []
    for _ in range(repeat):
        t = time.perf_counter()
        archive, report = pack(raw)
        all_runs.append((time.perf_counter() - t) * 1000)
        if unpack(archive) != raw:
            raise RuntimeError("PhaseGrid roundtrip mismatch")
    profiles = [("Bzip2 9", lambda b: bz2.compress(b, 9), bz2.decompress),
                ("Deflate 9", lambda b: zlib.compress(b, 9), zlib.decompress)]
    zstd = shutil.which("zstd")
    if zstd:
        for i in (3, 19):
            profiles.append((f"Zstd -{i}",
                             lambda b, i=i: subprocess.check_output(
                                 [zstd, "-q", "-T1", f"-{i}", "-c"], input=b),
                             lambda b: subprocess.check_output([zstd, "-q", "-d", "-c"], input=b)))
    rivals = []
    for method, encode, decode in profiles:
        times = []
        for _ in range(repeat):
            t = time.perf_counter()
            other = encode(raw)
            times.append((time.perf_counter() - t) * 1000)
            if decode(other) != raw:
                raise RuntimeError(f"{method} roundtrip mismatch")
        rivals.append((len(other), method, round(statistics.median(times))))
    rivals.sort()
    size, best, best_ms = rivals[0]
    worst_size, worst, worst_ms = rivals[-1]
    phase = "+".join(f"{p} ({rule[0]} Punkte)" if rule[0] else str(p)
                     for p, rule in zip(report["periods"], report["rules"]))
    phase = phase or ("—" if report["coding"] == "raw" else report["coding"])
    print(f"| {name} | {phase} | {report['round']} | {len(raw)} | {len(archive)} / "
          f"{round(statistics.median(all_runs))} | {best} {size} / {best_ms} | {worst} {worst_size} / {worst_ms} |",
          flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeat", type=int, default=3, choices=(1, 2, 3))
    parser.add_argument("inputs", type=Path, nargs="*")
    args = parser.parse_args()
    cases = [("Sinus + Rauschen", make_wave((257,))),
             ("Zwei Wellen + Rauschen", make_wave((67, 97))),
             ("Neue Zufallsdaten", hashlib.shake_256(b"unknown holdout").digest(1 << 20))]
    for path in args.inputs:
        with path.open("rb") as source:
            data = source.read(LIMIT + 1)
        if len(data) > LIMIT:
            parser.error(f"{path.name}: larger than 16 MiB")
        cases.append((path.name.replace("|", "/").replace(chr(10), " "), data))
    print("| Datei | Perioden oder Symbolmodus | Runde | Original B | PhaseGrid B/ms | Bester direkt B/ms | Schlechtester direkt B/ms |", flush=True)
    print("|---|---|---:|---:|---|---|---|", flush=True)
    for name, raw in cases:
        sample(name, raw, args.repeat)


if __name__ == "__main__":
    main()
