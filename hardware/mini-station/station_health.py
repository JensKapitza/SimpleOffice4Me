"""A local boot readiness check for the scan station. It does not join a network."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import tempfile

SUPPORTED = ("Raspberry Pi Zero 2 W", "Raspberry Pi Zero W", "Raspberry Pi Zero",
             "Raspberry Pi 3 Model B Plus", "Raspberry Pi 3 Model B", "Raspberry Pi 5 Model B",
             "Raspberry Pi Model B Plus", "Raspberry Pi Model B")


def boot_status(model_path: Path) -> dict[str, str]:
    try:
        with model_path.open("rb") as model:
            value = model.read(96).rstrip(b"\x00\r\n").decode("ascii", errors="replace")
    except OSError:
        value = ""
    supported_model = next((model for model in SUPPORTED if value == model or value.startswith(model + " Rev ")), None)
    return {
        "state": "unpaired",
        "hardware": supported_model or "unverified",
        "arch": platform.machine(),
        "network_join": "not_requested",
        "local_store": "not_initialized",
    }


def write_status(path: Path, status: dict[str, str]) -> None:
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
    parser.add_argument("--status", required=True, type=Path)
    args = parser.parse_args(argv)
    write_status(args.status, boot_status(args.model_path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
