"""Validate and serialize a Mini-Station plan into a new local staging file."""

import argparse
import json
from pathlib import Path

from station_health import first_boot_plan


def stage_plan(source: Path, output: Path) -> None:
    result = first_boot_plan(source)
    if result["setup_plan"] != "valid":
        raise ValueError("Select a valid, protected SimpleOffice plan.json")
    with output.open("x", encoding="ascii") as target:
        json.dump(
            {"schema": 1, "station_id": result["station_id"], "scanner": result["scanner_requested"]},
            target,
            sort_keys=True,
        )
        target.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        stage_plan(args.source, args.output)
    except (OSError, ValueError):
        parser.exit(2, "No plan staged. Check plan.json and choose a new output file.\n")


if __name__ == "__main__":
    main()
