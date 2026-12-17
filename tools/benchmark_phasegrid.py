"""Measure the canonical PhaseGrid archive against real single-file profiles."""
from __future__ import annotations

import argparse
import hashlib
import math
from pathlib import Path
import shutil
import statistics
import subprocess
from tempfile import TemporaryDirectory
import time

from app import phase_archive, simpleoffice_file
from app.documents_routes_phasegrid import _zstd_profile


MIB = 1024 * 1024

VERIFY_JS = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const [js, packed, raw, filename] = process.argv.slice(1);
globalThis.crypto = require('node:crypto').webcrypto;
globalThis.fzstd = require(path.join(js, 'vendor/fzstd-0.1.1.js'));
for (const name of ['phasegrid_logger.js','phasegrid_decoder.js','simpleoffice_file_decoder.js',
                    'phasegrid_canvas.js','phase_archive.js'])
  require(path.join(js, name));
(async () => {
  const members = await SimpleOfficeArchive.unpack(fs.readFileSync(packed));
  assert.equal(members.length, 1);
  assert.equal(members[0].name, filename);
  assert.deepEqual(Buffer.from(members[0].content), fs.readFileSync(raw));
})().catch(err => { console.error(err); process.exitCode = 1; });
"""


def make_wave(periods, size=1 << 20):
    noise = hashlib.shake_256(b"noise").digest(size)
    amplitudes = (75,) if len(periods) == 1 else (50, 29)
    return bytes(120 + sum(round(amp * math.sin(2 * math.pi * i / p))
                           for p, amp in zip(periods, amplitudes)) + noise[i] % 5 - 2 for i in range(size))


def verify_offline(frame: bytes, raw: bytes, filename: str) -> None:
    js = Path(__file__).resolve().parents[1] / "static" / "js"
    with TemporaryDirectory(prefix="phasegrid-bench-") as work:
        source, archive = Path(work) / "raw", Path(work) / "data.phasegrid"
        source.write_bytes(raw)
        archive.write_bytes(frame)
        subprocess.run(["node", "-e", VERIFY_JS, str(js), str(archive), str(source),
                        simpleoffice_file.safe_filename(filename)], check=True, timeout=30)


def sample(label: str, filename: str, raw: bytes, repeat: int, required: tuple[str, ...]) -> None:
    durations = []
    measurements: dict[str, list[tuple[int, float]]] = {}
    fingerprint = None
    for _ in range(repeat):
        start = time.perf_counter()
        archive, report = phase_archive.pack(raw, filename)
        durations.append((time.perf_counter() - start) * 1000)
        digest = hashlib.sha256(archive).digest()
        if fingerprint is not None and digest != fingerprint:
            raise RuntimeError("repeated PhaseGrid output differs")
        fingerprint = digest
        verify_offline(archive, raw, filename)
        candidates = simpleoffice_file.compare(raw, filename, include_phasepack=False)
        candidates.extend(_zstd_profile(raw, level) for level in (3, 19))
        for method, size, elapsed in candidates:
            if size is not None and elapsed is not None and method not in {"TAR", "ZIP Store"}:
                measurements.setdefault(method, []).append((size, elapsed))
    for method in required:
        if len(measurements.get(method, [])) != repeat:
            raise RuntimeError(f"required profile not measured: {method}")
    ranked = sorted((int(statistics.median(size for size, _ in values)), method,
                     statistics.median(ms for _, ms in values))
                    for method, values in measurements.items() if len(values) == repeat)
    best = ranked[0] if ranked else None
    worst = ranked[-1] if ranked else None
    profile = ("PhasePack " + (report["phase"] or report["packer"] or "Rohbytes")
               if report["method"] == "phasepack" else
               "PhaseGrid " + ("+".join(map(str, report["grid"]["periods"])) or report["grid"]["coding"]))
    if "phasepack" not in report["sizes"]:
        profile += " (PhasePack nicht gemessen: > 4 MiB)"
    print(f"| {label} | {profile} | {report['round']} | {len(raw)} | {len(archive)} / "
          f"{statistics.median(durations):.1f} | {format_result(best)} | {format_result(worst)} |", flush=True)


def format_result(row) -> str:
    return f"{row[1]} {row[0]} / {row[2]:.1f}" if row is not None else "nicht gemessen"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeat", type=int, default=3, choices=(1, 2, 3))
    parser.add_argument("--require-7z", action="store_true")
    parser.add_argument("--require-zstd", action="store_true")
    parser.add_argument("inputs", type=Path, nargs="*")
    args = parser.parse_args()
    if not shutil.which("node"):
        parser.error("Node is required for verification with the actual offline decoder")
    seven = shutil.which("7zz") or shutil.which("7z")
    zstd = shutil.which("zstd")
    if args.require_7z and not seven:
        parser.error("7-Zip is required")
    if args.require_zstd and not zstd:
        parser.error("Zstd is required")
    motif = hashlib.shake_256(b"benchmark repeat").digest(2048) * 512
    config = (b"[sensor]\nsample_hz=12\nunit=mV\n" * 170)[:4096]
    cases = [
        ("2-KiB-Motiv", "samples.bin", motif),
        ("Sinus + Rauschen", "wave.bin", make_wave((257,))),
        ("Zwei Wellen + Rauschen", "wave2.bin", make_wave((67, 97))),
        ("Pseudozufall", "noise.bin", hashlib.shake_256(b"unknown holdout").digest(MIB)),
        ("Einzeldatei über 4 MiB · Wiederholmotiv", "large-motif.bin",
         hashlib.shake_256(b"benchmark large motif").digest(4096) * (5 * MIB // 4096)),
        ("Kleine Konfiguration", "fixture.ini", config),
    ]
    for path in args.inputs:
        with path.open("rb") as source:
            data = source.read(phase_archive.SINGLE_LIMIT + 1)
        if len(data) > phase_archive.SINGLE_LIMIT:
            parser.error(f"{path.name}: larger than {phase_archive.SINGLE_LIMIT // MIB} MiB")
        label = path.name.replace("|", "/").replace("\n", " ").replace("\r", " ")
        cases.append((label, path.name, data))
    count = "1 Lauf" if args.repeat == 1 else f"{args.repeat} Läufe"
    print(f"Archivgröße und Median der Packzeit (ms), {count} je Profil. "
          "ZIP/7-Zip enthalten Dateinamen; Zstd wird als einzelner Datenstrom ohne Dateiname gemessen.",
          flush=True)
    print("Zstd: -3 und -19, ein Thread." if zstd else "Zstd nicht verfügbar.", flush=True)
    print("7-Zip LZMA2: -mx=1 -md=1m / -mx=9 -md=4m -mfb=273, je ein Thread." if seven
          else "7-Zip nicht verfügbar.", flush=True)
    print("| Datei | Gewähltes Verfahren oder Phase | Runde | Original B | Abschluss B/ms | Bester Konkurrent B/ms | Schlechtester Konkurrent B/ms |", flush=True)
    print("|---|---|---:|---:|---|---|---|", flush=True)
    required = []
    if args.require_7z:
        required.extend(("7z LZMA2 · schnell", "7z LZMA2 · klein"))
    if args.require_zstd:
        required.extend(("Zstd · 3", "Zstd · 19"))
    for label, filename, raw in cases:
        sample(label, filename, raw, args.repeat, tuple(required))


if __name__ == "__main__":
    main()
