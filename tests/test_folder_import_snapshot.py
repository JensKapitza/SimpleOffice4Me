"""Reject stale catalog snapshots when confirming folder import provenance."""
from __future__ import annotations

import copy
import hashlib
import io
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from app.folder_import_recovery import (
    FolderImportProvenanceError,
    confirm_new_folder_import,
    existing_matching_folder_import,
    folder_import_origin,
    persist_folder_import_origin,
)


class FolderImportSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.import_id = "a" * 32
        self.source = "root/example.txt"
        self.destination = f"imports/{self.import_id}/{self.source}"
        self.content = b"original bytes"
        self.origin = folder_import_origin(self.import_id, self.source)
        self.metadata = {
            "document_id": "doc-id", "last_path": self.destination,
            "sha256": hashlib.sha256(self.content).hexdigest(),
            "size": len(self.content), "attributes": {},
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

    def copy_bytes(self, reference, target):
        self.assertEqual("doc-id", reference.value)
        target.write(self.content)
        return SimpleNamespace(ok=True, value=SimpleNamespace(
            size=len(self.content), object_id=reference,
            version=hashlib.sha256(self.content).hexdigest(),
            location=SimpleNamespace(relative_path=self.destination),
        ))

    def replay(self):
        stream = io.BytesIO(self.content)
        stream.seek(2)
        try:
            return existing_matching_folder_import(
                self.store, self.storage, self.destination, self.source,
                self.import_id, "owner", "", stream, self.logger,
            )
        finally:
            self.assertEqual(2, stream.tell())

    def test_incoming_stream_failures_are_retryable_without_provenance_write(self):
        for failure in ("tell", "seek", "read", "restore", "closed"):
            with self.subTest(failure=failure):
                self.logger.reset_mock()
                raw = io.BytesIO(self.content)
                raw.seek(2)
                stream = Mock(wraps=raw)
                if failure == "restore":
                    def seek(position):
                        if position == 2:
                            raise OSError("private synthetic path")
                        return raw.seek(position)
                    stream.seek.side_effect = seek
                elif failure == "closed":
                    raw.close()
                elif failure == "read":
                    stream.read.side_effect = [raw.read(1), OSError("private synthetic path")]
                    raw.seek(2)
                else:
                    getattr(stream, failure).side_effect = OSError("private synthetic path")
                with self.assertRaises(FolderImportProvenanceError):
                    existing_matching_folder_import(
                        self.store, self.storage, self.destination, self.source,
                        self.import_id, "owner", "", stream, self.logger,
                    )
                self.store.update_metadata.assert_not_called()
                self.logger.warning.assert_called_once()
                self.assertNotIn("private synthetic path", str(self.logger.warning.call_args))
                if failure == "read":
                    self.assertEqual(2, raw.tell())

    def test_different_bytes_are_still_a_conflict_and_position_is_restored(self):
        stream = io.BytesIO(b"different bytes")
        stream.seek(2)
        self.assertIsNone(existing_matching_folder_import(
            self.store, self.storage, self.destination, self.source,
            self.import_id, "owner", "", stream, self.logger,
        ))
        self.assertEqual(2, stream.tell())
        self.store.update_metadata.assert_not_called()
        self.logger.warning.assert_not_called()

    def test_verified_copy_must_describe_the_same_object_version_and_location(self):
        for key, value in (
            ("object_id", SimpleNamespace(value="other-doc")),
            ("version", "0" * 64),
            ("location", SimpleNamespace(relative_path="other.txt")),
        ):
            with self.subTest(key=key):
                def mismatched_copy(reference, target):
                    result = self.copy_bytes(reference, target)
                    setattr(result.value, key, value)
                    return result

                self.storage.copy_verified_to.side_effect = mismatched_copy
                self.assertIsNone(self.replay())
                self.store.update_metadata.assert_not_called()

    def test_change_during_verified_copy_prevents_success_and_provenance_write(self):
        before = copy.deepcopy(self.metadata)
        before["attributes"]["folder_import_origin"] = self.origin
        for key, value in (("document_id", "other-doc"), ("last_path", "moved.txt"),
                           ("sha256", "0" * 64), ("size", 1)):
            with self.subTest(key=key):
                self.metadata = copy.deepcopy(before)

                def changed_copy(reference, target):
                    result = self.copy_bytes(reference, target)
                    self.metadata[key] = value
                    return result

                self.storage.copy_verified_to.side_effect = changed_copy
                with self.assertRaises(FolderImportProvenanceError):
                    self.replay()
                self.store.update_metadata.assert_not_called()

    def test_unrelated_metadata_change_during_copy_is_preserved(self):
        self.metadata["attributes"]["folder_import_origin"] = self.origin

        def changed_copy(reference, target):
            result = self.copy_bytes(reference, target)
            self.metadata["tags"] = ["updated"]
            return result

        self.storage.copy_verified_to.side_effect = changed_copy
        self.assertEqual(["updated"], self.replay()["tags"])
        self.store.update_metadata.assert_not_called()

    def test_provenance_readback_must_still_match_original_document(self):
        before = copy.deepcopy(self.metadata)
        for key, value in (("document_id", "other-doc"), ("last_path", "moved.txt"),
                           ("sha256", "0" * 64), ("size", 1)):
            with self.subTest(key=key):
                self.metadata = copy.deepcopy(before)

                def changed_persist(*args, **kwargs):
                    self.persist(*args, **kwargs)
                    self.metadata[key] = value

                self.store.update_metadata.side_effect = changed_persist
                with self.assertRaises(FolderImportProvenanceError):
                    persist_folder_import_origin(
                        self.store, copy.deepcopy(before), self.origin, "owner", self.logger,
                    )
                self.assertEqual(value, self.metadata[key])


    def test_backfill_readback_must_preserve_existing_optional_origin_fields(self):
        for field, value in (("source_modified_ms", 0), ("legacy_note", {"history": ["old"]})):
            for change in ("drop", "replace"):
                with self.subTest(field=field, change=change):
                    before = {**self.origin, field: value}
                    del before["source_file_name"]
                    self.metadata["attributes"]["folder_import_origin"] = copy.deepcopy(before)

                    def incomplete_persist(*args, **kwargs):
                        self.persist(*args, **kwargs)
                        persisted = self.metadata["attributes"]["folder_import_origin"]
                        if change == "drop":
                            del persisted[field]
                        else:
                            persisted[field] = 1 if field == "source_modified_ms" else {"history": []}

                    self.store.update_metadata.side_effect = incomplete_persist
                    with self.assertRaises(FolderImportProvenanceError):
                        persist_folder_import_origin(
                            self.store, copy.deepcopy(self.metadata), self.origin, "owner", self.logger,
                        )

    def test_backfill_detects_missing_null_and_equal_but_differently_typed_values(self):
        for value, actual in ((None, None), ({"flags": [0]}, {"flags": [False]}), (1, 1.0)):
            with self.subTest(value=value, actual=actual):
                origin = {**self.origin, "legacy": value}
                del origin["source_file_name"]
                self.metadata["attributes"]["folder_import_origin"] = copy.deepcopy(origin)

                def changed_persist(*args, **kwargs):
                    self.persist(*args, **kwargs)
                    loaded = self.metadata["attributes"]["folder_import_origin"]
                    if actual is None:
                        del loaded["legacy"]
                    else:
                        loaded["legacy"] = actual

                self.store.update_metadata.side_effect = changed_persist
                with self.assertRaises(FolderImportProvenanceError):
                    persist_folder_import_origin(self.store, copy.deepcopy(self.metadata), self.origin,
                                                 "owner", self.logger)

    def test_backfill_snapshot_is_not_changed_by_mutation_inside_the_writer(self):
        origin = {**self.origin, "legacy": {"kept": [0]}}
        del origin["source_file_name"]
        self.metadata["attributes"]["folder_import_origin"] = copy.deepcopy(origin)

        def changed_persist(*args, **kwargs):
            kwargs["attributes"]["folder_import_origin"]["legacy"]["kept"][0] = 9
            self.persist(*args, **kwargs)

        self.store.update_metadata.side_effect = changed_persist
        with self.assertRaises(FolderImportProvenanceError):
            persist_folder_import_origin(self.store, copy.deepcopy(self.metadata), self.origin,
                                         "owner", self.logger)

    def test_backfill_preserves_known_time_and_legacy_fields(self):
        before = {**self.origin, "source_modified_ms": 0,
                  "legacy_note": {"history": ["old"], "flags": [False, 0, 0.0]}, "legacy_null": None}
        del before["source_file_name"]
        self.metadata["attributes"]["folder_import_origin"] = copy.deepcopy(before)
        result = persist_folder_import_origin(
            self.store, copy.deepcopy(self.metadata), self.origin, "owner", self.logger,
        )
        self.assertEqual({**before, "source_file_name": self.origin["source_file_name"]},
                         result["attributes"]["folder_import_origin"])
        self.assertEqual(result, persist_folder_import_origin(
            self.store, copy.deepcopy(result), self.origin, "owner", self.logger,
        ))
        self.store.update_metadata.assert_called_once()

    def test_legacy_replay_rejects_new_inconsistent_size(self):
        del self.metadata["size"]

        def changed_persist(*args, **kwargs):
            self.persist(*args, **kwargs)
            self.metadata["size"] = 1

        self.store.update_metadata.side_effect = changed_persist
        with self.assertRaises(FolderImportProvenanceError):
            self.replay()

    def test_legacy_replay_accepts_missing_size_and_preserves_provenance(self):
        del self.metadata["size"]
        result = self.replay()
        self.assertEqual(len(self.content), result["size"])
        self.assertEqual(self.origin, result["attributes"]["folder_import_origin"])
        self.assertNotIn("size", self.metadata)
        self.store.update_metadata.assert_called_once()
        self.assertEqual(result, self.replay())
        self.store.update_metadata.assert_called_once()

    def test_missing_catalog_after_copy_is_retryable(self):
        before = copy.deepcopy(self.metadata)
        self.store.get_document.side_effect = [before, ValueError("missing document")]
        with self.assertRaises(FolderImportProvenanceError):
            self.replay()
        self.store.update_metadata.assert_not_called()


    def test_new_import_checks_storage_result_before_writing_origin(self):
        stored = SimpleNamespace(
            object_id=SimpleNamespace(value="doc-id"),
            location=SimpleNamespace(relative_path=self.destination),
            version=self.metadata["sha256"], size=len(self.content),
        )
        for key, value in (("document_id", "other-doc"), ("last_path", "moved.txt"),
                           ("sha256", "0" * 64), ("size", 1)):
            with self.subTest(key=key):
                with self.assertRaises(FolderImportProvenanceError):
                    confirm_new_folder_import(
                        self.store, {**self.metadata, key: value}, stored,
                        self.destination, self.origin, "owner", self.logger,
                    )
        stored.location.relative_path = "different.txt"
        with self.assertRaises(FolderImportProvenanceError):
            confirm_new_folder_import(
                self.store, self.metadata, stored, self.destination,
                self.origin, "owner", self.logger,
            )
        self.store.update_metadata.assert_not_called()

    def test_new_import_rejects_equal_but_invalid_hashes_and_sizes(self):
        stored = SimpleNamespace(
            object_id=SimpleNamespace(value="doc-id"),
            location=SimpleNamespace(relative_path=self.destination),
            version=self.metadata["sha256"], size=len(self.content),
        )
        for digest in ("", "folder-version", "g" * 64, "A" * 64, None):
            with self.subTest(digest=digest):
                stored.version = digest
                with self.assertRaises(FolderImportProvenanceError):
                    confirm_new_folder_import(
                        self.store, {**self.metadata, "sha256": digest}, stored,
                        self.destination, self.origin, "owner", self.logger,
                    )
        stored.version = self.metadata["sha256"]
        for size in (True, 1.0, -1):
            with self.subTest(size=size):
                stored.size = size
                with self.assertRaises(FolderImportProvenanceError):
                    confirm_new_folder_import(
                        self.store, {**self.metadata, "size": size}, stored,
                        self.destination, self.origin, "owner", self.logger,
                    )
        stored.size = 1
        for size in (True, 1.0):
            with self.subTest(catalog_size=size):
                with self.assertRaises(FolderImportProvenanceError):
                    confirm_new_folder_import(
                        self.store, {**self.metadata, "size": size}, stored,
                        self.destination, self.origin, "owner", self.logger,
                    )
        self.store.update_metadata.assert_not_called()

    def test_new_import_rechecks_size_after_origin_write(self):
        stored = SimpleNamespace(
            object_id=SimpleNamespace(value="doc-id"),
            location=SimpleNamespace(relative_path=self.destination),
            version=self.metadata["sha256"], size=len(self.content),
        )
        del self.metadata["size"]

        def changed_persist(*args, **kwargs):
            self.persist(*args, **kwargs)
            self.metadata["size"] = 1

        self.store.update_metadata.side_effect = changed_persist
        with self.assertRaises(FolderImportProvenanceError):
            confirm_new_folder_import(
                self.store, copy.deepcopy(self.metadata), stored, self.destination,
                self.origin, "owner", self.logger,
            )

    def test_new_import_accepts_matching_legacy_metadata(self):
        stored = SimpleNamespace(
            object_id=SimpleNamespace(value="doc-id"),
            location=SimpleNamespace(relative_path=self.destination),
            version=self.metadata["sha256"], size=len(self.content),
        )
        del self.metadata["size"]
        result = confirm_new_folder_import(
            self.store, copy.deepcopy(self.metadata), stored, self.destination,
            self.origin, "owner", self.logger,
        )
        self.assertEqual(self.origin, result["attributes"]["folder_import_origin"])
        self.assertNotIn("size", result)


    def test_replay_rejects_non_integer_catalog_or_copy_sizes(self):
        for content, invalid in ((b"x", True), (b"x", 1.0), (b"", False), (b"", 0.0)):
            for source in ("catalog", "copy"):
                with self.subTest(content=content, invalid=invalid, source=source):
                    self.setUp()
                    self.content = content
                    self.metadata["sha256"] = hashlib.sha256(content).hexdigest()
                    self.metadata["size"] = invalid if source == "catalog" else len(content)

                    def copy_with_size(reference, target):
                        result = self.copy_bytes(reference, target)
                        if source == "copy":
                            result.value.size = invalid
                        return result

                    self.storage.copy_verified_to.side_effect = copy_with_size
                    self.assertIsNone(self.replay())
                    self.store.update_metadata.assert_not_called()

    def test_replay_rejects_non_integer_size_at_both_readbacks(self):
        for legacy in (False, True):
            for stage in ("after_copy", "after_write"):
                with self.subTest(legacy=legacy, stage=stage):
                    self.setUp()
                    self.content = b"x"
                    self.metadata["sha256"] = hashlib.sha256(self.content).hexdigest()
                    self.metadata["size"] = 1
                    if legacy:
                        del self.metadata["size"]

                    def changed_copy(reference, target):
                        result = self.copy_bytes(reference, target)
                        if stage == "after_copy":
                            self.metadata["size"] = True
                        return result

                    def changed_persist(*args, **kwargs):
                        self.persist(*args, **kwargs)
                        self.metadata["size"] = 1.0

                    self.storage.copy_verified_to.side_effect = changed_copy
                    self.store.update_metadata.side_effect = changed_persist
                    with self.assertRaises(FolderImportProvenanceError):
                        self.replay()
                    if stage == "after_copy":
                        self.store.update_metadata.assert_not_called()

    def test_replay_accepts_valid_empty_and_one_byte_files(self):
        for content in (b"", b"x"):
            for legacy in (False, True):
                with self.subTest(content=content, legacy=legacy):
                    self.setUp()
                    self.content = content
                    self.metadata["sha256"] = hashlib.sha256(content).hexdigest()
                    self.metadata["size"] = len(content)
                    if legacy:
                        del self.metadata["size"]
                    result = self.replay()
                    self.assertEqual(len(content), result["size"])
                    self.assertEqual(self.origin, result["attributes"]["folder_import_origin"])
                    self.store.update_metadata.assert_called_once()
                    self.assertEqual(result, self.replay())
                    self.store.update_metadata.assert_called_once()


if __name__ == "__main__":
    unittest.main()
