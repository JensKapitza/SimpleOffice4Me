"""A local boot readiness check for the scan station. It does not join a network."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from ipaddress import ip_address
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import subprocess
import tempfile
import time

SUPPORTED = ("Raspberry Pi Zero 2 W", "Raspberry Pi Zero W", "Raspberry Pi Zero",
             "Raspberry Pi 3 Model B Plus", "Raspberry Pi 3 Model B", "Raspberry Pi 5 Model B",
             "Raspberry Pi Model B Plus", "Raspberry Pi Model B")


IMAGE_TARGETS = {
    "trixie-armel-zero": ("Raspberry Pi Zero", "Raspberry Pi Zero W"),
    "trixie-arm64": ("Raspberry Pi Zero 2 W", "Raspberry Pi 3 Model B", "Raspberry Pi 3 Model B Plus"),
    "forky-arm64-preview": ("Raspberry Pi 5 Model B",),
    "trixie-amd64-test": ("x64 PC/VM",),
}
IMAGE_PROFILE_PATH = Path("/usr/share/simpleoffice-scanstation/image-profile")


def image_model_status(path: Path, hardware: str) -> dict[str, str]:
    try:
        with open_plan(path) as source:
            profile = source.read(40).decode("ascii").removesuffix("\n")
        targets = IMAGE_TARGETS.get(profile)
        if targets is None:
            return {"image_profile": "unknown", "image_model_match": "unknown"}
    except (OSError, ValueError):
        return {"image_profile": "unknown", "image_model_match": "unknown"}
    match = "unknown" if hardware == "unverified" else "target" if hardware in targets else "different"
    return {"image_profile": profile, "image_model_match": match}


MAX_PLAN_BYTES = 1024
STATION_ID = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?")


def first_boot_plan(path: Path) -> dict[str, str]:
    """Read only a versioned, local plan. Never join a network or expose raw input."""
    try:
        with open_plan(path) as source:
            raw = source.read(MAX_PLAN_BYTES + 1)
        if len(raw) > MAX_PLAN_BYTES:
            raise ValueError("plan exceeds limit")
        plan = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_keys)
        if not isinstance(plan, dict) or set(plan) != {"schema", "station_id", "scanner"}:
            raise ValueError("invalid plan fields")
        if type(plan["schema"]) is not int or plan["schema"] != 1:
            raise ValueError("unsupported plan version")
        station_id = plan["station_id"]
        if not isinstance(station_id, str) or not STATION_ID.fullmatch(station_id):
            raise ValueError("invalid station id")
        if plan["scanner"] not in ("usb-hid", "none"):
            raise ValueError("unsupported scanner")
        return {"setup_plan": "valid", "station_id": station_id, "scanner_requested": plan["scanner"]}
    except FileNotFoundError:
        return {"setup_plan": "not_provided"}
    except (OSError, ValueError, RecursionError):
        return {"setup_plan": "invalid"}


def open_plan(path: Path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        mode = os.fstat(fd).st_mode
        if not stat.S_ISREG(mode) or mode & 0o022:
            raise ValueError("expected a regular, protected plan")
        return os.fdopen(fd, "rb")
    except (OSError, ValueError):
        os.close(fd)
        raise


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate plan field")
        result[key] = value
    return result


def boot_status(model_path: Path) -> dict[str, str]:
    try:
        with model_path.open("rb") as model:
            value = model.read(96).rstrip(b"\x00\r\n").decode("ascii", errors="replace")
    except OSError:
        value = ""
    supported_model = next((model for model in SUPPORTED if value == model or value.startswith(model + " Rev ")), None)
    architecture = platform.machine()
    if not value and architecture == "x86_64":
        supported_model = "x64 PC/VM"
    return {
        "state": "unpaired",
        "hardware": supported_model or "unverified",
        "arch": architecture,
        "network_join": "not_requested",
        "local_store": "not_initialized",
    }


def _usable_address(entry) -> bool:
    if not isinstance(entry, dict) or entry.get("family") not in {"inet", "inet6"}:
        return False
    flags = entry.get("flags", ())
    if entry.get("tentative") or entry.get("dadfailed") or (
        isinstance(flags, (list, tuple)) and any(flag in flags for flag in ("tentative", "dadfailed"))
    ):
        return False
    raw = entry.get("local")
    if not isinstance(raw, str):
        return False
    try:
        addr = ip_address(raw)
    except ValueError:
        return False
    return (addr.version == (4 if entry["family"] == "inet" else 6)
            and entry.get("scope") in {"global", "site"} and not addr.is_loopback and not addr.is_link_local
            and not addr.is_unspecified and not addr.is_multicast)


def classify_network(rows, sys_net: Path) -> dict:
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("Invalid network report")
    paths = {"wifi": [], "ethernet": []}
    for row in rows:
        name = row.get("ifname")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,14}", name):
            continue
        if name == "lo" or row.get("link_type") != "ether":
            continue
        interface = sys_net / name
        transport = ("wifi" if (interface / "wireless").is_dir() or (interface / "phy80211").exists()
                     else "ethernet" if (interface / "device").exists() else None)
        if transport is not None:
            paths[transport].append(row)

    status = {transport: _transport_status(interfaces) for transport, interfaces in paths.items()}
    return {"network_probe": "observed", "pairing": "not_implemented", **status}


def _transport_status(interfaces: list[dict]) -> dict[str, str]:
    states = {str(row.get("operstate", "")) for row in interfaces}
    if not interfaces:
        link = "not_detected"
    elif "UP" in states:
        link = "up"
    elif "DORMANT" in states:
        link = "waiting"
    elif states <= {"DOWN", "LOWERLAYERDOWN", "NOTPRESENT"}:
        link = "down"
    else:
        link = "unknown"
    entries = (row["addr_info"] for row in interfaces if isinstance(row.get("addr_info"), list))
    families = {entry["family"] for addresses in entries for entry in addresses if _usable_address(entry)}
    return {"link": link, "ip": "present" if families else "none_observed",
            "ipv4": "present" if "inet" in families else "none_observed",
            "ipv6": "present" if "inet6" in families else "none_observed"}


_NM = "org.freedesktop.NetworkManager"
_NM_PATH = "/org/freedesktop/NetworkManager"
_NM_DEVICE = re.compile(r"/org/freedesktop/NetworkManager/Devices/[0-9]+")
_LOCAL_PATH = "/usr/sbin:/usr/bin:/sbin:/bin"
_MAX_RADIOS = 8


def _radio_bus(interface: Path) -> str:
    try:
        bus = (interface / "device/subsystem").resolve(strict=True).name
    except (OSError, RuntimeError):
        return "unknown"
    return "usb" if bus == "usb" else "internal" if bus in {"sdio", "platform", "pci"} else "unknown"


def _dbus_call(gdbus: str, destination: str, obj: str, method: str, arguments: list[str], deadline: float) -> str:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("local network probe deadline")
    command = [gdbus, "call", "--system", "--dest", destination, "--object-path", obj,
               "--method", method, "--timeout", "1", *arguments]
    work = subprocess.run(command, check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, timeout=min(remaining, 1))
    if len(work.stdout) > 1024:
        raise ValueError("unexpected local network reply")
    return work.stdout.decode("ascii").strip()


def _nm_owner(gdbus: str | None, deadline: float) -> str | None:
    if not gdbus:
        return None
    try:
        # Address only the already running daemon's unique bus name. Calling a
        # well-known service directly may activate it when it is not running.
        reply = _dbus_call(gdbus, "org.freedesktop.DBus", "/org/freedesktop/DBus",
                           "org.freedesktop.DBus.GetNameOwner", [_NM], deadline)
        match = re.fullmatch(r"\('(:[0-9]+\.[0-9]+)',\)", reply)
        return match[1] if match else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _nm_radio(gdbus: str | None, owner: str | None, name: str, deadline: float) -> tuple[str, str]:
    if not gdbus or not owner:
        return "unknown", "unknown"
    try:
        device = _dbus_call(gdbus, owner, _NM_PATH, _NM + ".GetDeviceByIpIface", [name], deadline)
        match = re.fullmatch(r"\(objectpath '([^']+)',\)", device)
        if not match or not _NM_DEVICE.fullmatch(match[1]):
            raise ValueError("unexpected NetworkManager device")
        path = match[1]
        state_reply = _dbus_call(gdbus, owner, path, "org.freedesktop.DBus.Properties.Get",
                                 [_NM + ".Device", "StateReason"], deadline)
        state_reason = re.fullmatch(r"\(<\(uint32 ([0-9]{1,10}), uint32 ([0-9]{1,10})\)>,\)", state_reply)
        if not state_reason:
            raise ValueError("unexpected NetworkManager device state")
    except (OSError, ValueError, subprocess.SubprocessError):
        return "unknown", "unknown"
    state, reason = map(int, state_reason.groups())
    if state in {30, 120} and reason in {7, 8, 9, 10, 11}:
        stage = "authentication_failed"
    elif state in {30, 120} and reason in {5, 6, 15, 16, 17}:
        stage = "ip_failed"
    else:
        stage = {10: "unmanaged", 20: "unavailable", 30: "disconnected", 40: "connecting",
                 50: "connecting", 60: "authentication", 70: "ip_config", 80: "ip_config",
                 90: "ip_config", 100: "connected", 110: "disconnected", 120: "failed"}.get(state, "unknown")
    dhcp = "unknown"
    if state in {80, 90, 100}:
        try:
            config = _dbus_call(gdbus, owner, path, "org.freedesktop.DBus.Properties.Get",
                                [_NM + ".Device", "Dhcp4Config"], deadline)
            if re.fullmatch(r"\(<objectpath '/org/freedesktop/NetworkManager/DHCP4Config/[0-9]+'>,\)", config):
                dhcp = "observed"
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return stage, dhcp


def _wifi_observations(rows: list, sys_net: Path) -> list[dict]:
    selected = {}
    for row in rows:
        name = row.get("ifname")
        if (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,14}", name)
                or row.get("link_type") != "ether"):
            continue
        interface = sys_net / name
        if (interface / "wireless").is_dir() or (interface / "phy80211").exists():
            selected[name] = row
    if not selected:
        return []
    gdbus = shutil.which("gdbus", path=_LOCAL_PATH)
    deadline = time.monotonic() + 2.5
    owner = _nm_owner(gdbus, deadline)
    output = []
    for name in sorted(selected)[:_MAX_RADIOS]:
        stage, dhcp = _nm_radio(gdbus, owner, name, deadline)
        status = _transport_status([selected[name]])
        del status["ip"]
        output.append({"bus": _radio_bus(sys_net / name), "stage": stage, "dhcp4": dhcp, **status})
    return output


def local_network_status(sys_net: Path = Path("/sys/class/net"), *, details: bool = False) -> dict:
    """Read kernel state without joining, testing a remote endpoint or returning addresses."""
    ip = shutil.which("ip", path=_LOCAL_PATH)
    if ip is not None:
        try:
            result = subprocess.run([ip, "-json", "address", "show"],
                                    check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3)
            rows = json.loads(result.stdout)
            status = classify_network(rows, sys_net)
            if details:
                status.update(observed_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                              wifi_interfaces=_wifi_observations(rows, sys_net))
            return status
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return {"network_probe": "unavailable", "pairing": "not_implemented",
            **{transport: dict.fromkeys(("link", "ip", "ipv4", "ipv6"), "unknown")
               for transport in ("wifi", "ethernet")}}


def write_status(path: Path, status: dict) -> None:
    staging = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as out:
            staging = Path(out.name)
            json.dump(status, out, ensure_ascii=True, sort_keys=True)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        staging.replace(path)
    finally:
        if staging is not None:
            staging.unlink(missing_ok=True)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-path", default="/proc/device-tree/model", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--status", type=Path)
    mode.add_argument("--network-status", action="store_true", help="Read host network state without connecting")
    mode.add_argument("--network-report", type=Path, help="Write redacted network state without connecting")
    parser.add_argument("--plan", default="/etc/simpleoffice-scanstation/plan.json", type=Path)
    parser.add_argument("--image-profile-path", default=IMAGE_PROFILE_PATH, type=Path)
    parser.add_argument("--network-details", action="store_true", help="Include redacted local interface observations")
    args = parser.parse_args(argv)
    if args.network_status:
        print(json.dumps(local_network_status(details=True) if args.network_details else local_network_status(), ensure_ascii=True, sort_keys=True))
        return 0
    if args.network_report:
        write_status(args.network_report, local_network_status(details=True) if args.network_details else local_network_status())
        return 0
    status = boot_status(args.model_path)
    status.update(image_model_status(args.image_profile_path, status["hardware"]))
    status.update(first_boot_plan(args.plan))
    write_status(args.status, status)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
