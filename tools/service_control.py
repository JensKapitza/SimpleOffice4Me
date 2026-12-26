#!/usr/bin/env python3
"""Small dependency-free lifecycle manager for local SimpleOffice processes."""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import stat
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from simpleoffice_mini_core import default_config_path
RUN_DIR = default_config_path().parent / "run"
ROLES = ("index", "web", "sftp", "mini")
LOGGER = logging.getLogger(__name__)
WINDOWS_QUERY_TIMEOUT = 15
MAX_RECORD_BYTES = 64 * 1024


@contextmanager
def exclusive_lease(path: Path):
    """OS-owned lease: crash releases it; never unlink a locked inode."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    if path.is_symlink():
        raise RuntimeError("Dienst-Lock darf kein symbolischer Link sein")
    descriptor = os.open(path, flags, 0o600)
    acquired = False
    try:
        if os.name == "nt":
            import msvcrt
            if os.fstat(descriptor).st_size == 0:
                os.write(descriptor, b"0")
            os.lseek(descriptor, 0, os.SEEK_SET)
            try:
                msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
                acquired = True
            except OSError as exc:
                if exc.errno not in {13, 11, 36}:
                    raise
        else:
            import fcntl
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
            except BlockingIOError:
                pass
        yield acquired
    finally:
        if acquired and os.name == "nt":
            os.lseek(descriptor, 0, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
        os.close(descriptor)


def _role(role: str) -> str:
    value = str(role or "").strip()
    if value not in ROLES:
        raise ValueError("unknown SimpleOffice service role")
    return value


def _linux_start_time(pid: int) -> str:
    if pid <= 0:
        return ""
    try:
        # The comm field may contain spaces and parentheses; split after its
        # final ')' before selecting proc(5) field 22.
        tail = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()
        return tail[19]
    except (OSError, IndexError):
        return ""


def _command_line(pid: int) -> str:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return ""
    if pid <= 0:
        return ""
    try:
        if sys.platform.startswith("linux"):
            return Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")[:16_384]
        if os.name == "nt":
            result = subprocess.run(
                [
                    "powershell", "-NoProfile", "-Command",
                    "$p=[int]$args[0]; (Get-CimInstance Win32_Process -Filter ('ProcessId=' + $p)).CommandLine",
                    str(pid),
                ],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=5, check=False,
            )
        else:
            result = subprocess.run(
                ["ps", "-p", str(pid), "-o", "command="], stdin=subprocess.DEVNULL,
                capture_output=True, text=True, errors="replace", timeout=5, check=False,
            )
        return result.stdout.strip()[:16_384] if result.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _path(role: str) -> Path:
    return RUN_DIR / f"{_role(role)}.json"


def register(role: str, pid: int, marker: str) -> None:
    role = _role(role)
    try:
        pid = int(pid)
    except (TypeError, ValueError) as exc:
        raise ValueError("service pid must be a positive integer") from exc
    marker = str(marker or "").strip()
    if pid <= 0 or not marker or len(marker) > 512 or "\x00" in marker:
        raise ValueError("invalid service pid or marker")
    RUN_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = _path(role)
    if path.is_symlink():
        raise RuntimeError("service state file must not be a symbolic link")
    payload = {
        "version": 1,
        "role": role,
        "pid": pid,
        "marker": marker,
        "linux_start_time": _linux_start_time(pid),
    }
    temporary = path.with_name(path.name + f".{uuid.uuid4().hex}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    descriptor = os.open(temporary, flags, 0o600)
    raw_descriptor_owned = True
    try:
        handle = os.fdopen(descriptor, "w", encoding="utf-8")
        raw_descriptor_owned = False
        with handle:
            handle.write(json.dumps(payload, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        if os.name == "posix":
            os.chmod(path, 0o600)
    except Exception:
        if raw_descriptor_owned:
            try:
                os.close(descriptor)
            except OSError:
                pass
        temporary.unlink(missing_ok=True)
        raise


def unregister(role: str, pid: int | None = None) -> None:
    path = _path(role)
    if path.is_symlink():
        path.unlink(missing_ok=True)
        return
    if pid is not None:
        record = read(role)
        if record and record.get("pid") != pid:
            return
    path.unlink(missing_ok=True)


def _valid_pid(pid):
    return type(pid) is int and 0 < pid <= 2_147_483_647


def _record_identity(info):
    return info.st_dev, info.st_ino


def _invalid_constant(_value):
    raise ValueError("Invalid JSON number")


def read(role: str) -> dict[str, object] | None:
    path = _path(role)
    descriptor = None
    try:
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_RECORD_BYTES:
            return None
        flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
        descriptor = os.open(path, flags)
        opened = os.fstat(descriptor)
        if (not stat.S_ISREG(opened.st_mode) or opened.st_size > MAX_RECORD_BYTES
                or _record_identity(opened) != _record_identity(before)):
            return None
        with os.fdopen(descriptor, "rb", closefd=False) as handle:
            raw = handle.read(MAX_RECORD_BYTES + 1)
        after = os.fstat(descriptor)
        current = path.lstat()
        if (len(raw) > MAX_RECORD_BYTES or len(raw) != opened.st_size
                or after.st_size > MAX_RECORD_BYTES
                or not stat.S_ISREG(after.st_mode) or not stat.S_ISREG(current.st_mode)
                or _record_identity(after) != _record_identity(opened)
                or _record_identity(current) != _record_identity(opened)
                or after.st_size != opened.st_size or after.st_mtime_ns != opened.st_mtime_ns
                or current.st_size != after.st_size or current.st_mtime_ns != after.st_mtime_ns):
            return None
        value = json.loads(raw.decode("utf-8"), parse_constant=_invalid_constant)
        if (not isinstance(value, dict) or type(value.get("version")) is not int
                or value["version"] != 1 or value.get("role") != _role(role)):
            return None
        pid, marker = value.get("pid"), value.get("marker")
        if (not _valid_pid(pid) or not isinstance(marker, str)
                or not marker or len(marker) > 512 or "\x00" in marker):
            return None
        return value
    except (OSError, ValueError, TypeError, OverflowError, RecursionError):
        return None
    finally:
        if descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                LOGGER.warning("Service record descriptor close failed")


def _windows_process_command(pid: int) -> tuple[str, str]:
    """Read-only process identity; Windows signal zero is not a liveness probe."""
    if not _valid_pid(pid):
        return "unknown", ""
    # Windows PowerShell -Command treats following tokens as command text.
    # Pass the checked integer in the child environment, not as script text.
    env = os.environ | {"SIMPLEOFFICE_STATUS_PID": str(pid)}
    # The first WMI query may require a cold PowerShell/CIM startup. Bound the
    # complete child process separately from the local CIM operation and deny
    # uncertain results. Never report raw stdout/stderr or process arguments.
    start = time.monotonic()
    try:
        result = subprocess.run(
            ["powershell", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command",
             "$p=[int]$env:SIMPLEOFFICE_STATUS_PID; $r=Get-CimInstance -ClassName Win32_Process "
             "-Filter ('ProcessId=' + $p) -Property CommandLine -OperationTimeoutSec 10 -ErrorAction Stop; "
             "if ($null -eq $r) {'absent'} elseif ([string]::IsNullOrWhiteSpace($r.CommandLine)) {'unknown'} "
             "else {'present:' + $r.CommandLine}"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
            timeout=WINDOWS_QUERY_TIMEOUT, check=False, env=env,
        )
    except subprocess.TimeoutExpired:
        LOGGER.warning("Windows CIM service query: timeout (%.3fs)", time.monotonic() - start)
        return "unknown", ""
    except OSError:
        LOGGER.warning("Windows CIM service query: unavailable (%.3fs)", time.monotonic() - start)
        return "unknown", ""
    if result.returncode:
        LOGGER.warning("Windows CIM service query: exit-error code=%d (%.3fs)", result.returncode, time.monotonic() - start)
        return "unknown", ""
    value = result.stdout.strip()
    if value == "absent":
        LOGGER.debug("Windows CIM service query: absent (%.3fs)", time.monotonic() - start)
        return "absent", ""
    if value.startswith("present:") and value[len("present:"):].strip():
        LOGGER.debug("Windows CIM service query: present (%.3fs)", time.monotonic() - start)
        return "present", value[len("present:"):][:16_384]
    LOGGER.warning("Windows CIM service query: unknown-output (%.3fs)", time.monotonic() - start)
    return "unknown", ""


def _process_state(record: dict[str, object]) -> str:
    pid = record.get("pid")
    if not _valid_pid(pid):
        return "unknown"
    if os.name == "nt":
        state, command = _windows_process_command(pid)
        if state != "present":
            return state
    else:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return "absent"
        except (PermissionError, OSError):
            return "unknown"
        recorded_start = str(record.get("linux_start_time", ""))
        if recorded_start:
            current_start = _linux_start_time(pid)
            if not current_start:
                return "unknown"
            if current_start != recorded_start:
                return "absent"
        command = _command_line(pid)
    marker = record.get("marker")
    return "running" if isinstance(marker, str) and marker and command and marker in command else "unknown"


def _strict_records(roles=None):
    records = []
    for role in (ROLES if roles is None else tuple(_role(role) for role in roles)):
        path = _path(role)
        try:
            path.lstat()
        except FileNotFoundError:
            continue
        except OSError as error:
            raise RuntimeError(f"Dienststatus nicht prüfbar: {role}") from error
        record = read(role)
        if record is None:
            raise RuntimeError(f"Dienststatus nicht prüfbar: {role}")
        state = _process_state(record)
        if state == "unknown":
            raise RuntimeError(f"Dienststatus nicht prüfbar: {role}")
        if state == "running":
            records.append((role, record))
    return records


def strict_running_roles(roles=None) -> list[str]:
    return [role for role, _ in _strict_records(roles)]


def strict_stop(timeout: float = 20.0, roles=None) -> bool:
    active = _strict_records(roles)
    for role, record in active:
        state = _process_state(record)
        if state == "unknown":
            return False
        if state == "running":
            try:
                os.kill(int(record["pid"]), signal.SIGTERM)
            except ProcessLookupError:
                continue
            except (PermissionError, OSError):
                return False
    deadline = time.monotonic() + timeout
    while active:
        states = [(role, record, _process_state(record)) for role, record in active]
        if any(state == "unknown" for _, _, state in states):
            return False
        active = [(role, record) for role, record, state in states if state == "running"]
        if active and time.monotonic() >= deadline:
            return False
        if active:
            time.sleep(0.1)
    return True


def process_matches(record: dict[str, object]) -> bool:
    if os.name == "nt":
        return _process_state(record) == "running"
    try:
        pid = int(record["pid"])
        if pid <= 0:
            return False
        os.kill(pid, 0)
    except (KeyError, TypeError, ValueError, ProcessLookupError, PermissionError, OSError):
        return False
    recorded_start = str(record.get("linux_start_time", ""))
    if recorded_start and _linux_start_time(pid) != recorded_start:
        return False
    marker = str(record.get("marker", ""))
    command = _command_line(pid)
    return bool(marker and command and marker in command)


def running_roles() -> list[str]:
    result: list[str] = []
    for role in ROLES:
        record = read(role)
        if record and process_matches(record):
            result.append(role)
        elif record:
            unregister(role)
    return result


def stop(timeout: float = 20.0, roles=None) -> bool:
    records = [(role, read(role)) for role in (ROLES if roles is None else tuple(_role(role) for role in roles))]
    active = [(role, record) for role, record in records if record and process_matches(record)]
    for role, record in active:
        try:
            os.kill(int(record["pid"]), signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            continue
        print(f"{role} wird kontrolliert beendet (PID {record['pid']}).")
    deadline = time.monotonic() + timeout
    while active and time.monotonic() < deadline:
        active = [(role, record) for role, record in active if process_matches(record)]
        if active:
            time.sleep(0.1)
    for role, record in records:
        if record and not process_matches(record):
            unregister(role, int(record["pid"]))
    if active:
        print("Nicht rechtzeitig beendet: " + ", ".join(role for role, _ in active), file=sys.stderr)
        return False
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="SimpleOffice4Me Dienste sicher verwalten")
    parser.add_argument("command", choices=("status", "stop"))
    parser.add_argument("--timeout", type=float, default=20.0)
    parser.add_argument("--role", choices=ROLES)
    parser.add_argument("--strict", action="store_true", help="Unklaren Dienststatus nicht als gestoppt werten")
    args = parser.parse_args()
    if args.strict:
        roles = [args.role] if args.role else None
        try:
            if args.command == "status":
                active = strict_running_roles(roles)
                print("Laufende Dienste: " + ", ".join(active) if active else "Registrierte Dienste sind gestoppt.")
                return 0 if active else 3
            if strict_stop(max(1.0, min(args.timeout, 120.0)), roles=roles):
                return 0
            print("Dienststopp nicht sicher bestätigt.", file=sys.stderr)
            return 1
        except RuntimeError as error:
            print(f"Status unbekannt: {error}", file=sys.stderr)
            return 1
    if args.command == "status":
        roles = [role for role in running_roles() if args.role is None or args.role == role]
        print("Laufende Dienste: " + ", ".join(roles) if roles else "SimpleOffice4Me ist gestoppt.")
        return 0 if roles else 3
    return 0 if stop(max(1.0, min(args.timeout, 120.0)), roles=[args.role] if args.role else None) else 1


if __name__ == "__main__":
    raise SystemExit(main())
