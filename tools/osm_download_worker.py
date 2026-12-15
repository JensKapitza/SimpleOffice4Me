#!/usr/bin/env python3
"""Resume an OSM download and rebuild its local address index."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from app.osm_address import GEOFABRIK_REGIONS, LocalAddressIndex
from app.osm_download_space import disk_exhausted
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
        try:
            index._write_status(
                state="error", ready=index.status().get("ready", False),
                resumable=True, error=str(exc)[:500],
            )
        except OSError as status_error:
            if not disk_exhausted(status_error):
                raise
            print("OSM-Status konnte nicht gespeichert werden: Speicherplatz oder Quote erschöpft.",
                  file=sys.stderr, flush=True)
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
