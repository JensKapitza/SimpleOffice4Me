import errno
import io
import tempfile
from contextlib import redirect_stderr
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.osm_download_worker import run_osm_download


class OsmDownloadWorkerTest(unittest.TestCase):
    def test_download_is_followed_by_forced_resumable_index(self):
        with tempfile.TemporaryDirectory() as root, \
             patch("tools.osm_download_worker.lower_process_priority"), \
             patch("tools.osm_download_worker.LocalAddressIndex.download_region", return_value=Path(root) / "germany-latest.osm.pbf") as download, \
             patch("tools.osm_download_worker.run_osm_index", return_value=0) as index:
            self.assertEqual(0, run_osm_download(root, "germany"))
        download.assert_called_once_with("germany")
        index.assert_called_once_with(root, force=True)

    def test_unknown_region_is_rejected_before_download(self):
        with tempfile.TemporaryDirectory() as root, \
             patch("tools.osm_download_worker.LocalAddressIndex.download_region") as download:
            self.assertEqual(2, run_osm_download(root, "unknown"))
        download.assert_not_called()

    def test_full_volume_preserves_diagnostic_and_does_not_build(self):
        stderr = io.StringIO()
        with tempfile.TemporaryDirectory() as root, redirect_stderr(stderr), patch(
            "tools.osm_download_worker.lower_process_priority"
        ), patch("tools.osm_download_worker.LocalAddressIndex") as factory, patch(
            "tools.osm_download_worker.run_osm_index"
        ) as build:
            scanner = factory.return_value
            scanner.download_region.side_effect = ValueError("Not enough disk space to continue the OSM download")
            scanner._write_status.side_effect = OSError(errno.ENOSPC, "status path exhausted")
            self.assertEqual(1, run_osm_download(root, "germany"))
        self.assertIn("Not enough disk space", stderr.getvalue())
        build.assert_not_called()


    def test_full_status_read_preserves_download_failure(self):
        for number in {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}:
            with self.subTest(errno=number):
                stderr = io.StringIO()
                with tempfile.TemporaryDirectory() as root, redirect_stderr(stderr), patch(
                    "tools.osm_download_worker.lower_process_priority"
                ), patch("tools.osm_download_worker.LocalAddressIndex") as factory, patch(
                    "tools.osm_download_worker.run_osm_index"
                ) as build, self.assertLogs("app.osm_download_space", "WARNING"):
                    scanner = factory.return_value
                    scanner.download_region.side_effect = TimeoutError("synthetic download timeout")
                    scanner.status.side_effect = OSError(number, "status volume exhausted")
                    self.assertEqual(1, run_osm_download(root, "germany"))
                    scanner.download_region.assert_called_once_with("germany")
                    scanner._write_status.assert_not_called()
                    build.assert_not_called()
                self.assertIn("synthetic download timeout", stderr.getvalue())

    def test_normal_status_read_preserves_ready_flag(self):
        with tempfile.TemporaryDirectory() as root, redirect_stderr(io.StringIO()), patch(
            "tools.osm_download_worker.lower_process_priority"
        ), patch("tools.osm_download_worker.LocalAddressIndex") as factory, patch(
            "tools.osm_download_worker.run_osm_index"
        ) as build:
            scanner = factory.return_value
            scanner.download_region.side_effect = TimeoutError("synthetic timeout")
            scanner.status.return_value = {"ready": True}
            self.assertEqual(1, run_osm_download(root, "germany"))
            scanner._write_status.assert_called_once_with(
                state="error", ready=True, resumable=True, error="synthetic timeout",
            )
            build.assert_not_called()


if __name__ == "__main__":
    unittest.main()
