"""Verify virtual DHCP in a throwaway Debian guest, without logging addresses."""
from datetime import datetime
from ipaddress import ip_address, ip_network
import json
from pathlib import Path
import stat
import subprocess
import time

NETWORK = ip_network("10.91.18.0/24")
REPORT = Path("/run/simpleoffice-scanstation-network/network.json")
EXPECTED = {
    "network_probe": "observed",
    "pairing": "not_implemented",
    "ethernet": {"link": "up", "ip": "present", "ipv4": "present", "ipv6": "none_observed"},
    "wifi": {"link": "not_detected", "ip": "none_observed", "ipv4": "none_observed", "ipv6": "none_observed"},
}


def read_json(*command):
    return json.loads(subprocess.check_output(command, timeout=5))


def lease_present():
    for row in read_json("/usr/sbin/ip", "-json", "-4", "address", "show", "scope", "global"):
        for addr in row.get("addr_info", []):
            if (addr.get("dynamic") is True or addr.get("protocol") == "dhcp") and ip_address(addr["local"]) in NETWORK:
                return True
    return False


def wait_for(predicate, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(1)
    return False


def matches_timer_report(path):
    if stat.S_IMODE(path.stat().st_mode) != 0o600:
        return False
    report = json.loads(path.read_text())
    if not isinstance(report, dict) or set(report) != set(EXPECTED) | {"observed_at", "wifi_interfaces"}:
        return False
    if report["wifi_interfaces"] != []:
        return False
    observed_at = report["observed_at"]
    if not isinstance(observed_at, str):
        return False
    observed = datetime.strptime(observed_at, "%Y-%m-%dT%H:%M:%SZ")
    return (observed.strftime("%Y-%m-%dT%H:%M:%SZ") == observed_at
            and {key: report[key] for key in EXPECTED} == EXPECTED)


def run(console):
    stage = "lease"
    try:
        # The seed contains no network settings or static addresses.
        if not wait_for(lease_present, 65):
            raise RuntimeError
        stage = "timer_report"
        if not wait_for(REPORT.is_file, 85):
            raise RuntimeError
        if not matches_timer_report(REPORT):
            raise RuntimeError
        stage = "fresh_report"
        if read_json("/usr/bin/python3", "-I", "/usr/lib/simpleoffice-scanstation/station_health.py",
                     "--network-status") != EXPECTED:
            raise RuntimeError
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError):
        print(f"scanstation_x64_dhcp_error={stage}", file=console, flush=True)
        return 1
    print("scanstation_x64_dhcp=pass", file=console, flush=True)
    return 0


if __name__ == "__main__":
    with Path("/dev/ttyS1").open("w", encoding="ascii") as output:
        raise SystemExit(run(output))
