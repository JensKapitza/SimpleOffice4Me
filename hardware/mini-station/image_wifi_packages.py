"""Summarize selected packages from a Debian image, not the host."""
import argparse
import json
import re
import sys

PACKAGES = (
    "firmware-brcm80211", "hostapd", "iw", "iwd", "network-manager", "raspi-firmware", "wpasupplicant",
)
CSI_PACKAGES = (
    "gstreamer1.0-libcamera", "gstreamer1.0-plugins-base", "gstreamer1.0-plugins-good",
    "gstreamer1.0-tools", "libcamera-ipa", "libcamera-tools",
)
COCKPIT_PACKAGES = ("cockpit", "cockpit-bridge", "cockpit-system", "cockpit-ws")
_MAX = 8 * 1024 * 1024
_VERSION = re.compile(r"[0-9A-Za-z.+:~\-]{1,160}")


def inventory(status, packages=PACKAGES):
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
        if package not in packages:
            continue
        if package in seen:
            raise ValueError("duplicate package")
        seen.add(package)
        state = fields.get("Status", "").split()
        if len(state) != 3:
            raise ValueError("invalid package state")
        if state[1:] != ["ok", "installed"]:
            continue
        version = fields.get("Version", "")
        if not _VERSION.fullmatch(version):
            raise ValueError("invalid package version")
        found[package] = version
    return {"schema": 1, "source": "image-dpkg-status",
            "packages": {name: found.get(name) for name in packages}}


def cockpit_inventory(status, socket_mask):
    report = inventory(status, COCKPIT_PACKAGES)
    if not all(report["packages"].values()):
        raise ValueError("Cockpit and its web administration packages must be installed")
    if socket_mask != "/dev/null":
        raise ValueError("Cockpit socket must remain masked in the exported image")
    return {**report, "socket": "masked"}


def csi_inventory(status):
    report = inventory(status, CSI_PACKAGES)
    if not all(report["packages"].values()):
        raise ValueError("The opt-in camera image must contain all native CSI packages")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--cockpit-socket-mask")
    mode.add_argument("--csi-camera", action="store_true")
    args = parser.parse_args()
    data = sys.stdin.buffer.read(_MAX + 1)
    if len(data) > _MAX:
        raise SystemExit("Package database exceeds expected size")
    status = data.decode("utf-8")
    if args.csi_camera:
        report = csi_inventory(status)
    elif args.cockpit_socket_mask is None:
        report = inventory(status)
    else:
        report = cockpit_inventory(status, args.cockpit_socket_mask)
    print(json.dumps(report, sort_keys=True))
