"""Keep the temporary Pillow exception visible and limited to one audited artifact."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

CUTOFF = datetime(2026, 12, 31, 23, tzinfo=timezone.utc)  # 2027-01-01 00:00 CET
ADVISORY = "CVE-2026-137940"


def is_only_accepted_finding(payload: object) -> bool:
    if not isinstance(payload, dict) or not isinstance(payload.get("dependencies"), list):
        return False
    matches = 0
    for dependency in payload["dependencies"]:
        if not isinstance(dependency, dict) or not isinstance(dependency.get("name"), str):
            return False
        if "skip_reason" in dependency:
            if "vulns" in dependency or dependency["name"].casefold() == "pillow":
                return False
            continue
        vulns = dependency.get("vulns")
        if not isinstance(vulns, list) or not isinstance(dependency.get("version"), str):
            return False
        for vuln in vulns:
            if not isinstance(vuln, dict) or not isinstance(vuln.get("id"), str):
                return False
            aliases = vuln.get("aliases", [])
            if not isinstance(aliases, list) or not all(isinstance(item, str) for item in aliases):
                return False
            if (dependency["name"].casefold() != "pillow" or dependency["version"] != "13.0.0"
                    or ADVISORY not in (vuln["id"], *aliases)):
                return False
            matches += 1
    return matches == 1


def check_audit(returncode: int, report: str, *, now: datetime | None = None) -> int:
    if returncode != 1:
        return returncode
    try:
        current = now if now is not None else datetime.now(timezone.utc)
        in_window = current.tzinfo is not None and current < CUTOFF
        accepted = in_window and is_only_accepted_finding(json.loads(report))
    except (OSError, ValueError, OverflowError, RecursionError):
        accepted = False
    if not accepted:
        return returncode
    print(f"Temporarily accepted: Pillow 13.0.0 / {ADVISORY}, until {CUTOFF.isoformat()}. "
          "The dependency is still affected.", file=sys.stderr)
    return 0


def main(args: list[str]) -> int:
    if len(args) != 2 or not args[0].isascii() or not args[0].isdecimal() or len(args[0]) > 3:
        return 2
    returncode = int(args[0])
    if returncode > 255:
        return 2
    report = Path(args[1]).read_text(encoding="utf-8")
    sys.stdout.write(report)
    return check_audit(returncode, report)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
