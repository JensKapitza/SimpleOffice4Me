import os
from pathlib import Path
import tempfile
from time import monotonic
import unittest
from unittest.mock import patch

import csi_snapshot


class CsiSnapshotTest(unittest.TestCase):
    def make_capture(self, directory, body):
        path = Path(directory) / "camera"
        path.write_text("#!/usr/bin/env python3\nimport os, sys, time\n" + body, encoding="utf-8")
        path.chmod(0o700)
        return path

    def test_reads_pipe_and_never_asks_camera_to_save_a_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.make_capture(directory, """
assert sys.argv[-2:] == ["--output", "-"]
assert "--nopreview" in sys.argv
os.write(2, b"private camera details")
os.write(1, bytes.fromhex("ffd8"))
os.write(1, bytes.fromhex("fffed9ffd9"))
""")
            with patch.object(csi_snapshot, "_CAMERA", str(path)):
                self.assertEqual(bytes.fromhex("ffd8fffed9ffd9"), csi_snapshot.capture_snapshot())
            self.assertEqual([path], list(Path(directory).iterdir()))

    def test_no_partial_output_from_failed_camera_or_truncated_frame(self):
        for body in [
            'os.write(1, bytes.fromhex("ffd8ffd9")); sys.exit(4)\n',
            'os.write(1, bytes.fromhex("ffd8ff"))\n',
        ]:
            with self.subTest(body=body), tempfile.TemporaryDirectory() as directory:
                with patch.object(csi_snapshot, "_CAMERA", str(self.make_capture(directory, body))):
                    with self.assertRaisesRegex(OSError, "^CSI snapshot unavailable$"):
                        csi_snapshot.capture_snapshot()

    def test_output_is_bounded_even_when_camera_keeps_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.make_capture(directory, 'while True: os.write(1, b"x" * 8192)\n')
            with patch.object(csi_snapshot, "_CAMERA", str(path)), patch.object(csi_snapshot, "_MAX_BYTES", 4096):
                with self.assertRaisesRegex(OSError, "^CSI snapshot unavailable$"):
                    csi_snapshot.capture_snapshot()

    def test_deadline_kills_a_stalled_camera_even_after_a_complete_frame(self):
        for write in ["", 'os.write(1, bytes.fromhex("ffd8ffd9")); os.close(1); ']:
            with self.subTest(write=write), tempfile.TemporaryDirectory() as directory:
                path = self.make_capture(directory, write + "time.sleep(30)\n")
                with patch.object(csi_snapshot, "_CAMERA", str(path)), patch.object(csi_snapshot, "_TIMEOUT_SECONDS", 0.3):
                    started = monotonic()
                    with self.assertRaises(OSError):
                        csi_snapshot.capture_snapshot()
                    self.assertLess(monotonic() - started, 2)

    def test_missing_camera_executable(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(csi_snapshot, "_CAMERA", os.path.join(directory, "absent")):
                with self.assertRaisesRegex(OSError, "^CSI snapshot unavailable$"):
                    csi_snapshot.capture_snapshot()


if __name__ == "__main__":
    unittest.main()
