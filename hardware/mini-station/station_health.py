"""A local boot readiness check for the scan station. It does not join a network."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import re
import stat
import tempfile

SUPPORTED = ("Raspberry Pi Zero 2 W", "Raspberry Pi Zero W", "Raspberry Pi Zero",
             "Raspberry Pi 3 Model B Plus", "Raspberry Pi 3 Model B", "Raspberry Pi 5 Model B",
             "Raspberry Pi Model B Plus", "Raspberry Pi Model B")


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
    parser.add_argument("--plan", default="/etc/simpleoffice-scanstation/plan.json", type=Path)
    args = parser.parse_args(argv)
    status = boot_status(args.model_path)
    status.update(first_boot_plan(args.plan))
    write_status(args.status, status)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
