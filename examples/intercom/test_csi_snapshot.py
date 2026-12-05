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


class DebianBackendTest(unittest.TestCase):
    def test_explicit_native_backend_uses_fixed_pipeline_and_keeps_jpeg_in_memory(self):
        with tempfile.TemporaryDirectory() as directory:
            path = CsiSnapshotTest().make_capture(directory, """
assert sys.argv[1:4] == ["-q", "libcamerasrc", "camera-name=/base/i2c@1/imx708@1a"]
assert "snapshot=true" in sys.argv
assert sys.argv[-3:] == ["fdsink", "fd=1", "sync=false"]
os.write(1, bytes.fromhex("ffd8ffd9"))
""")
            with patch.object(csi_snapshot, "_GSTREAMER", str(path)):
                image = csi_snapshot.capture_snapshot("debian-libcamera", "/base/i2c@1/imx708@1a")
            self.assertEqual(bytes.fromhex("ffd8ffd9"), image)
            self.assertEqual([path], list(Path(directory).iterdir()))

    def test_camera_id_cannot_be_a_pipeline_or_fall_back_to_another_camera(self):
        for backend, camera in [("debian-libcamera", None), ("debian-libcamera", "a ! fakesink"),
                                ("debian-libcamera", 'a"'), ("debian-libcamera", "x\ny"),
                                ("rpicam", "/a"), ("unknown", "/a")]:
            with self.subTest(backend=backend, camera=camera), patch.object(csi_snapshot.subprocess, "Popen") as popen:
                with self.assertRaises(ValueError):
                    csi_snapshot.capture_snapshot(backend, camera)
                popen.assert_not_called()

    @unittest.skipUnless(os.environ.get("SO4ME_INTERCOM_TEST_REAL_GSTREAMER") == "1", "native GStreamer fixture required")
    def test_real_debian_pipeline_encodes_one_decodable_frame_without_camera(self):
        from io import BytesIO
        import subprocess
        from PIL import Image

        subprocess.run(["/usr/bin/gst-inspect-1.0", "libcamerasrc"], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
        image = csi_snapshot._capture(csi_snapshot._gstreamer_command(("videotestsrc", "num-buffers=1")))
        with Image.open(BytesIO(image), formats=["JPEG"]) as jpeg:
            jpeg.load()
            self.assertEqual((640, 480), jpeg.size)


if __name__ == "__main__":
    unittest.main()
