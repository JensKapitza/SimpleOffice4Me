"""Bounded category-only diagnostics for a failed disposable staged-file picker."""
from __future__ import annotations

from collections import deque
import os
from pathlib import Path
import re
import stat
import subprocess
import threading
import time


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


def _scope(serial, environ):
    env = os.environ if environ is None else environ
    pid = env.get("SIMPLEOFFICE_ANDROID_STAGED_DIAGNOSTIC_PID", "")
    expected_serial = env.get("SIMPLEOFFICE_ANDROID_STAGED_DIAGNOSTIC_SERIAL", "emulator-5564")
    if (env.get("GITHUB_ACTIONS") != "true" or serial not in {"emulator-5564", "emulator-5566"}
            or serial != expected_serial or not re.fullmatch(r"[1-9][0-9]{0,8}", pid)):
        return None
    try:
        home = Path(env["ANDROID_USER_HOME"]).resolve(strict=True)
        runner = Path(env["RUNNER_TEMP"]).resolve(strict=True)
        if home.parent != runner or not home.name.startswith("nfc-android."):
            return None
    except (KeyError, OSError, RuntimeError):
        return None
    return home, int(pid)


_PHASES = frozenset({
    "started", "fixture_seeded", "form_ready", "cancel_unmodified", "file_selected",
    "first_submit_returned", "first_put_request_seen", "first_put_200", "first_ack_verified",
    "paused_checkpoint_verified", "reload_reselected", "resume_submit_returned", "resume_get_200", "resume_ack_verified", "finalize_receipt_verified", "original_verified",
})
_TRANSPORT = frozenset({
    "tracker_started", "tracker_eof", "tracker_stopped", "tracker_unavailable", "tracker_stop_unconfirmed",
    "adb_device", "adb_offline", "adb_unauthorized", "adb_unknown",
    "target_closed", "cdp_disconnected",
})


def _track_state(serial, line):
    fields = line.strip().split(maxsplit=2)
    if len(fields) < 2 or fields[0] != serial:
        return None
    return "adb_" + (fields[1] if fields[1] in {"device", "offline", "unauthorized"} else "unknown")


class StagedTimeline:
    """Bounded test-only observation; the acceptance never depends on it."""

    def __init__(self, serial, *, clock=time.monotonic):
        self.serial = serial
        self.clock = clock
        self.started = clock()
        self.phases = deque(maxlen=24)
        self.transport = deque(maxlen=32)
        self.lock = threading.Lock()
        self.sequence = 0
        self.process = None
        self.thread = None
        self.listeners = []
        self.last_state = None
        self.closing = threading.Event()

    def _record(self, destination, label):
        with self.lock:
            elapsed = max(0, min(900_000, int((self.clock() - self.started) * 1000)))
            self.sequence += 1
            destination.append((elapsed, self.sequence, label))

    def phase(self, label):
        if label in _PHASES:
            self._record(self.phases, label)

    def event(self, label):
        if label in _TRANSPORT:
            self._record(self.transport, label)

    def track(self, stream):
        # A tracker line is bounded even when the child returns malformed output.
        # Do not parse a continuation fragment as a complete device record.
        truncated = False
        observed = False
        try:
            while True:
                line = stream.readline(512)
                if not line:
                    break
                complete = line.endswith("\n")
                if truncated or not complete:
                    truncated = not complete
                    continue
                state = _track_state(self.serial, line)
                if state is not None:
                    observed = True
                    if state != self.last_state:
                        self.event(state)
                        self.last_state = state
        except Exception:
            self.event("tracker_unavailable")
        finally:
            if not observed and not self.closing.is_set():
                self.event("tracker_unavailable")
            self.event("tracker_stopped" if self.closing.is_set() else "tracker_eof")
            try:
                stream.close()
            except Exception:
                pass

    def start(self, page, *, popen=subprocess.Popen):
        self.phase("started")
        # These events are observations delivered by Playwright, not OS death proof.
        if page is not None:
            try:
                browser = page.context.browser
                for emitter, name, category in ((page, "close", "target_closed"),
                                                (browser, "disconnected", "cdp_disconnected")):
                    callback = lambda *_args, label=category: self.event(label)
                    emitter.on(name, callback)
                    self.listeners.append((emitter, name, callback))
            except Exception:
                pass
        try:
            self.process = popen(["adb", "track-devices"], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            self.event("tracker_started")
            self.thread = threading.Thread(target=self.track, args=(self.process.stdout,), daemon=True)
            self.thread.start()
        except Exception:
            self.event("tracker_unavailable")

    def watch_first_put(self, page, matches):
        """Observe the first matching browser request only, never its body or URL in output."""
        seen = False

        def observe(request):
            nonlocal seen
            try:
                if not seen and matches(request):
                    seen = True
                    self.phase("first_put_request_seen")
            except Exception:
                pass

        try:
            page.on("request", observe)
            self.listeners.append((page, "request", observe))
        except Exception:
            pass

    def close(self):
        self.closing.set()
        for emitter, name, callback in self.listeners:
            try:
                emitter.remove_listener(name, callback)
            except Exception:
                pass
        self.listeners.clear()
        if self.process is not None:
            try:
                if self.process.poll() is None:
                    self.process.terminate()
                    try:
                        self.process.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        self.process.kill()
                        self.process.wait(timeout=1)
            except Exception:
                self.event("tracker_stop_unconfirmed")
        if self.thread is not None:
            try:
                self.thread.join(timeout=1)
                if self.thread.is_alive():
                    self.event("tracker_stop_unconfirmed")
            except RuntimeError:
                self.event("tracker_stop_unconfirmed")

    def emit(self, output=print):
        with self.lock:
            entries = tuple(self.phases) + tuple(self.transport)
        for elapsed, _sequence, label in sorted(entries):
            output(f"simpleoffice_android_staged_timeline elapsed_ms={elapsed} state={label}")


def start_timeline(serial, page, *, environ=None, clock=time.monotonic, popen=subprocess.Popen):
    if _scope(serial, environ) is None:
        return None
    timeline = StagedTimeline(serial, clock=clock)
    try:
        timeline.start(page, popen=popen)
    except Exception:
        timeline.close()
        return None
    return timeline


def emit(serial, *, page=None, environ=None, run=subprocess.run, process_state=_process_state,
         read_tail=_emulator_log_tail, output=print):
    """Called only after the actual staged step failed; no diagnostic can pass it."""
    valid = _scope(serial, environ)
    if valid is None:
        return
    home, pid = valid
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
    state = process_state(pid)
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
