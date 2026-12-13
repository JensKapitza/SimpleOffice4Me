"""Lifecycle helpers for the optional SimpleOffice companion agent."""
from __future__ import annotations

import csv
import json
import os
import secrets
import subprocess
import sys
import time
from functools import wraps
from pathlib import Path
from typing import Any

from .file_lock import exclusive_file_lock

STATE_VERSION = 3
HEARTBEAT_MAX_AGE_SECONDS = 15


def _meta_dir(root: str | Path) -> Path:
    return Path(root).expanduser().resolve() / ".simpleoffice-meta"


class CompanionLifecycleBusy(RuntimeError):
    """Another lifecycle operation already owns this document root."""


class CompanionProcessProbeError(RuntimeError):
    """The process probe failed; absence has not been established."""


def _serialize_lifecycle(operation):
    @wraps(operation)
    def guarded(root: str | Path):
        lock = _meta_dir(root) / ".companion-agent.lock"
        with exclusive_file_lock(lock, blocking=False) as acquired:
            if not acquired:
                raise CompanionLifecycleBusy("Companion-Agent: lifecycle operation already in progress")
            return operation(root)
    return guarded


def _state_path(root: str | Path) -> Path:
    return _meta_dir(root) / "companion-agent.json"


def _heartbeat_path(root: str | Path) -> Path:
    return _meta_dir(root) / "companion-agent-heartbeat.json"


def _stop_path(root: str | Path) -> Path:
    return _meta_dir(root) / "companion-agent-stop.json"


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    if os.name != "nt":
        try:
            path.chmod(0o600)
        except OSError:
            pass


def _read_state(root: str | Path) -> dict[str, Any]:
    return _read_json(_state_path(root))


def _write_state(root: str | Path, value: dict[str, Any]) -> None:
    _write_json(_state_path(root), value)


def platform_name() -> str:
    if "ANDROID_ROOT" in os.environ or "ANDROID_DATA" in os.environ:
        return "android"
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            result = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if result.returncode != 0:
                raise CompanionProcessProbeError("Companion-Agent: process status unavailable")
            # CSV isolates the PID from executable names and memory usage.
            return any(len(row) == 5 and row[1].strip() == str(pid)
                       for row in csv.reader(result.stdout.splitlines(), strict=True))
        except (OSError, subprocess.TimeoutExpired, UnicodeError, csv.Error):
            raise CompanionProcessProbeError("Companion-Agent: process status unavailable") from None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # EPERM establishes existence, not permission to signal the process.
        return True
    except OSError:
        raise CompanionProcessProbeError("Companion-Agent: process status unavailable") from None
    return True


def _valid_pid(pid: Any) -> bool:
    max_pid = (2**32 - 1) if os.name == "nt" else (2**31 - 1)
    return type(pid) is int and 0 < pid <= max_pid


def _require_absent_process(state: dict[str, Any]) -> None:
    # A missing heartbeat establishes unavailability, not process absence.
    # Never signal an unconfirmed PID or discard its lifecycle metadata.
    pid = state.get("pid")
    if _valid_pid(pid) and _pid_alive(pid):
        raise CompanionProcessProbeError("Companion-Agent: process exists without a confirmed heartbeat")


def _heartbeat_matches(
    root: str | Path, state: dict[str, Any], *, check_process: bool = True,
) -> tuple[bool, dict[str, Any]]:
    heartbeat = _read_json(_heartbeat_path(root))
    token = state.get("instance_token")
    pid = state.get("pid")
    heartbeat_pid = heartbeat.get("pid")
    heartbeat_at = heartbeat.get("heartbeat_at")
    # The worker writes integer fields and a string instance identifier. Do not
    # coerce malformed JSON values into a valid identity or process number.
    if (
        not isinstance(token, str)
        or not _valid_pid(pid)
        or type(heartbeat_pid) is not int
        or type(heartbeat_at) is not int
    ):
        return False, heartbeat
    age = int(time.time()) - heartbeat_at
    matches = bool(
        token
        and heartbeat.get("instance_token") == token
        and heartbeat_pid == pid
        and 0 <= age <= HEARTBEAT_MAX_AGE_SECONDS
        and (not check_process or _pid_alive(pid))
    )
    return matches, heartbeat


def status(root: str | Path, *, check_process: bool = True) -> dict[str, Any]:
    state = _read_state(root)
    running, heartbeat = _heartbeat_matches(root, state, check_process=check_process)
    return {
        "installed": bool(state.get("installed")),
        "running": running,
        "pid": int(state.get("pid") or 0) if running else 0,
        "platform": platform_name(),
        "started_at": heartbeat.get("started_at", "") if running else "",
        "heartbeat_at": heartbeat.get("heartbeat_at", 0) if running else 0,
        "stop_pending": bool(state.get("stop_pending")) if running else False,
    }


@_serialize_lifecycle
def install(root: str | Path) -> dict[str, Any]:
    state = _read_state(root)
    state.update({"version": STATE_VERSION, "installed": True})
    _write_state(root, state)
    return status(root)


def _terminate_failed_start(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        process.kill()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            # TimeoutExpired includes the command line (and instance token).
            raise RuntimeError("Companion-Agent konnte nicht beendet werden") from None


@_serialize_lifecycle
def start(root: str | Path) -> dict[str, Any]:
    current = status(root)
    if not current["installed"]:
        raise ValueError("Companion-Agent ist nicht installiert")
    if current["running"]:
        return current

    root_path = Path(root).expanduser().resolve()
    _require_absent_process(_read_state(root_path))
    instance_token = secrets.token_urlsafe(32)
    for stale_path in (_stop_path(root_path), _heartbeat_path(root_path)):
        try:
            stale_path.unlink()
        except FileNotFoundError:
            pass

    command = [
        sys.executable,
        "-m",
        "tools.background_worker",
        "--root",
        str(root_path),
        # Bind the value even when token_urlsafe starts it with a dash.
        f"--token={instance_token}",
    ]
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "cwd": str(Path(__file__).resolve().parents[1]),
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    else:
        kwargs["start_new_session"] = True

    process = subprocess.Popen(command, **kwargs)
    started = False
    try:
        state = _read_state(root_path)
        state.update(
            {
                "version": STATE_VERSION,
                "installed": True,
                "pid": process.pid,
                "instance_token": instance_token,
                "stop_pending": False,
            }
        )
        _write_state(root_path, state)

        deadline = time.monotonic() + 3
        while True:
            returncode = process.poll()
            if returncode is None:
                current = status(root_path)
                returncode = process.poll()
                if returncode is None and current["running"] and current["pid"] == process.pid:
                    started = True
                    return current
            if returncode is not None:
                raise RuntimeError(f"Companion-Agent konnte nicht gestartet werden: Exit-Code {returncode}")
            # Always probe once after the final sleep: a confirmed heartbeat
            # may have arrived just before the scheduler resumed this thread.
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("Companion-Agent konnte nicht gestartet werden: kein bestätigter Heartbeat")
            time.sleep(min(0.1, remaining))
    finally:
        if not started:
            # Reap only the child we launched, never a PID read from disk.
            _terminate_failed_start(process)
            state = _read_state(root_path)
            if state.get("instance_token") == instance_token and state.get("pid") == process.pid:
                state.update({"pid": 0, "instance_token": "", "stop_pending": False})
                _write_state(root_path, state)


@_serialize_lifecycle
def stop(root: str | Path) -> dict[str, Any]:
    root_path = Path(root).expanduser().resolve()
    state = _read_state(root_path)
    running, _heartbeat = _heartbeat_matches(root_path, state)
    if not running:
        _require_absent_process(state)
        state.update({"pid": 0, "instance_token": "", "stop_pending": False})
        _write_state(root_path, state)
        return status(root_path)

    token = str(state.get("instance_token") or "")
    _write_json(
        _stop_path(root_path),
        {"instance_token": token, "requested_at": int(time.time())},
    )
    state["stop_pending"] = True
    _write_state(root_path, state)

    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        current = status(root_path)
        if not current["running"]:
            state = _read_state(root_path)
            state.update({"pid": 0, "instance_token": "", "stop_pending": False})
            _write_state(root_path, state)
            return status(root_path)
        time.sleep(0.1)

    return status(root_path)
