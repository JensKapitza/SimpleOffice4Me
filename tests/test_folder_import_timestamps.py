"""Client-reported modification times are optional, aligned and immutable on replay."""
from __future__ import annotations

import copy
import hashlib
import io
import json
import unittest
from unittest.mock import Mock

from app import folder_import_validation as validation
from app.folder_import_recovery import existing_matching_folder_import, folder_import_origin
from app.v2.contracts import OperationResult, StorageLocation, StoredObject


class FolderImportTimestampTests(unittest.TestCase):
    def test_manifest_accepts_optional_aligned_times_and_legacy_requests(self):
        decode = validation.decode_source_modified_manifest
        self.assertEqual(([None, None], None), decode(None, 2))
        self.assertEqual(([None, None], None), decode("", 2))
        values = [-62_135_596_800_000, -1, 0, None, 1_786_000_000_123, 253_402_300_799_999]
        self.assertEqual((values, None), decode(json.dumps(values), len(values)))
        values = [1_786_000_000_123] * 1000
        self.assertEqual((values, None), decode(json.dumps(values), len(values)))

    def test_manifest_rejects_invalid_values_before_import(self):
        decode = validation.decode_source_modified_manifest
        for value in ("[]", "{}", "null", "[true]", "[false]", "[1.0]", "[1e3]", '["123"]',
                      "[NaN]", "[Infinity]", "[[]]", "[253402300800000]", "[-62135596800001]",
                      "[" + "9" * 5000 + "]", "[" * 2000 + "]" * 2000,
                      " " * 32001, "\ud800", 1):
            with self.subTest(value=str(value)[:50]):
                decoded, error = decode(value, 1)
                self.assertIsNone(decoded)
                self.assertIsNotNone(error)

    def test_origin_does_not_invent_unknown_timestamp(self):
        origin = folder_import_origin("a" * 32, "root/a.txt")
        self.assertNotIn("source_modified_ms", origin)
        self.assertEqual(0, folder_import_origin(
            "a" * 32, "root/a.txt", source_modified_ms=0,
        )["source_modified_ms"])
        with self.assertRaises(ValueError):
            folder_import_origin("a" * 32, "root/a.txt", source_modified_ms=True)

    def test_replay_backfills_missing_time_once_and_preserves_known_value(self):
        token, path = "a" * 32, "root/a.txt"
        destination = f"imports/{token}/{path}"
        content = b"source bytes"
        metadata = {
            "document_id": "doc-id", "last_path": destination,
            "sha256": hashlib.sha256(content).hexdigest(), "size": len(content),
            "attributes": {"folder_import_origin": folder_import_origin(token, path)},
        }
        store, storage, logger = Mock(), Mock(), Mock()
        store.get_document.side_effect = lambda _: copy.deepcopy(metadata)

        def persist(reference, *, attributes, author):
            metadata["attributes"].update(copy.deepcopy(attributes))

        def copy_bytes(reference, target):
            target.write(content)
            self.assertEqual("doc-id", reference.value)
            return OperationResult.success(StoredObject(
                object_id=reference, version=hashlib.sha256(content).hexdigest(),
                size=len(content), location=StorageLocation(destination),
            ))

        store.update_metadata.side_effect = persist
        storage.copy_verified_to.side_effect = copy_bytes

        def replay(modified):
            return existing_matching_folder_import(
                store, storage, destination, path, token, "owner", "", io.BytesIO(content), logger,
                source_modified_ms=modified,
            )

        first = replay(0)
        self.assertEqual(0, first["attributes"]["folder_import_origin"]["source_modified_ms"])
        self.assertEqual(first, replay(None))
        self.assertEqual(first, replay(0))
        store.update_metadata.assert_called_once()
        self.assertIsNone(replay(1))
        self.assertEqual(0, metadata["attributes"]["folder_import_origin"]["source_modified_ms"])
        store.update_metadata.assert_called_once()


if __name__ == "__main__":
    unittest.main()
