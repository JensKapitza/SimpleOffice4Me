"""Actual filesystem checks plus injected sync failures, never a power-cut claim."""
import contextlib
import io
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from check_image_event_storage import main as check_image_outbox
from debian_event_storage import DebianEventStorage
from device_event_codec import DeviceOutbox, encode_ack

_ACK = encode_ack(1, "a" * 32)


def _fail_after_first_directory_sync():
    sync = os.fsync
    directory_syncs = 0

    def fail_commit(fd):
        nonlocal directory_syncs
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            directory_syncs += 1
            if directory_syncs > 1:
                raise OSError("injected directory fsync failure")
        sync(fd)

    return fail_commit


class DebianEventStorageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.state = self.directory / "pending"
        self.storage = DebianEventStorage(self.directory)
        self.outbox = DeviceOutbox(self.storage.load, self.storage.replace)

    def _invoke_image_check(self, directory, phase, expected_arch, *, actual_arch, uid):
        output = io.StringIO()
        with (
            patch("sys.argv", ["check_image_event_storage.py", str(directory), phase, expected_arch]),
            patch("check_image_event_storage.geteuid", return_value=uid),
            patch("check_image_event_storage.uname", return_value=SimpleNamespace(machine=actual_arch)),
            contextlib.redirect_stdout(output),
        ):
            check_image_outbox()
        return output.getvalue().strip()

    def test_image_check_runs_all_storage_phases_for_both_supported_architectures(self):
        for arch in ("aarch64", "x86_64"):
            with self.subTest(arch=arch):
                directory = self.directory / arch
                directory.mkdir(mode=0o700)
                for phase in ("write", "ack", "next"):
                    result = self._invoke_image_check(directory, phase, arch, actual_arch=arch, uid=65534)
                    self.assertEqual(f"scanstation_image_outbox_phase={phase}; arch={arch}", result)
                storage = DebianEventStorage(directory)
                self.assertEqual(b"SO1 2 fixture-second\n", DeviceOutbox(storage.load, storage.replace).pending())

    def test_image_check_rejects_wrong_architecture_unknown_target_and_privileged_user(self):
        cases = [
            ("x86_64", "aarch64", 65534, RuntimeError, "does not match"),
            ("aarch64", "x86_64", 65534, RuntimeError, "does not match"),
            ("x86_64", "x86_64", 0, RuntimeError, "unprivileged"),
            ("other", "other", 65534, ValueError, "unsupported"),
        ]
        for expected, actual, uid, error, message in cases:
            with self.subTest(expected=expected, actual=actual, uid=uid):
                with self.assertRaisesRegex(error, message):
                    self._invoke_image_check(self.directory, "write", expected, actual_arch=actual, uid=uid)
                self.assertFalse(self.state.exists())

    def test_explicit_enrollment_and_separate_process_reads_identical_event(self):
        with self.assertRaises(FileNotFoundError):
            self.outbox.queue("button-a")
        self.storage.initialize()
        first = self.outbox.queue("button-a")
        with self.assertRaises(FileExistsError):
            self.storage.initialize()
        program = (
            "from debian_event_storage import DebianEventStorage\n"
            "from device_event_codec import DeviceOutbox, encode_ack\n"
            "import sys\n"
            "storage = DebianEventStorage(sys.argv[1])\n"
            "outbox = DeviceOutbox(storage.load, storage.replace)\n"
            "sys.stdout.buffer.write(outbox.pending())\n"
            "outbox.acknowledge(encode_ack(1, 'a' * 32))\n"
        )
        result = subprocess.run([sys.executable, "-c", program, str(self.directory)],
                                cwd=Path(__file__).resolve().parent, stdout=subprocess.PIPE,
                                check=True, timeout=10)
        self.assertEqual(result.stdout, first)
        self.assertIsNone(self.outbox.pending())
        self.assertEqual(self.outbox.queue("button-b"), b"SO1 2 button-b\n")
        self.assertEqual(stat.S_IMODE(self.state.stat().st_mode), 0o600)

    def test_file_sync_failure_does_not_make_an_event_visible(self):
        self.storage.initialize()
        sync = os.fsync

        def fail_file(fd):
            if stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError("injected file fsync failure")
            sync(fd)

        with patch("debian_event_storage.os.fsync", side_effect=fail_file):
            with self.assertRaises(OSError):
                self.outbox.queue("button-a")
        self.assertIsNone(self.outbox.pending())
        self.assertEqual(list(self.directory.iterdir()), [self.state])
        self.assertEqual(self.outbox.queue("button-a"), b"SO1 1 button-a\n")

    def test_directory_sync_failure_withholds_receipt_until_sync_recovers(self):
        self.storage.initialize()
        self.outbox.queue("button-a")
        with patch("debian_event_storage.os.fsync", side_effect=_fail_after_first_directory_sync()):
            with self.assertRaises(OSError):
                self.outbox.acknowledge(_ACK)
            with self.assertRaises(OSError):
                self.outbox.pending()
        self.assertIsNone(self.outbox.pending())
        self.assertEqual(self.outbox.queue("button-b"), b"SO1 2 button-b\n")

    def test_pending_frame_stays_unavailable_during_failed_directory_sync(self):
        self.storage.initialize()
        with patch("debian_event_storage.os.fsync", side_effect=_fail_after_first_directory_sync()):
            with self.assertRaises(OSError):
                self.outbox.queue("button-a")
            with self.assertRaises(OSError):
                self.outbox.pending()
        self.assertEqual(self.outbox.pending(), b"SO1 1 button-a\n")
        with self.assertRaises(ValueError):
            self.outbox.queue("button-b")

    def _kill_writer_around_replace(self, phase):
        program = """
import os
import signal
import sys
import debian_event_storage
from debian_event_storage import DebianEventStorage
from device_event_codec import DeviceOutbox, encode_ack

storage = DebianEventStorage(sys.argv[1])
outbox = DeviceOutbox(storage.load, storage.replace)
original = os.replace

def replace(*args, **kwargs):
    if sys.argv[2] == "after":
        original(*args, **kwargs)
    os.kill(os.getpid(), signal.SIGKILL)

debian_event_storage.os.replace = replace
outbox.acknowledge(encode_ack(1, "a" * 32))
"""
        result = subprocess.run([sys.executable, "-c", program, str(self.directory), phase],
                                cwd=Path(__file__).resolve().parent, timeout=10)
        self.assertEqual(result.returncode, -signal.SIGKILL)

    def test_abrupt_writer_exit_before_replace_retains_exact_event(self):
        self.storage.initialize()
        first = self.outbox.queue("button-a")
        for _attempt in range(3):
            self._kill_writer_around_replace("before")
            self.assertEqual(len(list(self.directory.iterdir())), 2)
        reopened = DebianEventStorage(self.directory)
        outbox = DeviceOutbox(reopened.load, reopened.replace)
        self.assertEqual(outbox.pending(), first)
        self.assertEqual(outbox.acknowledge(_ACK), "a" * 32)
        self.assertEqual(list(self.directory.iterdir()), [self.state])
        self.assertEqual(outbox.queue("button-b"), b"SO1 2 button-b\n")

    def test_abrupt_writer_exit_after_replace_keeps_next_counter(self):
        self.storage.initialize()
        self.outbox.queue("button-a")
        self._kill_writer_around_replace("after")
        reopened = DebianEventStorage(self.directory)
        outbox = DeviceOutbox(reopened.load, reopened.replace)
        self.assertIsNone(outbox.pending())
        with self.assertRaises(ValueError):
            outbox.acknowledge(_ACK)
        self.assertEqual(outbox.queue("button-b"), b"SO1 2 button-b\n")

    def test_rejects_nonprivate_directory_and_nonregular_or_oversized_state(self):
        self.directory.chmod(0o755)
        with self.assertRaises(PermissionError):
            self.storage.initialize()
        self.directory.chmod(0o700)
        os.mkfifo(self.state, 0o600)
        with self.assertRaises(PermissionError):
            self.outbox.pending()
        self.state.unlink()
        self.state.symlink_to("missing")
        with self.assertRaises(OSError):
            self.outbox.pending()
        self.state.unlink()
        self.storage.initialize()
        self.state.write_bytes(b"a" * 97)
        with self.assertRaises(ValueError):
            self.outbox.pending()
