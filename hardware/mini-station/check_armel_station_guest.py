"""Run the real station readiness program inside the offline QEMU kernel guest."""
import json
import os
from pathlib import Path
import stat
import subprocess
from tempfile import TemporaryDirectory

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


def check_micropython():
    """Check the packaged Linux MicroPython, not a CPython fallback."""
    probe = (
        "import json, sys\n"
        "event = {'schema': 1, 'event': 'ci-ready'}\n"
        "assert json.loads(json.dumps(event)) == event\n"
        "print(sys.implementation.name + ':' + sys.platform)\n"
    )
    result = subprocess.run(
        ["/usr/bin/micropython", "-c", probe],
        check=True, stdout=subprocess.PIPE, timeout=10,
        env={"PATH": "/usr/bin", "HOME": "/run/station-test", "LANG": "C"},
    )
    if result.stdout != b"micropython:linux\n":
        raise RuntimeError("expected Debian Linux MicroPython, not an alternate interpreter")
    print("simpleoffice_raspi0_micropython=pass; runtime=unix; uid=65534", flush=True)
    fixture = subprocess.run(
        ["/usr/bin/micropython", "/opt/simpleoffice/portable_codec_fixture.py"],
        check=True, stdout=subprocess.PIPE, timeout=10,
        cwd="/opt/simpleoffice", env={"PATH": "/usr/bin", "HOME": "/run/station-test", "LANG": "C"},
    )
    if fixture.stdout != b"simpleoffice_portable_device_codec=pass\n":
        raise RuntimeError("portable event fixture did not pass under MicroPython")
    print("simpleoffice_raspi0_device_codec=pass; runtime=micropython", flush=True)


def check_guest_file_reopen():
    """Exercise real guest file I/O across separate processes, not a power cut."""
    with TemporaryDirectory(dir="/run/station-test") as directory:
        for phase in ("write", "resume", "next"):
            result = subprocess.run(
                ["/usr/bin/micropython", "/opt/simpleoffice/portable_codec_fixture.py",
                 "--guest-file-fixture", directory + "/pending", phase],
                check=True, stdout=subprocess.PIPE, timeout=10,
                cwd="/opt/simpleoffice", env={"PATH": "/usr/bin", "HOME": "/run/station-test", "LANG": "C"},
            )
            if result.stdout != ("simpleoffice_guest_file_phase=" + phase + "\n").encode("ascii"):
                raise RuntimeError("guest process did not complete its file check")
    print("simpleoffice_raspi0_guest_file_reopen=pass; medium=ram", flush=True)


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
    check_micropython()
    check_guest_file_reopen()
    print("simpleoffice_raspi0_station_health=pass; uid=65534; network_join=not_requested", flush=True)


if __name__ == "__main__":
    main()
