from __future__ import annotations

import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from app.local_system_status import local_capabilities


class LocalSystemStatusTests(unittest.TestCase):
    def test_real_runtime_clock_and_document_filesystem(self):
        with tempfile.TemporaryDirectory() as root:
            result = local_capabilities(root, documents_allowed=True)
            actual = shutil.disk_usage(root)
        self.assertEqual("available", result["storage_status"])
        self.assertEqual(actual.total, result["storage"].total)
        self.assertGreaterEqual(result["storage"].free, 0)
        self.assertGreaterEqual(result["storage"].used, 0)
        self.assertIsNotNone(datetime.fromisoformat(result["time"]).utcoffset())
        self.assertNotIn("root", result)

    def test_timezone_and_denied_storage_without_probe(self):
        zone = timezone(timedelta(hours=5, minutes=30), "Test zone")
        now = datetime(2026, 12, 12, 19, 30, tzinfo=zone)
        with patch("app.local_system_status.local_time", return_value=now), patch(
            "app.local_system_status.document_storage_usage", side_effect=AssertionError("denied probe")
        ):
            result = local_capabilities("ignored", documents_allowed=False)
        self.assertEqual("2026-12-12T19:30:00+05:30", result["time"])
        self.assertEqual("Test zone", result["timezone"])
        self.assertEqual("denied", result["storage_status"])
        self.assertIsNone(result["storage"])

    def test_missing_storage_does_not_create_directory_or_hide_clock(self):
        with tempfile.TemporaryDirectory() as root:
            missing = Path(root) / "absent"
            result = local_capabilities(missing, documents_allowed=True)
            self.assertFalse(missing.exists())
        self.assertEqual("unavailable", result["storage_status"])
        self.assertIsNone(result["storage"])
        self.assertIsNotNone(datetime.fromisoformat(result["time"]).utcoffset())


if __name__ == "__main__":
    unittest.main()
