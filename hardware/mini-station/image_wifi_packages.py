"""Summarize installation state of WLAN packages from a Debian image, not the host."""
import json
import re
import sys

PACKAGES = (
    "firmware-brcm80211", "hostapd", "iw", "iwd", "network-manager", "raspi-firmware", "wpasupplicant",
)
_MAX = 8 * 1024 * 1024
_VERSION = re.compile(r"[0-9A-Za-z.+:~\-]{1,160}")


def inventory(status):
    if not status.strip():
        raise ValueError("missing package database")
    found = {}
    seen = set()
    for paragraph in re.split(r"\n\s*\n", status):
        fields = {}
        for line in paragraph.splitlines():
            if line.startswith(("Package: ", "Status: ", "Version: ")):
                name, value = line.split(": ", 1)
                if name in fields:
                    raise ValueError("duplicate package field")
                fields[name] = value
        package = fields.get("Package")
        if package not in PACKAGES:
            continue
        if package in seen:
            raise ValueError("duplicate WLAN package")
        seen.add(package)
        state = fields.get("Status", "").split()
        if len(state) != 3:
            raise ValueError("invalid package state")
        if state[1:] != ["ok", "installed"]:
            continue
        version = fields.get("Version", "")
        if not _VERSION.fullmatch(version):
            raise ValueError("invalid WLAN package version")
        found[package] = version
    return {"schema": 1, "source": "image-dpkg-status",
            "packages": {name: found.get(name) for name in PACKAGES}}


if __name__ == "__main__":
    data = sys.stdin.buffer.read(_MAX + 1)
    if len(data) > _MAX:
        raise SystemExit("Package database exceeds expected size")
    print(json.dumps(inventory(data.decode("utf-8")), sort_keys=True))
