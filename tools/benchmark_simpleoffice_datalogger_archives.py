"""Measure archives from SimpleOffice's own CSV exporter with seeded readings."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
from math import sin
import os
import statistics

from app.datalogger_reporting import csv_content
from app.simpleoffice_file import compare


def datalogger_fixture(label: str, count: int = 10000) -> bytes:
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    rows = []
    for i in range(count):
        measured = start + timedelta(seconds=i * 10, milliseconds=37 if i % 17 == 0 else 0)
        timeout = i % 97 == 0
        rows.append({
            "measured_at": measured.isoformat(),
            "source_name": label,
            "source_kind": "sensor",
            "quality": "timeout" if timeout else "good",
            "value": None if timeout else round(19.2 + 1.5 * sin(i / 27) + .6 * sin(i / 103), 4),
            "error_code": "timeout" if timeout else None,
        })
    return csv_content({"channel_id": "temp-indoor-v1", "name": "Datenlogger Innenraum", "unit": "°C"},
                       rows).encode("utf-8")


SAMPLES = (
    ("normal.csv", "Mini-Station Innenraum"),
    ("quoted.csv", 'Mini-Station, "Innenraum"'),
    ("multiline.csv", 'Mini-Station, "Innenraum"\r\nAnbau'),
)
PROFILES = ("SimpleOffice PhasePack", "ZIP Deflate · 9", "ZIP LZMA", "7z LZMA2 · schnell", "7z LZMA2 · klein")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=3, choices=range(1, 6))
    args = parser.parse_args()
    print("| Dateiname | Format | Größe (Byte) | Median Packzeit (ms) |")
    print("| --- | --- | ---: | ---: |")
    for filename, label in SAMPLES:
        data = datalogger_fixture(label)
        profile = {}
        runs = [dict((name, (size, ms)) for name, size, ms in compare(data, filename, phase_profile=profile))
                for _ in range(args.runs)]
        for label in PROFILES:
            size, _ = runs[0][label]
            times = [run[label][1] for run in runs if run[label][1] is not None]
            if len(times) != len(runs):
                if os.environ.get("SIMPLEOFFICE_REQUIRE_7Z") == "1":
                    raise RuntimeError(f"{filename}: required profile unavailable: {label}")
                print(f"| {filename} | {label} | nicht gemessen | – |")
            else:
                print(f"| {filename} | {label} | {size} | {statistics.median(times):.2f} |")
        for model in ("Deflate ohne Strukturmodell · stark", "CSV · Zeichen-Spuren + Deflate", "CSV · Feld-Spuren + Deflate"):
            print(f"| {filename} | {model} | {profile['sizes'][model]} | – |")
        print(f"SHA-256 {filename}: {hashlib.sha256(data).hexdigest()}; Original {len(data)} B", flush=True)


if __name__ == "__main__":
    main()
