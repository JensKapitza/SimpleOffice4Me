"""Preserve the primary index-worker result when the status volume is full."""
import errno
import io
import signal
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

from tools.osm_index_worker import OsmIndexInterrupted, run_osm_index


class OsmIndexWorkerTest(unittest.TestCase):
    def run_failure(self, failure, status_failure=None, *, status_read=False):
        stderr = io.StringIO()
        original_handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
        with tempfile.TemporaryDirectory() as root, redirect_stderr(stderr), patch(
            "tools.osm_index_worker.lower_process_priority"
        ), patch("tools.osm_index_worker.PurePythonAddressIndex") as factory:
            index = factory.return_value
            index.build_lock = Path(root) / "build.lock"
            source = Path(root) / "test.osm.pbf"
            source.write_bytes(b"source")
            index.downloaded_source.return_value = source
            index.build.side_effect = failure
            index.status.return_value = {"ready": True}
            if status_read:
                index.status.side_effect = status_failure
            else:
                index._write_status.side_effect = status_failure
            try:
                result = run_osm_index(root, force=True)
            finally:
                self.assertEqual(original_handlers, {sig: signal.getsignal(sig) for sig in original_handlers})
                self.assertEqual(b"source", source.read_bytes())
                index.build.assert_called_once()
        return result, stderr.getvalue(), index

    def test_full_status_volume_preserves_index_failure_and_interruption(self):
        for number in {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}:
            for failure, expected, message in (
                (ValueError("synthetic PBF error"), 1, "synthetic PBF error"),
                (OsmIndexInterrupted("signal"), 130, "OSM-Indexierung unterbrochen"),
            ):
                for status_read in (False, True):
                    with self.subTest(errno=number, exit_code=expected, status_read=status_read):
                        result, diagnostic, _ = self.run_failure(
                            failure, OSError(number, "status volume"), status_read=status_read,
                        )
                        self.assertEqual(expected, result)
                        self.assertIn(message, diagnostic)
                        self.assertIn("Status konnte nicht gespeichert werden", diagnostic)

    def test_writable_status_preserves_readiness_and_resume(self):
        for failure, expected, state in (
            (ValueError("synthetic PBF error"), 1, "error"),
            (OsmIndexInterrupted("signal"), 130, "interrupted"),
        ):
            with self.subTest(state=state):
                result, diagnostic, index = self.run_failure(failure)
                self.assertEqual(expected, result)
                fields = index._write_status.call_args.kwargs
                self.assertEqual(state, fields["state"])
                self.assertTrue(fields["ready"])
                self.assertTrue(fields["resumable"])
                self.assertNotIn("Status konnte nicht gespeichert werden", diagnostic)

    def test_other_status_errors_are_not_silently_ignored(self):
        with self.assertRaises(PermissionError):
            self.run_failure(ValueError("synthetic PBF error"), PermissionError(errno.EACCES, "status path"))


if __name__ == "__main__":
    unittest.main()
