import errno
import unittest
from unittest.mock import Mock
from app.osm_download_space import write_download_failure_status


class FailureStatusTests(unittest.TestCase):
    def test_persisted_status_allows_existing_retry_policy(self):
        write = Mock()
        self.assertTrue(write_download_failure_status(write, state="retrying"))
        write.assert_called_once_with(state="retrying")

    def test_exhausted_status_storage_warns_and_disallows_retry(self):
        for number in {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}:
            with self.subTest(errno=number):
                write = Mock(side_effect=OSError(number, "private path"))
                with self.assertLogs("app.osm_download_space", "WARNING") as logs:
                    self.assertFalse(write_download_failure_status(write, state="retrying"))
                self.assertIn("Kein weiterer Downloadversuch", " ".join(logs.output))
                self.assertNotIn("private path", " ".join(logs.output))
                write.assert_called_once_with(state="retrying")

    def test_other_status_failure_is_not_suppressed(self):
        write = Mock(side_effect=PermissionError(errno.EACCES, "denied"))
        with self.assertRaises(PermissionError):
            write_download_failure_status(write, state="retrying")
