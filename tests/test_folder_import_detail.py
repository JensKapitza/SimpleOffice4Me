"""Saved import provenance is display data, not a local filesystem locator."""
import unittest
from datetime import UTC, datetime

from app.folder_import_detail import folder_import_detail


class FolderImportDetailTests(unittest.TestCase):
    def projection(self, **overrides):
        return folder_import_detail({"attributes": {"folder_import_origin": {
            "source_file_name": "sample.txt", "source_file_path": "Inbox/sample.txt",
            "source_identity": "fixture-only", "folder_id": "unpublished",
            "import_id": "unpublished", **overrides,
        }}})

    def test_only_saved_relative_fields_and_valid_clock_values_are_projected(self):
        projected = self.projection(source_modified_ms=-1, imported_at="2026-12-06T21:00:00+01:00")
        self.assertEqual({
            "name": "sample.txt", "path": "Inbox/sample.txt",
            "modified_at": datetime(1969, 12, 31, 23, 59, 59, 999000, tzinfo=UTC),
            "imported_at": datetime(2026, 12, 6, 20, tzinfo=UTC),
        }, projected)
        self.assertIsNone(self.projection(source_modified_ms=True, imported_at="2026-12-06")["modified_at"])
        for value in ("0001-01-01T00:00:00+01:00", "9999-12-31T23:59:59-01:00",
                      "2026-12-04T10:00:00." + "1" * 70 + "+00:00"):
            with self.subTest(value=value):
                self.assertIsNone(self.projection(imported_at=value)["imported_at"])
        self.assertEqual(datetime.min.replace(tzinfo=UTC),
                         self.projection(imported_at="0001-01-01T00:00:00Z")["imported_at"])
        self.assertEqual(datetime.max.replace(tzinfo=UTC),
                         self.projection(imported_at="9999-12-31T23:59:59.999999Z")["imported_at"])

    def test_malformed_absolute_and_traversal_paths_are_not_projected(self):
        for path in ("/tmp/sample.txt", "C:/sample.txt", "../sample.txt", "bad//sample.txt", "mismatch.txt"):
            with self.subTest(path=path):
                self.assertIsNone(self.projection(source_file_path=path))

    def test_invalid_legacy_paths_do_not_reach_utf8_rendering(self):
        paths = (
            "Inbox/\ud800.txt", "Inbox/C:report.txt", "Inbox/NUL.txt",
            "Inbox/dir\u00a0/sample.txt", "Inbox/e\u0301.txt",
            "x" * 256 + "/sample.txt", "/".join(["x"] * 68 + ["sample.txt"]),
            "/".join(["é" * 100] * 22 + ["sample.txt"]),
        )
        for path in paths:
            with self.subTest(path=repr(path)):
                self.assertIsNone(self.projection(
                    source_file_path=path, source_file_name=path.rsplit("/", 1)[-1],
                ))
        path = "Inbox/Überblick & sample.txt"
        projected = self.projection(source_file_path=path, source_file_name=path.rsplit("/", 1)[-1])
        self.assertEqual(path, projected["path"])
        self.assertEqual(path.encode("utf-8"), projected["path"].encode("utf-8"))
