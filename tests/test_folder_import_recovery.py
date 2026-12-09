"""Regression tests for the verified folder-import replay boundary."""
from __future__ import annotations

import copy
import hashlib
import io
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from app.folder_import_recovery import (
    FolderImportProvenanceError, existing_matching_folder_import, folder_import_origin,
    persist_folder_import_origin,
)


class FolderImportRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.import_id = "a" * 32
        self.source_id = "b" * 64
        self.path = "root/example.txt"
        self.destination = f"imports/{self.import_id}/{self.path}"
        self.content = b"original bytes"
        self.expected = folder_import_origin(self.import_id, self.path, "owner", self.source_id)
        self.metadata = {
            "document_id": "doc-id", "last_path": self.destination,
            "size": len(self.content), "sha256": hashlib.sha256(self.content).hexdigest(),
            "attributes": {},
        }
        self.store = Mock()
        self.store.get_document.side_effect = lambda _: copy.deepcopy(self.metadata)
        self.store.update_metadata.side_effect = self.persist
        self.storage = Mock()
        self.storage.copy_verified_to.side_effect = self.copy_bytes
        self.logger = Mock()

    def persist(self, reference, *, attributes, author):
        self.assertEqual("doc-id", reference)
        self.assertEqual("owner", author)
        self.metadata["attributes"].update(copy.deepcopy(attributes))
        return copy.deepcopy(self.metadata)

    def copy_bytes(self, reference, output):
        self.assertEqual("doc-id", reference.value)
        output.write(self.content)
        return SimpleNamespace(ok=True, value=SimpleNamespace(
            size=len(self.content), object_id=reference,
            version=hashlib.sha256(self.content).hexdigest(),
            location=SimpleNamespace(relative_path=self.destination),
        ))

    def replay(self, data=None, *, source_modified_ms=None):
        stream = io.BytesIO(self.content if data is None else data)
        stream.seek(2)
        try:
            return existing_matching_folder_import(
                self.store, self.storage, self.destination, self.path, self.import_id,
                "owner", self.source_id, stream, self.logger,
                source_modified_ms=source_modified_ms,
            )
        finally:
            self.assertEqual(2, stream.tell())

    def test_size_mismatch_not_accepted_even_when_hash_matches(self):
        self.metadata["size"] += 1
        self.assertIsNone(self.replay())
        self.store.update_metadata.assert_not_called()

    def test_legacy_metadata_without_size_uses_verified_storage_size(self):
        del self.metadata["size"]
        result = self.replay()
        self.assertEqual(len(self.content), result["size"])
        self.assertEqual(self.expected, result["attributes"]["folder_import_origin"])
        self.assertNotIn("size", self.metadata)

    def test_verified_copy_size_mismatch_not_accepted(self):
        def inconsistent_copy(reference, output):
            copied = self.copy_bytes(reference, output)
            copied.value.size += 1
            return copied

        del self.metadata["size"]
        self.storage.copy_verified_to.side_effect = inconsistent_copy
        self.assertIsNone(self.replay())
        self.store.update_metadata.assert_not_called()

    def test_empty_file_with_legacy_metadata_is_accepted(self):
        self.content = b""
        self.metadata["sha256"] = hashlib.sha256(self.content).hexdigest()
        del self.metadata["size"]
        self.assertEqual(0, self.replay()["size"])

    def test_content_mismatch_not_accepted(self):
        self.assertIsNone(self.replay(b"changed bytes"))
        self.store.update_metadata.assert_not_called()

    def test_missing_origin_is_persisted_and_returned(self):
        result = self.replay()
        self.assertEqual(self.expected, result["attributes"]["folder_import_origin"])
        self.store.update_metadata.assert_called_once()

    def test_already_verified_origin_is_not_rewritten(self):
        origin = {**self.expected, "future_metadata": "keep"}
        self.metadata["attributes"]["folder_import_origin"] = origin
        result = self.replay()
        self.assertEqual(origin, result["attributes"]["folder_import_origin"])
        self.store.update_metadata.assert_not_called()

    def test_failed_provenance_write_is_retryable_not_success(self):
        self.store.update_metadata.side_effect = OSError("synthetic write failure")
        with self.assertRaises(OSError):
            self.replay()
        self.assertNotIn("folder_import_origin", self.metadata["attributes"])
        self.store.update_metadata.side_effect = self.persist
        self.assertEqual(self.expected, self.replay()["attributes"]["folder_import_origin"])

    def test_nonpersisting_write_is_not_success(self):
        self.store.update_metadata.side_effect = lambda *args, **kwargs: {
            **self.metadata, "attributes": {"folder_import_origin": self.expected},
        }
        with self.assertRaises(OSError):
            self.replay()

    def test_invalid_attribute_container_aborts_replay_without_writing(self):
        for value in (None, False, [], "invalid", 0):
            with self.subTest(value=value):
                self.metadata["attributes"] = copy.deepcopy(value)
                before = copy.deepcopy(self.metadata)
                with self.assertRaises(FolderImportProvenanceError):
                    self.replay()
                self.assertEqual(before, self.metadata)
                self.store.update_metadata.assert_not_called()

    def test_invalid_attribute_container_aborts_new_provenance_without_writing(self):
        for value in (None, False, [], "invalid", 0):
            with self.subTest(value=value):
                self.metadata["attributes"] = copy.deepcopy(value)
                before = copy.deepcopy(self.metadata)
                with self.assertRaises(FolderImportProvenanceError):
                    persist_folder_import_origin(
                        self.store, self.metadata, self.expected, "owner", self.logger,
                    )
                self.assertEqual(before, self.metadata)
                self.store.update_metadata.assert_not_called()

    def test_incompatible_origin_is_not_replaced(self):
        self.metadata["attributes"]["folder_import_origin"] = {
            **self.expected, "source_identity": "c" * 64,
        }
        self.assertIsNone(self.replay())
        self.store.update_metadata.assert_not_called()

    def test_malformed_origin_is_not_replaced(self):
        self.metadata["attributes"]["folder_import_origin"] = "invalid"
        self.assertIsNone(self.replay())
        self.store.update_metadata.assert_not_called()


    def test_source_file_provenance_is_backfilled_without_losing_metadata(self):
        self.metadata["first_seen_at"] = "2026-12-04T10:00:00+00:00"
        legacy = {key: value for key, value in self.expected.items()
                  if key not in {"source_file_path", "source_file_name"}}
        legacy["future_metadata"] = "keep"
        self.metadata["attributes"]["folder_import_origin"] = legacy
        origin = self.replay()["attributes"]["folder_import_origin"]
        self.assertEqual("root/example.txt", origin["source_file_path"])
        self.assertEqual("example.txt", origin["source_file_name"])
        self.assertEqual("2026-12-04T10:00:00+00:00", origin["imported_at"])
        self.assertEqual("keep", origin["future_metadata"])
        self.store.update_metadata.assert_called_once()
        self.metadata["first_seen_at"] = "2026-12-04T11:00:00+00:00"
        self.assertEqual(origin, self.replay()["attributes"]["folder_import_origin"])
        self.store.update_metadata.assert_called_once()

    def test_root_level_file_preserves_origin_without_creating_folder_identity(self):
        self.path = "loose.txt"
        self.destination = f"imports/{self.import_id}/{self.path}"
        self.metadata["last_path"] = self.destination
        self.metadata["first_seen_at"] = "2026-12-04T10:00:00+00:00"
        origin = self.replay()["attributes"]["folder_import_origin"]
        self.assertEqual("loose.txt", origin["source_file_path"])
        self.assertEqual("loose.txt", origin["source_file_name"])
        self.assertEqual("", origin["source_path"])
        self.assertEqual("", origin["folder_id"])
        self.assertEqual(self.source_id, origin["source_identity"])
        self.assertEqual("2026-12-04T10:00:00+00:00", origin["imported_at"])

    def test_conflicting_file_provenance_is_not_overwritten(self):
        for key, value in (("source_file_path", "root/other.txt"),
                           ("source_file_name", "other.txt")):
            with self.subTest(key=key):
                self.metadata["attributes"]["folder_import_origin"] = {
                    **self.expected, key: value,
                }
                self.assertIsNone(self.replay())
                self.store.update_metadata.assert_not_called()

    def test_conflicting_derived_folder_provenance_is_not_overwritten(self):
        for key, value in (("folder_id", "c" * 32), ("source_name", "other"),
                           ("folder_id", None)):
            with self.subTest(key=key, value=value):
                origin = {**self.expected, key: value, "future_metadata": "keep"}
                self.metadata["attributes"]["folder_import_origin"] = copy.deepcopy(origin)
                self.assertIsNone(self.replay())
                self.assertEqual(origin, self.metadata["attributes"]["folder_import_origin"])
                self.store.update_metadata.assert_not_called()

    def test_missing_derived_folder_provenance_is_backfilled_once(self):
        legacy = {key: value for key, value in self.expected.items()
                  if key not in {"folder_id", "source_name"}}
        legacy["future_metadata"] = "keep"
        self.metadata["attributes"]["folder_import_origin"] = legacy
        expected = {**self.expected, "future_metadata": "keep"}
        self.assertEqual(expected, self.replay()["attributes"]["folder_import_origin"])
        self.assertEqual(expected, self.replay()["attributes"]["folder_import_origin"])
        self.store.update_metadata.assert_called_once()

    def test_malformed_stored_modification_time_is_not_acknowledged(self):
        for value in (False, 0.0, "0", [], 253_402_300_800_000, -62_135_596_800_001):
            for reported in (None, 0):
                with self.subTest(value=value, reported=reported):
                    origin = {**self.expected, "source_modified_ms": value}
                    self.metadata["attributes"]["folder_import_origin"] = copy.deepcopy(origin)
                    self.assertIsNone(self.replay(source_modified_ms=reported))
                    self.assertEqual(origin, self.metadata["attributes"]["folder_import_origin"])
                    self.store.update_metadata.assert_not_called()

    def test_explicit_unknown_modification_time_can_be_backfilled(self):
        origin = {**self.expected, "source_modified_ms": None, "future_metadata": "keep"}
        self.metadata["attributes"]["folder_import_origin"] = copy.deepcopy(origin)
        self.assertEqual(origin, self.replay()["attributes"]["folder_import_origin"])
        self.store.update_metadata.assert_not_called()
        expected = {**origin, "source_modified_ms": 0}
        self.assertEqual(expected, self.replay(source_modified_ms=0)["attributes"]["folder_import_origin"])
        self.assertEqual(expected, self.replay()["attributes"]["folder_import_origin"])
        self.assertEqual(expected, self.replay(source_modified_ms=0)["attributes"]["folder_import_origin"])
        self.assertIsNone(self.replay(source_modified_ms=1))
        self.assertEqual(expected, self.metadata["attributes"]["folder_import_origin"])
        self.store.update_metadata.assert_called_once()

    def test_unknown_import_time_is_not_invented(self):
        for value in (
            None, "not-a-date", "2026-12-04T10:00:00",
            "0001-01-01T00:00:00+01:00", "9999-12-31T23:59:59-01:00",
            "2026-12-04T10:00:00." + "1" * 70 + "+00:00",
        ):
            with self.subTest(value=value):
                self.metadata["first_seen_at"] = value
                self.metadata["attributes"] = {}
                origin = self.replay()["attributes"]["folder_import_origin"]
                self.assertNotIn("imported_at", origin)

    def test_valid_import_clock_preserved_without_replacing_with_retry_time(self):
        for value in ("0001-01-01T00:00:00Z", "9999-12-31T23:59:59.999999Z",
                      "2026-12-04T11:00:00+01:00"):
            with self.subTest(value=value):
                self.setUp()
                self.metadata["first_seen_at"] = value
                first = self.replay()["attributes"]["folder_import_origin"]
                self.assertEqual(value, first["imported_at"])
                self.metadata["first_seen_at"] = "2026-12-05T00:00:00Z"
                self.assertEqual(first, self.replay()["attributes"]["folder_import_origin"])
                self.store.update_metadata.assert_called_once()

    def test_invalid_legacy_import_clock_is_not_rewritten(self):
        self.metadata["first_seen_at"] = "2026-12-05T00:00:00Z"
        origin = {**self.expected, "imported_at": "0001-01-01T00:00:00+01:00",
                  "future_metadata": "keep"}
        self.metadata["attributes"]["folder_import_origin"] = copy.deepcopy(origin)
        self.assertEqual(origin, self.replay()["attributes"]["folder_import_origin"])
        self.store.update_metadata.assert_not_called()


if __name__ == "__main__":
    unittest.main()
