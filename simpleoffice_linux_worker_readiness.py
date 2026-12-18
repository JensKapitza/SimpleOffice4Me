"""Read-only preflight for fixed app profiles, run only inside the Linux worker."""

from __future__ import annotations

import argparse
import json
import os
import stat
import tempfile
import time
from pathlib import Path
from typing import Callable

from simpleoffice_linux_worker_profiles import LINUX_REMOTE_PRESETS, linux_preset_host


_EXECUTABLE_ROOTS = (Path("/usr/bin"), Path("/bin"))
_CAPTURE_PROGRAMS = ("Xvfb", "ffmpeg")


def _program_is_executable(name: str) -> bool:
    # Names are constants or selected from the built-in profile table.
    # Do not use the web container PATH or inspect user-provided files.
    return any(path.is_file() and os.access(path, os.X_OK)
               for path in (directory / name for directory in _EXECUTABLE_ROOTS))


def fixed_profile_readiness(
    enabled: set[str], *, is_executable: Callable[[str], bool] = _program_is_executable,
    supported: bool | None = None,
) -> dict[str, str]:
    """Report worker-side preconditions, not display, session or launch success."""
    # The administrator’s desired state is read independently; unknown IDs
    # never reach probing and are never echoed to callers.
    selected = [profile for name, profile in LINUX_REMOTE_PRESETS.items() if name in enabled]
    if supported is None:
        supported = linux_preset_host() and os.geteuid() != 0
    if not supported:
        return {profile.profile_id: "unavailable" for profile in selected}
    cache: dict[str, bool] = {}

    def executable(name: str) -> bool:
        if name not in cache:
            cache[name] = is_executable(name)
        return cache[name]

    results = {}
    for profile in selected:
        try:
            if not all(executable(name) for name in _CAPTURE_PROGRAMS):
                state = "missing_capture_support"
            elif profile.private_session_bus and not executable("dbus-run-session"):
                state = "missing_private_session_bus"
            elif not any(executable(name) for name in profile.binaries):
                state = "missing_program"
            else:
                state = "prerequisites_present"
        except OSError:
            state = "unavailable"
        results[profile.profile_id] = state
    return results

# A readiness report is diagnostic only and never authorizes or launches an app.
_REPORT_TTL = 20
_STATES = frozenset({
    "prerequisites_present", "missing_program", "missing_capture_support",
    "missing_private_session_bus", "unavailable",
})


def worker_readiness_report(enabled: set[str], *, now: int, is_executable=_program_is_executable,
                            supported: bool | None = None) -> dict:
    if type(now) is not int or now < 1:
        raise ValueError("Invalid worker report time")
    return {"schema": 1, "checked_at": now,
            "profiles": fixed_profile_readiness(enabled, is_executable=is_executable, supported=supported)}


def read_worker_readiness(report: object, enabled: set[str], *, now: int) -> dict[str, str]:
    """Accept only a fresh report matching the currently enabled profile IDs."""
    return _diagnose_report(report, enabled, now=now)[1]


def _unavailable_readiness(enabled: set[str]) -> dict[str, str]:
    return {profile: "unavailable" for profile in sorted(set(LINUX_REMOTE_PRESETS).intersection(enabled))}


def _diagnose_report(report: object, enabled: set[str], *, now: int) -> tuple[str, dict[str, str]]:
    unknown = _unavailable_readiness(enabled)
    profiles = set(unknown)
    if (type(report) is not dict or set(report) != {"schema", "checked_at", "profiles"}
            or type(report["schema"]) is not int or report["schema"] != 1
            or type(now) is not int or now < 1
            or type(report["checked_at"]) is not int
            or not 1 <= report["checked_at"] <= now):
        return "invalid", unknown
    states = report["profiles"]
    if (type(states) is not dict or set(states) not in (profiles, set(LINUX_REMOTE_PRESETS))
            or any(type(value) is not str or value not in _STATES for value in states.values())):
        return "invalid", unknown
    if now >= report["checked_at"] + _REPORT_TTL:
        return "expired", unknown
    return "current", {profile: states[profile] for profile in sorted(profiles)}


def configured_worker_readiness(enabled: set[str], *, now: int) -> dict[str, str]:
    return configured_worker_diagnosis(enabled, now=now)[1]


def configured_worker_diagnosis(enabled: set[str], *, now: int | None = None) -> tuple[str, dict[str, str]]:
    """Read only the deployment-owned report; return neutral diagnostics without paths."""
    path = os.environ.get("SIMPLEOFFICE_LINUX_WORKER_STATUS_FILE", "")
    unavailable = _unavailable_readiness(enabled)
    if not path:
        return "unconfigured", unavailable
    if not Path(path).is_absolute() or "\x00" in path:
        return "invalid", unavailable
    try:
        # Fixed deployment mount; no network I/O, no FIFO blocking or symlink target.
        flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
        descriptor = os.open(path, flags)
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise ValueError("Worker report is not a regular file")
            # Keep ownership even when constructing the stream fails.
            with os.fdopen(descriptor, "rb", closefd=False) as stream:
                raw = stream.read(4097)
        finally:
            os.close(descriptor)
        if len(raw) > 4096:
            raise ValueError("Worker report exceeds its size limit")
        report = json.loads(raw, object_pairs_hook=_unique_keys)
    except FileNotFoundError:
        return "missing", unavailable
    except (OSError, ValueError, RecursionError, AttributeError):
        return "invalid", unavailable
    # A worker may replace its report while this request is reading it.
    # Sample the clock after the read, without relaxing the expiry or future check.
    return _diagnose_report(report, enabled, now=int(time.time()) if now is None else now)


def _unique_keys(items: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in items:
        if key in result:
            raise ValueError("Duplicate worker report field")
        result[key] = value
    return result


def publish_worker_readiness(target: Path, *, now: int | None = None) -> None:
    """Trusted worker CLI: replace a fixed operator-selected diagnostic file atomically."""
    if not target.is_absolute() or not target.parent.is_dir():
        raise ValueError("Choose an existing deployment directory and absolute report path")
    profiles = set(LINUX_REMOTE_PRESETS)
    checked_at = int(time.time()) if now is None else now
    report = worker_readiness_report(profiles, now=checked_at)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", prefix=".remote-worker-",
                                         dir=target.parent, delete=False) as stream:
            temporary = Path(stream.name)
            os.fchmod(stream.fileno(), 0o640)
            json.dump(report, stream, ensure_ascii=True, separators=(",", ":"))
            stream.write("\n")
        # A delayed probe or write must not replace the previous report with
        # an already expired or future sample. Explicit now is a fixed test clock.
        state, _ = _diagnose_report(report, profiles, now=int(time.time()) if now is None else now)
        if state != "current":
            raise ValueError("Worker report is no longer current")
        temporary.replace(target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Publish fixed Linux RemoteApps worker diagnostics; never starts apps")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        publish_worker_readiness(args.output)
    except (OSError, ValueError):
        parser.exit(1, "The worker status could not be published. Check the report directory and clock.\n")


if __name__ == "__main__":
    main()
