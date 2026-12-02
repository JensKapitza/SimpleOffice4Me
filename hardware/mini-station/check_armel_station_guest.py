"""Run the real station readiness program inside the offline QEMU kernel guest."""
import json
import os
from pathlib import Path
import stat

import station_health


def check_state(path, user_plan):
    expected = {
        "arch": "armv6l", "hardware": "Raspberry Pi Zero",
        "image_model_match": "unknown", "image_profile": "unknown",
        "local_store": "not_initialized", "network_join": "not_requested",
        "state": "unpaired", **user_plan,
    }
    if json.loads(path.read_text(encoding="utf-8")) != expected:
        raise RuntimeError("unexpected Mini-Station guest status")
    details = path.stat()
    if stat.S_IMODE(details.st_mode) != 0o600 or details.st_uid != 65534:
        raise RuntimeError("guest status is not private or not owned by the service user")


def main():
    os.setgroups([])
    os.setgid(65534)
    os.setuid(65534)
    status = Path("/run/station-test/state.json")
    model = "/sys/firmware/devicetree/base/model"
    arguments = ["--model-path", model, "--status", str(status)]
    station_health.main([*arguments, "--plan", "/run/station-test/no-plan.json"])
    check_state(status, {"setup_plan": "not_provided"})
    station_health.main([*arguments, "--plan", "/opt/simpleoffice/station-test.json"])
    check_state(status, {"setup_plan": "valid", "station_id": "ci-zero", "scanner_requested": "usb-hid"})
    print("simpleoffice_raspi0_station_health=pass; uid=65534; network_join=not_requested", flush=True)


if __name__ == "__main__":
    main()
