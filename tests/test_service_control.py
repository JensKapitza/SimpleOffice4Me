import json
import os
import signal
import subprocess
import sys
import tempfile
import uuid
import unittest
from pathlib import Path
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

from tools import service_control


class ServiceControlTests(unittest.TestCase):
    def test_exclusive_lease_is_idempotent_and_released(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "worker.lock"
            with service_control.exclusive_lease(path) as first:
                self.assertTrue(first)
                with service_control.exclusive_lease(path) as second:
                    self.assertFalse(second)
            with service_control.exclusive_lease(path) as third:
                self.assertTrue(third)

    def test_strict_status_keeps_uncertain_records(self):
        for error, command in ((PermissionError("synthetic"), ""), (None, "")):
            with self.subTest(error=error), tempfile.TemporaryDirectory() as temp, patch.object(service_control, "RUN_DIR", Path(temp)):
                record = {"version":1,"role":"web","pid":1234,"marker":"synthetic"}
                path = Path(temp)/"web.json"
                path.write_text(json.dumps(record))
                with patch.object(service_control.os,"name","posix"), patch.object(service_control.os,"kill",side_effect=error), patch.object(service_control,"_command_line",return_value=command):
                    with self.assertRaises(RuntimeError):
                        service_control.strict_running_roles()
                    self.assertTrue(path.exists())

    def test_strict_status_distinguishes_absent_and_running(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(service_control,"RUN_DIR",Path(temp)):
            self.assertEqual([],service_control.strict_running_roles())
            record={"version":1,"role":"web","pid":1234,"marker":"synthetic"}
            (Path(temp)/"web.json").write_text(json.dumps(record))
            with patch.object(service_control.os,"name","posix"), patch.object(service_control.os,"kill",side_effect=ProcessLookupError("synthetic")):
                self.assertEqual([],service_control.strict_running_roles())
            with patch.object(service_control.os,"name","posix"), patch.object(service_control.os,"kill"), patch.object(service_control,"_command_line",return_value="python synthetic"):
                self.assertEqual(["web"],service_control.strict_running_roles())

    def test_strict_status_refuses_invalid_record(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(service_control,"RUN_DIR",Path(temp)):
            path=Path(temp)/"web.json";path.write_text("invalid")
            with self.assertRaises(RuntimeError):
                service_control.strict_running_roles()
            self.assertEqual("invalid",path.read_text())

    def test_strict_reader_size_boundary_and_bad_pid_format(self):
        record = {"version": 1, "role": "web", "pid": 1234, "marker": "synthetic"}
        raw = json.dumps(record).encode("utf-8")
        cap = 64 * 1024
        with tempfile.TemporaryDirectory() as temp, patch.object(service_control, "RUN_DIR", Path(temp)):
            path = Path(temp) / "web.json"
            exact = raw + b" " * (cap - len(raw))
            path.write_bytes(exact)
            self.assertEqual(record, service_control.read("web"))
            path.write_bytes(exact + b" ")
            with patch.object(service_control, "_process_state") as probe, patch.object(service_control.os, "kill") as kill:
                self.assertIsNone(service_control.read("web"))
                with self.assertRaises(RuntimeError):
                    service_control.strict_running_roles(["web"])
                probe.assert_not_called()
                kill.assert_not_called()
            for invalid in (True, 1.25, "1234", float("nan"), float("inf"),
                            float("-inf"), 0, -1, 2**31, 10**100):
                with self.subTest(pid=invalid), patch.object(service_control, "_process_state") as probe, patch.object(service_control.os, "kill") as kill:
                    path.write_text(json.dumps({**record, "pid": invalid}), encoding="utf-8")
                    self.assertIsNone(service_control.read("web"))
                    with self.assertRaises(RuntimeError):
                        service_control.strict_running_roles(["web"])
                    probe.assert_not_called()
                    kill.assert_not_called()
            for invalid in ({**record, "version": True}, {**record, "marker": None},
                            {**record, "marker": ""}, {**record, "marker": "a\x00b"}):
                path.write_text(json.dumps(invalid), encoding="utf-8")
                self.assertIsNone(service_control.read("web"))

    def test_reader_refuses_short_eof_or_file_mutation(self):
        record = {"version": 1, "role": "web", "pid": 1234, "marker": "synthetic"}
        raw = json.dumps(record).encode("utf-8")
        padded = raw + b" " * 64
        real_fdopen = os.fdopen
        # Actual concurrent file mutations here are POSIX fixtures; the complete
        # record and short-read checks still run with Windows sharing semantics.
        scenarios = ("short-eof", "grow", "shrink", "mtime") if os.name == "posix" else ("short-eof",)
        with tempfile.TemporaryDirectory() as temp, patch.object(service_control, "RUN_DIR", Path(temp)):
            path = Path(temp) / "web.json"
            for scenario in scenarios:
                with self.subTest(scenario=scenario):
                    path.write_bytes(padded)
                    @contextmanager
                    def fdopen(fd, mode, *, closefd):
                        self.assertFalse(closefd)
                        with real_fdopen(fd, mode, closefd=False) as handle:
                            def read(amount):
                                self.assertEqual(64 * 1024 + 1, amount)
                                result = handle.read(amount)
                                if scenario == "short-eof":
                                    return raw
                                if scenario == "grow":
                                    with path.open("ab") as writer:
                                        writer.write(b" ")
                                elif scenario == "shrink":
                                    path.write_bytes(raw)
                                else:
                                    info = path.stat()
                                    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 2_000_000_000))
                                return result
                            yield MagicMock(read=read)
                    with patch.object(service_control.os, "fdopen", side_effect=fdopen):
                        self.assertIsNone(service_control.read("web"))

    def test_reader_rejects_directory_before_open(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(service_control, "RUN_DIR", Path(temp)):
            (Path(temp) / "web.json").mkdir()
            with patch.object(service_control.os, "open", side_effect=AssertionError("nonregular open")):
                self.assertIsNone(service_control.read("web"))
                with self.assertRaises(RuntimeError):
                    service_control.strict_running_roles(["web"])

    @unittest.skipUnless(os.name == "posix", "POSIX symlink fixture")
    def test_reader_rejects_symlink_before_open(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(service_control, "RUN_DIR", Path(temp)):
            target = Path(temp) / "target.json"
            target.write_bytes(b"not a service record")
            (Path(temp) / "web.json").symlink_to(target)
            with patch.object(service_control.os, "open", side_effect=AssertionError("symlink open")):
                self.assertIsNone(service_control.read("web"))
            self.assertEqual(b"not a service record", target.read_bytes())

    def test_reader_rejects_replaced_regular_inode_before_read(self):
        record = {"version": 1, "role": "web", "pid": 1234, "marker": "synthetic"}
        real_open = os.open
        with tempfile.TemporaryDirectory() as temp, patch.object(service_control, "RUN_DIR", Path(temp)):
            path = Path(temp) / "web.json"
            replacement = Path(temp) / "replacement.json"
            path.write_text(json.dumps(record), encoding="utf-8")
            replacement.write_text(json.dumps(record), encoding="utf-8")
            def swapped_open(name, flags, *args, **kwargs):
                os.replace(replacement, path)
                return real_open(name, flags, *args, **kwargs)
            with patch.object(service_control.os, "open", side_effect=swapped_open), patch.object(service_control.os, "fdopen", side_effect=AssertionError("wrong inode read")):
                self.assertIsNone(service_control.read("web"))

    @unittest.skipUnless(os.name == "posix" and hasattr(os, "mkfifo") and hasattr(os, "O_NONBLOCK"), "POSIX nonblocking FIFO fixture")
    def test_reader_fifo_and_fifo_replacement_are_bounded(self):
        program = '''
import json, os, tempfile
from pathlib import Path
from unittest.mock import patch
from tools import service_control as service
with tempfile.TemporaryDirectory() as temp, patch.object(service, 'RUN_DIR', Path(temp)):
    path = Path(temp) / 'web.json'
    os.mkfifo(path)
    with patch.object(service.os, 'open', side_effect=AssertionError('FIFO open')):
        assert service.read('web') is None
    path.unlink()
    path.write_text(json.dumps({'version':1, 'role':'web', 'pid':1234, 'marker':'synthetic'}))
    real_open = os.open
    def swapped_open(name, flags, *args, **kwargs):
        assert flags & os.O_NONBLOCK
        path.unlink()
        os.mkfifo(path)
        return real_open(name, flags, *args, **kwargs)
    with patch.object(service.os, 'open', side_effect=swapped_open), patch.object(service.os, 'fdopen', side_effect=AssertionError('FIFO read')):
        assert service.read('web') is None
'''
        result = subprocess.run([sys.executable, "-c", program],
                                cwd=Path(__file__).resolve().parents[1],
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=5, check=False)
        self.assertEqual(0, result.returncode, result.stderr.decode(errors="replace"))

    def test_reader_closes_descriptor_when_fdopen_fails(self):
        real_open = os.open
        descriptors = []
        with tempfile.TemporaryDirectory() as temp, patch.object(service_control, "RUN_DIR", Path(temp)):
            path = Path(temp) / "web.json"
            path.write_text(json.dumps({"version": 1, "role": "web", "pid": 1234, "marker": "synthetic"}))
            def tracked_open(*args, **kwargs):
                fd = real_open(*args, **kwargs)
                descriptors.append(fd)
                return fd
            with patch.object(service_control.os, "open", side_effect=tracked_open), patch.object(service_control.os, "fdopen", side_effect=OSError("synthetic fdopen failure")):
                self.assertIsNone(service_control.read("web"))
            self.assertEqual(1, len(descriptors))
            with self.assertRaises(OSError):
                os.fstat(descriptors[0])

    def test_windows_probe_never_signals_a_process(self):
        record={"pid":1234,"marker":"synthetic"}
        with patch.object(service_control.os,"name","nt"), patch.object(service_control,"_windows_process_command",return_value=("present","python synthetic")), patch.object(service_control.os,"kill") as kill:
            self.assertTrue(service_control.process_matches(record))
            kill.assert_not_called()

    def test_windows_read_only_query_distinguishes_absence_and_failed_inspection(self):
        for code, output, expected in ((0,"absent",("absent","")), (0,"present:python synthetic",("present","python synthetic")), (0,"unknown",("unknown","")), (1,"absent",("unknown",""))):
            with self.subTest(code=code, output=output), patch.object(service_control.subprocess,"run",return_value=MagicMock(returncode=code,stdout=output)) as run, patch.object(service_control.os,"kill") as kill:
                self.assertEqual(expected,service_control._windows_process_command(1234))
                self.assertEqual("1234", run.call_args.kwargs["env"]["SIMPLEOFFICE_STATUS_PID"])
                self.assertNotIn("1234", run.call_args.args[0][-1])
                kill.assert_not_called()

    def test_windows_probe_is_bounded_and_redacts_failures(self):
        confidential = "synthetic-private-command-line"
        cases = (
            (subprocess.TimeoutExpired("powershell", 15, output=confidential, stderr=confidential), None, "timeout"),
            (OSError(confidential), None, "unavailable"),
            (None, MagicMock(returncode=1, stdout=confidential, stderr=confidential), "exit-error"),
            (None, MagicMock(returncode=0, stdout=confidential, stderr=confidential), "unknown-output"),
        )
        for error, result, diagnostic in cases:
            with self.subTest(diagnostic=diagnostic), patch.object(service_control.subprocess, "run", side_effect=error, return_value=result) as run, patch.object(service_control.os, "kill") as kill:
                with self.assertLogs(service_control.__name__, level="DEBUG") as messages:
                    self.assertEqual(("unknown", ""), service_control._windows_process_command(1234))
                self.assertEqual(15, run.call_args.kwargs["timeout"])
                self.assertIn(diagnostic, "\n".join(messages.output))
                self.assertNotIn(confidential, "\n".join(messages.output))
                kill.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "requires actual Windows PowerShell/CIM")
    def test_windows_probe_checks_actual_owned_child_without_signals(self):
        marker = "simpleoffice-service-fixture-" + uuid.uuid4().hex
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(180)", marker],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            record = {"pid": child.pid, "marker": marker}

            def check(query, expected):
                # Record only the fixed diagnostic codes and elapsed time. The
                # failure identifies a cold timeout vs. missing/invalid CIM
                # output without logging either process's command line.
                with self.assertLogs(service_control.__name__, level="DEBUG") as messages:
                    actual = query()
                self.assertEqual(expected, actual, " | ".join(messages.output))
                print("Windows native service probe:", " | ".join(messages.output), flush=True)

            with patch.object(service_control.os, "kill") as kill:
                check(lambda: service_control.process_matches(record), True)
                check(lambda: service_control._process_state(record), "running")
                check(lambda: service_control._process_state({**record, "marker": "not-" + marker}), "unknown")
                kill.assert_not_called()
            self.assertIsNone(child.poll())
            child.terminate()  # only the isolated child created by this test
            child.wait(timeout=10)
            with patch.object(service_control.os, "kill") as kill:
                check(lambda: service_control._process_state(record), "absent")
                kill.assert_not_called()
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=10)

    def test_strict_stop_never_signals_on_unknown_status(self):
        with patch.object(service_control,"_strict_records",return_value=[("web",{"pid":1234,"marker":"synthetic"})]), patch.object(service_control,"_process_state",return_value="unknown"), patch.object(service_control.os,"kill") as kill:
            self.assertFalse(service_control.strict_stop())
            kill.assert_not_called()

    def test_strict_stop_waits_until_known_absence(self):
        with patch.object(service_control,"_strict_records",return_value=[("web",{"pid":1234,"marker":"synthetic"})]), patch.object(service_control,"_process_state",side_effect=["running","absent"]), patch.object(service_control.os,"kill") as kill:
            self.assertTrue(service_control.strict_stop())
            kill.assert_called_once_with(1234,signal.SIGTERM)

    def test_scoped_stop_does_not_touch_other_roles(self):
        with patch.object(service_control, "read", return_value=None) as read:
            self.assertTrue(service_control.stop(roles=["mini"]))
            read.assert_called_once_with("mini")

    def test_register_uses_private_atomic_record_and_unregisters_own_pid(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(service_control, "RUN_DIR", Path(temp)):
            service_control.register("web", os.getpid(), "test_service_control")
            record = service_control.read("web")
            self.assertEqual(os.getpid(), record["pid"])
            self.assertEqual("test_service_control", record["marker"])
            with patch("tools.service_control._command_line", return_value="python test_service_control"):
                self.assertTrue(service_control.process_matches(record))
            self.assertEqual(0o600, (Path(temp) / "web.json").stat().st_mode & 0o777)
            service_control.unregister("web", os.getpid())
            self.assertIsNone(service_control.read("web"))

    def test_register_closes_raw_descriptor_if_fdopen_fails(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(service_control, "RUN_DIR", Path(temp)):
            with patch("tools.service_control.os.open", return_value=12345), patch(
                "tools.service_control.os.fdopen", side_effect=OSError("fdopen failed")
            ), patch("tools.service_control.os.close") as close:
                with self.assertRaisesRegex(OSError, "fdopen failed"):
                    service_control.register("web", os.getpid(), "marker")
                close.assert_called_once_with(12345)

    def test_register_never_raw_closes_after_fdopen_takes_ownership(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(service_control, "RUN_DIR", Path(temp)):
            handle = MagicMock()
            handle.__enter__.return_value = handle
            handle.__exit__.return_value = False
            handle.fileno.return_value = 12345
            with patch("tools.service_control.os.open", return_value=12345), patch(
                "tools.service_control.os.fdopen", return_value=handle
            ), patch("tools.service_control.os.fsync"), patch(
                "tools.service_control.os.replace", side_effect=OSError("replace failed")
            ), patch("tools.service_control.os.close") as close:
                with self.assertRaisesRegex(OSError, "replace failed"):
                    service_control.register("web", os.getpid(), "marker")
                close.assert_not_called()
                handle.__exit__.assert_called_once()

    @unittest.skipIf(os.name == "nt", "POSIX signal behavior")
    def test_stop_terminates_only_a_matching_registered_process(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(service_control, "RUN_DIR", Path(temp)):
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "simpleoffice-test-marker"])
            try:
                service_control.register("index", child.pid, "simpleoffice-test-marker")
                with patch("tools.service_control.process_matches", side_effect=[True, False, False]):
                    self.assertTrue(service_control.stop(timeout=5))
                child.wait(timeout=5)
                self.assertIsNone(service_control.read("index"))
            finally:
                if child.poll() is None:
                    child.kill()

    def test_stale_or_reused_pid_is_not_signalled(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(service_control, "RUN_DIR", Path(temp)):
            service_control.register("web", os.getpid(), "marker-that-is-not-in-this-process")
            real_kill = os.kill
            calls = []

            def safe_kill(pid, sig):
                calls.append((pid, sig))
                return real_kill(pid, sig)

            with patch("tools.service_control.os.kill", side_effect=safe_kill):
                self.assertTrue(service_control.stop(timeout=1))
            self.assertNotIn((os.getpid(), signal.SIGTERM), calls)

    def test_invalid_role_and_pid_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(service_control, "RUN_DIR", Path(temp)):
            with self.assertRaises(ValueError):
                service_control.register("unknown", os.getpid(), "marker")
            with self.assertRaises(ValueError):
                service_control.register("web", 0, "marker")
            with self.assertRaises(ValueError):
                service_control.read("../web")

    def test_nonpositive_pid_is_never_signalled(self):
        with patch("tools.service_control.os.kill") as kill:
            self.assertFalse(service_control.process_matches({"pid": 0, "marker": "marker"}))
            kill.assert_not_called()

    def test_windows_process_lookup_passes_pid_outside_powershell_source(self):
        completed = MagicMock(returncode=0, stdout="python service.py")
        with patch.object(service_control.os, "name", "nt"), patch.object(service_control.sys, "platform", "win32"), patch(
            "tools.service_control.subprocess.run", return_value=completed
        ) as run:
            self.assertEqual("python service.py", service_control._command_line(1234))
        command = run.call_args.args[0]
        self.assertEqual("1234", command[-1])
        self.assertNotIn("1234", command[-2])
        self.assertIn("$args[0]", command[-2])

    def test_invalid_state_records_are_ignored(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(service_control, "RUN_DIR", Path(temp)):
            path = Path(temp) / "web.json"
            path.write_text("not-json", encoding="utf-8")
            self.assertIsNone(service_control.read("web"))

            path.write_text("x" * (64 * 1024 + 1), encoding="utf-8")
            self.assertIsNone(service_control.read("web"))

            path.write_text(
                json.dumps({"version": 1, "role": "web", "pid": os.getpid(), "marker": "bad\u0000marker"}),
                encoding="utf-8",
            )
            self.assertIsNone(service_control.read("web"))

    @unittest.skipIf(os.name == "nt", "symlink semantics differ on Windows")
    def test_state_symlink_is_not_followed(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(service_control, "RUN_DIR", Path(temp)):
            target = Path(temp) / "outside.json"
            target.write_text("{}", encoding="utf-8")
            state = Path(temp) / "web.json"
            state.symlink_to(target)
            self.assertIsNone(service_control.read("web"))
            with self.assertRaises(RuntimeError):
                service_control.register("web", os.getpid(), "marker")
