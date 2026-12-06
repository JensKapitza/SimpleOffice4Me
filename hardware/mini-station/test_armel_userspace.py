"""CI acceptance for Debian armel on an emulated ARM1176; not a Pi boot."""
import json
from pathlib import Path
import stat
import struct
import sys
import tempfile

import station_health


def require_armel(executable, machine):
    """Distinguish soft-float ELF32 ARM from armhf, ARM64 and host Python."""
    with executable.open("rb") as binary:
        header = binary.read(52)
    if len(header) != 52 or header[:7] != b"\x7fELF\x01\x01\x01":
        raise RuntimeError("expected little-endian ELF32")
    architecture = struct.unpack_from("<H", header, 18)[0]
    flags = struct.unpack_from("<I", header, 36)[0]
    if architecture != 40 or (flags & 0xFF000600) != 0x05000200:
        raise RuntimeError("expected soft-float ARM EABI5")
    if machine != "armv6l":
        raise RuntimeError("expected ARMv6 userspace under ARM1176")


def main():
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        model = root / "model"
        plan = root / "plan.json"
        status = root / "state.json"
        for name in ("Raspberry Pi Model B", "Raspberry Pi Zero", "Raspberry Pi Zero W"):
            model.write_bytes((name + " Rev 1.1\0").encode("ascii"))
            arguments = ["--model-path", str(model), "--status", str(status), "--plan", str(plan)]
            plan.unlink(missing_ok=True)
            station_health.main(arguments)
            result = json.loads(status.read_text(encoding="utf-8"))
            require_armel(Path(sys.executable), result["arch"])
            expected = {"hardware": name, "setup_plan": "not_provided", "state": "unpaired",
                        "network_join": "not_requested", "image_profile": "unknown",
                        "image_model_match": "unknown"}
            if result != {**expected, "arch": "armv6l", "local_store": "not_initialized"}:
                raise RuntimeError("legacy station reported an unexpected state")
            plan.write_text('{"schema":1,"station_id":"ci-legacy","scanner":"usb-hid"}', encoding="utf-8")
            station_health.main(arguments)
            result = json.loads(status.read_text(encoding="utf-8"))
            expected.update(setup_plan="valid", station_id="ci-legacy", scanner_requested="usb-hid")
            if result != {**expected, "arch": "armv6l", "local_store": "not_initialized"}:
                raise RuntimeError("legacy station mishandled the synthetic setup plan")
            if stat.S_IMODE(status.stat().st_mode) != 0o600:
                raise RuntimeError("legacy station status was not private")
        print("trixie_armel_arm1176_userspace=pass; tested_board_boot=no; flashable_image=no")


if __name__ == "__main__":
    main()
