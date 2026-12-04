"""Regression tests for the verified folder-import replay boundary."""
from __future__ import annotations

import copy
import hashlib
import io
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from app.folder_import_recovery import existing_matching_folder_import, folder_import_origin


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
        return SimpleNamespace(ok=True, value=SimpleNamespace(size=len(self.content)))

    def replay(self, data=None):
        stream = io.BytesIO(self.content if data is None else data)
        stream.seek(2)
        try:
            return existing_matching_folder_import(
                self.store, self.storage, self.destination, self.path, self.import_id,
                "owner", self.source_id, stream, self.logger,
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


if __name__ == "__main__":
    unittest.main()
