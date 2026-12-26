"""Generate the v2 first-party PhasePack structured JSON benchmark corpus."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path


CORPUS_VERSION = "phasepack-structured-json-v2"
RECORD_COUNT = 8192
KINDS = ("document", "project", "contact", "invoice")
STATES = ("draft", "active", "on-hold", "closed", "archived")
AREAS = ("inventory", "sales", "operations", "planning", "service", "finance")


def corpus_bytes() -> bytes:
    records = []
    for index in range(RECORD_COUNT):
        area = AREAS[(index // 19) % len(AREAS)]
        record = {
            "id": f"{area}-{index:06d}",
            "type": KINDS[index % len(KINDS)],
            "revision": 1 + (index * 7) % 39,
            "state": STATES[(index // 5) % len(STATES)],
            "title": f"Synthetic {area} record {index:06d}",
            "summary": f"Grouped fixture for desk {(index * 7) % 211:03d} in {area}. Review origin and totals.",
            "relations": {
                "parent": f"group-{index // 19:03d}",
                "source": f"test-{(index * 991) % 100003:06d}",
                "related": [f"record-{(index * 3 + offset * 31) % RECORD_COUNT:06d}" for offset in range(3)],
            },
            "metrics": {
                "lines": 2 + (index * 11) % 79,
                "minor_units": (index * 20731 + 300) % 10000000,
                "flags": [bool(index & 1), bool(index & 8)],
            },
        }
        records.append(record)
    corpus = {"schema": CORPUS_VERSION, "records": records}
    return (json.dumps(corpus, ensure_ascii=True, separators=(",", ":"), sort_keys=True) + "\n").encode("ascii")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    payload = corpus_bytes()
    args.output.write_bytes(payload)
    print(f"{CORPUS_VERSION}: {len(payload)} bytes; SHA-256 {hashlib.sha256(payload).hexdigest()}")


if __name__ == "__main__":
    main()
