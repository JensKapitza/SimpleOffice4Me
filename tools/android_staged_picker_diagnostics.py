"""Bounded category-only diagnostics for a failed disposable staged-file picker."""
from __future__ import annotations

import os
from pathlib import Path
import re
import stat
import subprocess


_CATEGORIES = {
    "fatal_exception": re.compile(r"fatal exception|fatal signal|segmentation fault|\bSIGSEGV\b", re.I),
    "process_death": re.compile(r"has died|process.*(killed|exited|terminated)|killing.*process", re.I),
    "renderer_exit": re.compile(r"render(?:er| process).*(crash|killed|died|gone|exit)|childprocess.*(crash|died|kill)", re.I),
    "memory_pressure": re.compile(r"lowmemorykiller|\blmkd\b|low.memory|out of memory|\boom[-_ ]?kill|bad_alloc|memory pressure", re.I),
    "storage_pressure": re.compile(r"no space left|\bENOSPC\b|disk full", re.I),
    "adb_disconnect": re.compile(r"adb.*(offline|disconnect|closed|failed)|device offline", re.I),
}


def category_counts(lines):
    """Fixed labels and counts only; never return a raw log line."""
    selected = lines.splitlines()[-300:]
    return {name: sum(bool(pattern.search(line)) for line in selected)
            for name, pattern in _CATEGORIES.items()}


def _capture(args, run):
    try:
        result = run(args, timeout=6, capture_output=True, text=True, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None


def _process_state(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return "missing"
    except OSError:
        return "unknown"
    return "present"


def _emulator_log_tail(home):
    path = home / "device.log"
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise OSError("not regular")
        stream.seek(max(0, info.st_size - 65536))
        return stream.read(65536).decode("utf-8", errors="replace")


def emit(serial, *, page=None, environ=None, run=subprocess.run, process_state=_process_state,
         read_tail=_emulator_log_tail, output=print):
    """Called only after the actual staged step failed; no diagnostic can pass it."""
    env = os.environ if environ is None else environ
    pid = env.get("SIMPLEOFFICE_ANDROID_STAGED_DIAGNOSTIC_PID", "")
    expected_serial = env.get("SIMPLEOFFICE_ANDROID_STAGED_DIAGNOSTIC_SERIAL", "emulator-5564")
    if (env.get("GITHUB_ACTIONS") != "true" or serial not in {"emulator-5564", "emulator-5566"}
            or serial != expected_serial or not re.fullmatch(r"[1-9][0-9]{0,8}", pid)):
        return
    try:
        home = Path(env["ANDROID_USER_HOME"]).resolve(strict=True)
        runner = Path(env["RUNNER_TEMP"]).resolve(strict=True)
        if home.parent != runner or not home.name.startswith("nfc-android."):
            return
    except (KeyError, OSError, RuntimeError):
        return
    prefix = "simpleoffice_android_staged_diagnostic"
    target, connection = "unknown", "unknown"
    if page is not None:
        try:
            closed = page.is_closed()
            if isinstance(closed, bool):
                target = "closed" if closed else "open"
        except Exception:
            pass
        try:
            connected = page.context.browser.is_connected()
            if isinstance(connected, bool):
                connection = "connected" if connected else "disconnected"
        except Exception:
            pass
    output(f"{prefix} webview_target={target} cdp_connection={connection}")
    state = process_state(int(pid))
    output(f"{prefix} emulator_pid_state={state if state in {'present', 'missing', 'unknown'} else 'unknown'}")
    listing = _capture(["adb", "devices"], run)
    device_state = "unavailable"
    if listing is not None:
        device_state = "absent"
        for row in listing.splitlines()[:128]:
            columns = row.split()
            if len(columns) >= 2 and columns[0] == serial:
                device_state = columns[1] if columns[1] in {"device", "offline", "unauthorized"} else "unknown"
                break
    output(f"{prefix} adb_listing={device_state}")
    status = _capture(["adb", "-s", serial, "get-state"], run)
    state = status.strip() if status is not None else "unavailable"
    output(f"{prefix} adb_state={state if state in {'device', 'offline', 'unknown', 'unauthorized'} else 'unavailable'}")
    process = _capture(["adb", "-s", serial, "shell", "pidof", "de.simpleoffice4me.android"], run)
    output(f"{prefix} app_pid={'present' if process and re.fullmatch(r'[0-9 ]+', process.strip()) else 'not_observed'}")
    logs = _capture(["adb", "-s", serial, "logcat", "-d", "-t", "300", "-v", "brief",
                     "AndroidRuntime:E", "ActivityManager:I", "chromium:E", "cr_ChildProcessConn:E",
                     "lmkd:I", "lowmemorykiller:I", "libc:F", "DEBUG:F", "*:S"], run)
    for label, content in (("android", logs), ("emulator", None)):
        if label == "emulator":
            try:
                content = read_tail(home)
            except OSError:
                content = None
        if content is None:
            output(f"{prefix} {label}_log=unavailable")
            continue
        counts = " ".join(f"{key}={value}" for key, value in category_counts(content).items())
        output(f"{prefix} {label}_category_counts {counts}")
