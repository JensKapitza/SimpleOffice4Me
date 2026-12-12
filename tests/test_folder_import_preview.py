"""Preview a folder batch without storing, then import it with batch metadata."""
from __future__ import annotations

import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from werkzeug.datastructures import MultiDict

from app import app
from app.document_store import DocumentStore
from tests.http_api_fixture import PublicHttpTestCase


def folder_batch(paths, contents, *, folder_import="1", extra=None):
    data = MultiDict([("folder_import", folder_import),
                      ("relative_paths", json.dumps(paths))])
    for content, full in zip(contents, paths):
        data.add("files", (io.BytesIO(content), full.rsplit("/", 1)[-1]))
    for key, value in (extra or {}).items():
        data[key] = value
    return data


class FolderImportPreviewTests(PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        self.root = app.config["DOCUMENT_ROOT"]
        self.headers = self._csrf_headers(self.client, "/documents/")

    def stored_count(self):
        return len(DocumentStore(self.root).list_documents())

    def test_preview_describes_valid_batch_without_storing(self):
        before = self.stored_count()
        data = folder_batch(
            ["root/a.txt", "root/sub/b.txt"], [b"alpha", b"beta" * 100],
            extra={"source_modified_ms": json.dumps([1700000000000, None])},
        )
        response = self.client.post("/documents/upload/preview", data=data, headers=self.headers)
        self.assertEqual(200, response.status_code)
        payload = response.get_json()
        self.assertTrue(payload["ok"])
        self.assertEqual(2, payload["batch"]["count"])
        self.assertEqual(5 + 400, payload["batch"]["bytes"])
        first, second = payload["files"]
        self.assertEqual("a.txt", first["name"])
        self.assertEqual("root/a.txt", first["path"])
        self.assertEqual(hashlib.sha256(b"alpha").hexdigest()[:16], first["sha256"])
        self.assertEqual(1700000000000, first["modified_ms"])
        self.assertIsNone(second["modified_ms"])
        self.assertFalse(first["duplicate"])
        self.assertIn("tags", payload["defaults"])
        self.assertIn("state", payload["defaults"])
        self.assertEqual("private, no-store", response.headers["Cache-Control"])
        self.assertEqual(before, self.stored_count())

    def test_preview_read_failure_rejects_whole_batch_without_writes(self):
        class ReadFailure(io.BytesIO):
            def read(self, size=-1):
                if self.tell():
                    raise OSError("private diagnostic")
                return super().read(min(size, 1))

        class SeekFailure(io.BytesIO):
            def __init__(self):
                super().__init__()
                self.seek_count = 0

            def seek(self, *args):
                self.seek_count += 1
                if self.seek_count > 1:
                    raise ValueError("private diagnostic")
                return super().seek(*args)

        before = self.stored_count()
        for failure in (ReadFailure, SeekFailure):
            with self.subTest(failure=failure.__name__):
                # The multipart parser writes each upload and seeks to zero.
                # Fail only during the later preview, after a valid first file.
                with patch.object(app.request_class, "_get_file_stream",
                                  side_effect=[io.BytesIO(), failure()]):
                    response = self.client.post(
                        "/documents/upload/preview",
                        data=folder_batch(["root/ok.txt", "root/bad.txt"], [b"ok", b"broken"]),
                        headers=self.headers,
                    )
                self.assertEqual(503, response.status_code)
                payload = response.get_json()
                self.assertFalse(payload["ok"])
                self.assertNotIn("files", payload)
                self.assertIn("Datei 2", payload["error"])
                self.assertNotIn("private diagnostic", response.get_data(as_text=True))
                self.assertEqual(before, self.stored_count())

    def test_preview_matches_upload_validation_error(self):
        data = folder_batch(["root/ok.txt", "/absolute/evil.txt"], [b"a", b"b"])
        preview = self.client.post("/documents/upload/preview", data=data, headers=self.headers)
        self.assertEqual(400, preview.status_code)
        expected = preview.get_json()["error"]
        retry = folder_batch(["root/ok.txt", "/absolute/evil.txt"], [b"a", b"b"],
                             extra={"batch_upload": "1"})
        upload = self.client.post("/documents/upload", data=retry, headers=self.headers)
        self.assertEqual(400, upload.status_code)
        self.assertEqual(expected, upload.get_json()["error"])
        self.assertEqual(0, self.stored_count())

    def test_repeated_manifest_fields_reject_preview_and_upload_before_writes(self):
        values = {
            "relative_paths": ["root/a.txt"],
            "source_ids": ["a" * 64],
            "source_modified_ms": [123],
        }
        alternatives = {
            "relative_paths": ["other/a.txt"],
            "source_ids": ["b" * 64],
            "source_modified_ms": [456],
        }
        before = self.stored_count()
        for endpoint in ("/documents/upload/preview", "/documents/upload"):
            for field in values:
                for repeated in (values[field], alternatives[field]):
                    with self.subTest(endpoint=endpoint, field=field, repeated=repeated):
                        data = folder_batch(
                            ["root/a.txt"], [b"alpha"],
                            extra={**{key: json.dumps(value) for key, value in values.items()},
                                   "batch_upload": "1"},
                        )
                        data.add(field, json.dumps(repeated))
                        response = self.client.post(endpoint, data=data, headers=self.headers)
                        self.assertEqual(400, response.status_code)
                        payload = response.get_json()
                        self.assertFalse(payload["ok"])
                        self.assertIn("Mehrfach", payload["error"])
                        self.assertNotIn("files", payload)
                        self.assertEqual(before, self.stored_count())

    def test_resumable_upload_rejects_cross_batch_paths_before_inbox_writes(self):
        extra = {"import_id": "a" * 32, "batch_upload": "1"}
        first = self.client.post(
            "/documents/upload", data=folder_batch(["root/Reports/a.txt"], [b"alpha"], extra=extra),
            headers=self.headers,
        )
        self.assertEqual(200, first.status_code)
        before = self.stored_count()
        with patch("app.documents_routes_upload.begin_web_inbox_upload") as begin:
            conflict = self.client.post(
                "/documents/upload",
                data=folder_batch(["root/new.txt", "root/reports/b.txt"], [b"new", b"beta"], extra=extra),
                headers=self.headers,
            )
            begin.assert_not_called()
        self.assertEqual(409, conflict.status_code)
        self.assertEqual(0, conflict.get_json()["stored"])
        self.assertFalse(conflict.get_json()["retryable"])
        self.assertEqual(before, self.stored_count())
        replay = self.client.post(
            "/documents/upload", data=folder_batch(["root/Reports/a.txt"], [b"alpha"], extra=extra),
            headers=self.headers,
        )
        self.assertEqual(200, replay.status_code)
        self.assertEqual(before, self.stored_count())
        corrected = self.client.post(
            "/documents/upload", data=folder_batch(["root/NEW.txt"], [b"new"], extra=extra),
            headers=self.headers,
        )
        self.assertEqual(200, corrected.status_code)
        self.assertEqual(before + 1, self.stored_count())

    def test_unavailable_path_registry_stops_resumable_upload_before_writes(self):
        before = self.stored_count()
        with patch("app.documents_routes_upload.reserve_folder_batch_paths", side_effect=OSError("private")), \
                patch("app.documents_routes_upload.begin_web_inbox_upload") as begin:
            response = self.client.post(
                "/documents/upload",
                data=folder_batch(["root/a.txt"], [b"alpha"], extra={"import_id": "b" * 32}),
                headers=self.headers,
            )
            begin.assert_not_called()
        self.assertEqual(503, response.status_code)
        self.assertEqual(0, response.get_json()["stored"])
        self.assertTrue(response.get_json()["retryable"])
        self.assertNotIn("private", response.get_data(as_text=True))
        self.assertEqual(before, self.stored_count())

    def test_duplicate_detected_across_shared_library(self):
        content = b"shared bytes"
        upload = folder_batch(["root/mine.txt"], [content], extra={"batch_upload": "1"})
        response = self.client.post("/documents/upload", data=upload, headers=self.headers)
        self.assertEqual(200, response.status_code)
        preview = self.client.post(
            "/documents/upload/preview",
            data=folder_batch(["other/copy.txt"], [content]), headers=self.headers)
        self.assertTrue(preview.get_json()["files"][0]["duplicate"])
        member = app.test_client()
        self._register(self.client, "member")
        self._login(member, "member")
        foreign = member.post(
            "/documents/upload/preview",
            data=folder_batch(["other/copy.txt"], [content]),
            headers=self._csrf_headers(member, "/documents/"))
        self.assertEqual(200, foreign.status_code)
        self.assertTrue(foreign.get_json()["files"][0]["duplicate"])

    def test_preview_distinguishes_batch_duplicates_from_library_matches(self):
        content = b"shared bytes"
        response = self.client.post(
            "/documents/upload",
            data=folder_batch(["root/stored.txt"], [content], extra={"batch_upload": "1"}),
            headers=self.headers,
        )
        self.assertEqual(200, response.status_code)
        paths = ["root/a.txt", "root/b.txt", "root/sub/a.txt", "root/c.txt"]
        contents = [content, b"other", b"other", content]
        response = self.client.post(
            "/documents/upload/preview", data=folder_batch(paths, contents), headers=self.headers,
        )
        self.assertEqual(200, response.status_code)
        files = response.get_json()["files"]
        self.assertEqual([True, False, False, True], [entry["duplicate"] for entry in files])
        self.assertEqual([False, False, True, True], [entry["duplicate_in_batch"] for entry in files])
        self.assertEqual(1, self.stored_count())

    def test_preview_library_match_requires_the_indexed_byte_count(self):
        content = b"shared bytes"
        digest = hashlib.sha256(content).hexdigest()
        for size, expected in ((len(content), True), (len(content) + 1, False)):
            with self.subTest(size=size):
                with patch("app.documents_routes_upload._library_content_hashes",
                           return_value=({(digest, size)}, False)):
                    response = self.client.post(
                        "/documents/upload/preview",
                        data=folder_batch(["root/a.txt"], [content]), headers=self.headers,
                    )
                self.assertEqual(200, response.status_code)
                self.assertIs(expected, response.get_json()["files"][0]["duplicate"])
        self.assertEqual(0, self.stored_count())

    def test_preview_batch_duplicates_are_known_when_library_index_is_unavailable(self):
        paths = ["root/a.txt", "root/b.txt", "root/sub/a.txt", "root/c.txt"]
        contents = [b"", b"", b"x", b"y"]
        with patch("app.documents_routes_upload._library_content_hashes", return_value=(set(), True)):
            response = self.client.post(
                "/documents/upload/preview", data=folder_batch(paths, contents), headers=self.headers,
            )
        self.assertEqual(200, response.status_code)
        payload = response.get_json()
        self.assertTrue(payload["batch"]["duplicates_unknown"])
        self.assertEqual([None] * 4, [entry["duplicate"] for entry in payload["files"]])
        self.assertEqual(
            [False, True, False, False], [entry["duplicate_in_batch"] for entry in payload["files"]],
        )
        self.assertEqual(0, self.stored_count())

    def test_metadata_budget_is_unknown_without_blocking_batch_duplicates_or_upload(self):
        content = b"already stored"
        self.assertEqual(200, self.client.post(
            "/documents/upload",
            data=folder_batch(["root/stored.txt"], [content], extra={"batch_upload": "1"}),
            headers=self.headers,
        ).status_code)
        self.assertEqual(1, self.stored_count())
        paths = ["root/a.txt", "root/b.txt"]
        with patch("app.folder_import_preview_index.MAX_PREVIEW_TOTAL_METADATA_BYTES", 1):
            preview = self.client.post(
                "/documents/upload/preview", data=folder_batch(paths, [content, content]), headers=self.headers,
            )
            self.assertEqual(200, preview.status_code)
            result = preview.get_json()
            self.assertTrue(result["batch"]["duplicates_unknown"])
            self.assertEqual([None, None], [entry["duplicate"] for entry in result["files"]])
            self.assertEqual([False, True], [entry["duplicate_in_batch"] for entry in result["files"]])
            self.assertEqual(1, self.stored_count())
            imported = self.client.post(
                "/documents/upload",
                data=folder_batch(["root/new.txt"], [b"new document"], extra={"batch_upload": "1"}),
                headers=self.headers,
            )
            self.assertEqual(200, imported.status_code)
        self.assertEqual(2, self.stored_count())

    def test_preview_fresh_store_stays_uninitialized(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "fresh"
            with patch("app.documents_routes_upload._store", return_value=DocumentStore(root)):
                response = self.client.post(
                    "/documents/upload/preview",
                    data=folder_batch(["root/a.txt"], [b"alpha"]), headers=self.headers)
            self.assertEqual(200, response.status_code)
            self.assertIsNone(response.get_json()["files"][0]["duplicate"])
            self.assertTrue(response.get_json()["batch"]["duplicates_unknown"])
            self.assertFalse(root.exists())

    def test_preview_does_not_recover_pending_collection_deletion(self):
        with tempfile.TemporaryDirectory() as directory:
            store = DocumentStore(Path(directory) / "existing")
            store.initialize()
            manifest = store.control / "webdav-collection-trash" / "pending" / "manifest.json"
            manifest.parent.mkdir(parents=True)
            manifest.write_text('{"state":"pending"}', encoding="utf-8")
            before = manifest.read_bytes()
            with patch("app.documents_routes_upload._store", return_value=store):
                response = self.client.post(
                    "/documents/upload/preview",
                    data=folder_batch(["root/a.txt"], [b"alpha"]), headers=self.headers)
            self.assertEqual(200, response.status_code)
            self.assertFalse(response.get_json()["files"][0]["duplicate"])
            self.assertEqual(before, manifest.read_bytes())

    def test_import_applies_batch_overrides_without_changing_settings(self):
        data = folder_batch(["root/a.txt"], [b"alpha"],
                            extra={"batch_upload": "1", "preview_tags": "scan, 2026",
                                   "preview_state": "reviewed"})
        response = self.client.post("/documents/upload", data=data, headers=self.headers)
        self.assertEqual(200, response.status_code)
        stored = DocumentStore(self.root).list_documents()
        self.assertEqual(1, len(stored))
        self.assertEqual(["2026", "a", "scan"], stored[0]["tags"])
        self.assertEqual("reviewed", stored[0]["state"])
        fresh = self.client.post(
            "/documents/upload/preview", data=folder_batch(["root/b.txt"], [b"beta"]),
            headers=self.headers)
        self.assertEqual([], fresh.get_json()["defaults"]["tags"])
        self.assertEqual("new", fresh.get_json()["defaults"]["state"])

    def test_invalid_overrides_reject_batch_before_storage(self):
        for extra in ({"preview_tags": ",".join(f"t{i}" for i in range(11))},
                      {"preview_tags": "bad\x01tag"},
                      {"preview_tags": "x" * 41},
                      {"preview_state": "no/such state!"}):
            with self.subTest(extra=extra):
                data = folder_batch(["root/a.txt"], [b"alpha"],
                                    extra={"batch_upload": "1", **extra})
                response = self.client.post("/documents/upload", data=data, headers=self.headers)
                self.assertEqual(400, response.status_code)
        self.assertEqual(0, self.stored_count())

    def test_preview_rejects_flat_selection_and_anonymous_callers(self):
        flat = MultiDict([("folder_import", "0")])
        flat.add("files", (io.BytesIO(b"x"), "x.txt"))
        response = self.client.post("/documents/upload/preview", data=flat, headers=self.headers)
        self.assertEqual(400, response.status_code)
        anonymous = app.test_client()
        data = folder_batch(["root/a.txt"], [b"alpha"])
        denied = anonymous.post("/documents/upload/preview", data=data)
        self.assertIn(denied.status_code, (302, 401, 403))

    def test_preview_file_count_is_bounded(self):
        paths = [f"root/f{i}.txt" for i in range(1001)]
        data = folder_batch(paths, [b"x"] * 1001)
        response = self.client.post("/documents/upload/preview", data=data, headers=self.headers)
        self.assertEqual(400, response.status_code)
        self.assertIn("1000", response.get_json()["error"])


if __name__ == "__main__":
    unittest.main()
