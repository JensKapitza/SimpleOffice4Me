"""Read-only WLAN capability summary; never creates or joins a network."""
import json
from pathlib import Path
import re
import subprocess

_MAX_BYTES = 262144
_IW = (Path("/usr/sbin/iw"), Path("/usr/bin/iw"))
_COMBINATION = re.compile(r"#\{\s*([^}]+)}\s*<=\s*(\d+)")
_REQUIRED = {"managed", "AP"}


def _combo_channels(line):
    groups = [(set(names.strip().split(", ")), int(limit)) for names, limit in _COMBINATION.findall(line)]
    available = set().union(*(names for names, _limit in groups))
    total = re.search(r"\btotal\s*<=\s*(\d+)", line)
    channels = re.search(r"#channels\s*<=\s*(\d+)", line)
    if not (_REQUIRED <= available and total and int(total[1]) >= 2 and channels):
        return 0
    if any(len(names & _REQUIRED) > limit for names, limit in groups):
        return 0
    return int(channels[1])


def summarize(text):
    """Report only declared capabilities, never SSIDs, addresses or radio identifiers."""
    result = []
    for radio in re.split(r"(?m)^Wiphy\s+\S+\s*$", text)[1:]:
        modes, combinations = [], []
        section = None
        for line in radio.splitlines():
            item = line.strip()
            if item == "Supported interface modes:":
                section = "modes"
            elif item == "valid interface combinations:":
                section = "combos"
            elif item.startswith("*"):
                if section == "modes":
                    modes.append(item[1:].strip())
                elif section == "combos":
                    combinations.append(item[1:].strip())
            elif section == "combos" and combinations and item.startswith(("total ", "#channels ", "#{")):
                combinations[-1] += " " + item
            elif item:
                section = None
        maximum = max(map(_combo_channels, combinations), default=0) if _REQUIRED <= set(modes) else 0
        result.append({"mesh_point_declared": "mesh point" in modes,
                       "ap_client_channels": maximum or None})
    return {"wifi_capabilities": "observed" if result else "unavailable", "radios": result}


def _unavailable(reason):
    # Fixed machine-readable causes; never emit stderr or identifiers.
    return {"wifi_capabilities": "unavailable", "reason": reason, "radios": []}


def probe():
    iw = next((path for path in _IW if path.is_file()), None)
    if iw is None:
        return _unavailable("iw_missing")
    try:
        completed = subprocess.run([iw, "list"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   check=True, timeout=4, env={"LC_ALL": "C", "PATH": "/usr/sbin:/usr/bin"})
    except subprocess.TimeoutExpired:
        return _unavailable("probe_timeout")
    except (OSError, subprocess.SubprocessError):
        return _unavailable("probe_failed")
    if len(completed.stdout) > _MAX_BYTES:
        return _unavailable("output_too_large")
    report = summarize(completed.stdout.decode("utf-8", errors="replace"))
    return report if report["radios"] else _unavailable("no_radio_reported")


if __name__ == "__main__":
    print(json.dumps(probe(), ensure_ascii=True, sort_keys=True))
