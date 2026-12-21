#!/usr/bin/env python3
"""Resume an OSM download and rebuild its local address index."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from app.osm_address import GEOFABRIK_REGIONS, LocalAddressIndex
from app.osm_download_space import write_download_failure_status
from tools.index_worker import lower_process_priority
from tools.osm_index_worker import run_osm_index


def run_osm_download(root: str | Path, region: str) -> int:
    index = LocalAddressIndex(root)
    if region not in GEOFABRIK_REGIONS:
        index._write_status(state="error", error="Unbekannte Geofabrik-Region.")
        return 2
    lower_process_priority()
    try:
        source = index.download_region(region)
    except Exception as exc:
        print(f"OSM-Download fehlgeschlagen: {exc}", file=sys.stderr, flush=True)
        # Status reads can also fail on an exhausted volume. Keep both
        # operations inside the existing failure-status boundary.
        def record_failure(**values):
            index._write_status(ready=index.status().get("ready", False), **values)

        write_download_failure_status(
            record_failure, state="error",
            resumable=True,
            error=str(exc)[:500],
        )
        return 1
    print(f"OSM-Download abgeschlossen: {source}", flush=True)
    return run_osm_index(root, force=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="SimpleOffice4Me OSM download worker")
    parser.add_argument("--root", type=Path)
    parser.add_argument("--region", choices=tuple(GEOFABRIK_REGIONS))
    args = parser.parse_args()
    root = args.root or os.environ.get("SIMPLEOFFICE_WORKER_ROOT")
    if not root:
        parser.error("--root oder SIMPLEOFFICE_WORKER_ROOT ist erforderlich")
    region = args.region or os.environ.get("SIMPLEOFFICE_OSM_REGION")
    if not region:
        parser.error("--region oder SIMPLEOFFICE_OSM_REGION ist erforderlich")
    raise SystemExit(run_osm_download(root, region))


if __name__ == "__main__":
    main()
