"""Keep the temporary Pillow exception visible and limited to one audited artifact."""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timezone

CUTOFF = datetime(2027, 1, 1, tzinfo=timezone.utc)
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


def main(args: list[str], *, now: datetime | None = None) -> int:
    if args not in ([], ["."]):
        print("Unexpected dependency audit scope", file=sys.stderr)
        return 2
    command = [sys.executable, "-m", "pip_audit", *args]
    try:
        current = now if now is not None else datetime.now(timezone.utc)
        in_window = current.tzinfo is not None and current < CUTOFF
    except (OSError, ValueError, OverflowError):
        in_window = False
    if not in_window:
        return subprocess.run(command, check=False).returncode
    result = subprocess.run([*command, "--format=json", "--aliases=on", "--desc=off"],
                            stdout=subprocess.PIPE, text=True, check=False)
    sys.stdout.write(result.stdout)
    if result.returncode != 1:
        return result.returncode
    try:
        accepted = is_only_accepted_finding(json.loads(result.stdout))
    except (ValueError, RecursionError):
        accepted = False
    if not accepted:
        return result.returncode
    print(f"Temporarily accepted: Pillow 13.0.0 / {ADVISORY}, until {CUTOFF.isoformat()}. "
          "The dependency is still affected.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
