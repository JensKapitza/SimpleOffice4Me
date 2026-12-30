"""Integration regression tests for Android multipart folder imports."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import app
from app.db import ensure_auth_database, get_db
from app.document_store import DocumentStore
from app.password_security import hash_password
from app.v3_inbox import InboxStore


class AndroidFolderImportBatchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.saved = {key: app.config.get(key) for key in
                      ("DATABASE", "DOCUMENT_ROOT", "TESTING", "TEST_CSRF_PROTECTION")}
        app.config.update(TESTING=True, TEST_CSRF_PROTECTION=False,
                          DATABASE=str(root / "users.sqlite"),
                          DOCUMENT_ROOT=str(root / "documents"))
        with app.app_context():
            ensure_auth_database()
        self.client = app.test_client()
        credentials = {"username": "android-batch-tester", "password": "test-password-long"}
        self.client.post("/auth/register", data=credentials)
        self.client.post("/auth/login", data=credentials)
        self.root = root / "documents"

    def tearDown(self):
        app.config.update(self.saved)
        self.temp.cleanup()

    def upload(self, import_id, paths, source_ids=None, contents=None, source_modified_ms=None):
        data = {"folder_import": "1", "import_id": import_id,
                "relative_paths": json.dumps(paths),
                "files": [(io.BytesIO((contents or {}).get(path, path.encode())),
                           path.rsplit("/", 1)[-1]) for path in paths]}
        if source_ids is not None:
            data["source_ids"] = json.dumps(source_ids)
        if source_modified_ms is not None:
            data["source_modified_ms"] = json.dumps(source_modified_ms)
        return self.client.post("/documents/upload", data=data)

    def test_missing_batch_settings_write_leaves_the_storage_untouched(self):
        token = "7" * 32
        filename = "settings-retry-fixture.txt"
        with patch("app.documents_routes_upload.bind_folder_batch_settings", side_effect=OSError("test failure")):
            failed = self.upload(token, [filename])
        self.assertEqual(503, failed.status_code)
        self.assertTrue(failed.get_json()["retryable"])
        self.assertEqual(0, failed.get_json()["stored"])
        self.assertFalse(list(self.root.rglob(filename)))

        resumed = self.upload(token, [filename])
        self.assertEqual(200, resumed.status_code)
        self.assertEqual(1, len(list(self.root.rglob(filename))))

    def test_import_metadata_is_separate_for_accounts_using_same_client_id(self):
        token = "9" * 32

        def send(client, filename, tag, status):
            return client.post("/documents/upload", data={
                "folder_import": "1", "import_id": token, "relative_paths": json.dumps([filename]),
                "preview_tags": tag, "preview_state": status,
                "files": [(io.BytesIO(filename.encode()), filename)],
            })

        first = send(self.client, "first.txt", "first-tag", "reviewed")
        self.assertEqual(200, first.status_code)
        other = app.test_client()
        credentials = {"username": "different-uploader", "password": "test-password-long"}
        with app.app_context():
            db = get_db()
            db.execute("INSERT INTO user(username,password,is_admin) VALUES (?,?,0)",
                       (credentials["username"], hash_password(credentials["password"])))
            db.commit()
        self.assertIn(other.post("/auth/login", data=credentials).status_code, {302, 303})
        second = send(other, "second.txt", "second-tag", "new")
        self.assertEqual(200, second.status_code, second.get_data(as_text=True))
        self.assertNotIn("retained_metadata", second.get_json())
        received = send(self.client, "continued.txt", "changed-tag", "new")
        self.assertTrue(received.get_json()["retained_metadata"])
        store = DocumentStore(self.root)
        results = {Path(item["last_path"]).name: item for item in store.list_documents()}
        self.assertIn("first-tag", results["first.txt"]["tags"])
        self.assertIn("first-tag", results["continued.txt"]["tags"])
        self.assertNotIn("changed-tag", results["continued.txt"]["tags"])
        self.assertEqual("reviewed", results["continued.txt"]["state"])
        self.assertIn("second-tag", results["second.txt"]["tags"])
        self.assertNotIn("first-tag", results["second.txt"]["tags"])
        self.assertEqual("new", results["second.txt"]["state"])

    def test_multiple_batches_share_one_import_directory(self):
        token = "a" * 32
        first = self.upload(token, ["root/first.txt"])
        second = self.upload(token, ["root/nested/second.txt"])
        self.assertEqual(200, first.status_code, first.get_data(as_text=True))
        self.assertEqual(200, second.status_code, second.get_data(as_text=True))
        self.assertEqual({"ok": True, "stored": 1}, first.get_json())
        first_paths = list(self.root.rglob("first.txt"))
        second_paths = list(self.root.rglob("second.txt"))
        self.assertEqual(1, len(first_paths))
        self.assertEqual(1, len(second_paths))
        self.assertEqual(first_paths[0].parents[1], second_paths[0].parents[2])

    def test_more_than_one_thousand_files_import_across_http_batches(self):
        token = "d" * 32
        expected = 1201
        stored = 0
        for start in range(0, expected, 100):
            paths = [f"root/nested/file-{index:04d}.txt"
                     for index in range(start, min(start + 100, expected))]
            response = self.upload(token, paths)
            self.assertEqual(200, response.status_code, response.get_data(as_text=True))
            payload = response.get_json()
            self.assertEqual({"ok": True, "stored": len(paths)}, payload)
            stored += payload["stored"]

        self.assertEqual(expected, stored)
        imported_files = list(self.root.rglob("file-*.txt"))
        self.assertEqual(expected, len(imported_files))
        self.assertEqual(expected, len({path.relative_to(self.root) for path in imported_files}))

    def test_replayed_matching_path_is_idempotently_accepted(self):
        token = "b" * 32
        self.assertEqual(200, self.upload(token, ["root/same.txt"]).status_code)
        response = self.upload(token, ["root/same.txt"])
        self.assertEqual(200, response.status_code)
        self.assertEqual({"ok": True, "stored": 1}, response.get_json())
        self.assertEqual(1, len(list(self.root.rglob("same.txt"))))

    def test_replayed_path_with_different_content_is_rejected_without_overwrite(self):
        token = "f" * 32
        self.assertEqual(200, self.upload(token, ["root/same.txt"]).status_code)
        response = self.upload(
            token, ["root/same.txt"], contents={"root/same.txt": b"changed"}
        )
        self.assertEqual(409, response.status_code)
        self.assertFalse(response.get_json()["retryable"])
        self.assertEqual(b"root/same.txt", next(self.root.rglob("same.txt")).read_bytes())

    def test_replayed_path_with_different_source_identity_is_rejected(self):
        token = "e" * 32
        self.assertEqual(
            200, self.upload(token, ["root/same.txt"], ["a" * 64]).status_code
        )
        response = self.upload(token, ["root/same.txt"], ["b" * 64])
        self.assertEqual(409, response.status_code)
        self.assertFalse(response.get_json()["retryable"])

    def test_partially_saved_batch_resumes_without_duplicate_files(self):
        import app.documents_routes_upload as upload_routes

        original_begin = upload_routes.begin_web_inbox_upload
        fail_once = {"second.txt"}

        def begin_once(config, item, actor, source_key):
            if item.filename in fail_once:
                fail_once.remove(item.filename)
                return {"error": "temporary inbox failure", "item": None}
            return original_begin(config, item, actor, source_key)

        token = "c" * 32
        paths = ["root/first.txt", "root/second.txt"]
        with patch.object(upload_routes, "begin_web_inbox_upload", side_effect=begin_once):
            interrupted = self.upload(token, paths)
            resumed = self.upload(token, paths)

        self.assertEqual(409, interrupted.status_code)
        self.assertEqual({"ok": False, "stored": 1, "expected": 2}, {
            key: interrupted.get_json()[key] for key in ("ok", "stored", "expected")
        })
        self.assertTrue(interrupted.get_json()["retryable"])
        self.assertEqual(200, resumed.status_code)
        self.assertEqual({"ok": True, "stored": 2}, resumed.get_json())
        self.assertEqual(1, len(list(self.root.rglob("first.txt"))))
        self.assertEqual(1, len(list(self.root.rglob("second.txt"))))

    def test_replay_repairs_inbox_after_storage_committed_before_completion(self):
        import app.documents_routes_upload as upload_routes

        complete = upload_routes.complete_web_inbox_upload
        fail_once = {True}

        def complete_once(*args, **kwargs):
            if fail_once:
                fail_once.clear()
                raise OSError("simulated interruption after storage commit")
            return complete(*args, **kwargs)

        token = "9" * 32
        with patch("app.v3_inbox_web.v3_capability_enabled", return_value=True), \
             patch("app.v3_inbox.capability_enabled", return_value=True), \
             patch.object(upload_routes, "complete_web_inbox_upload", side_effect=complete_once):
            interrupted = self.upload(token, ["root/recovered.txt"])
        self.assertEqual(409, interrupted.status_code)
        self.assertTrue(interrupted.get_json()["retryable"])

        with patch("app.v3_inbox_web.v3_capability_enabled", return_value=True), \
             patch("app.v3_inbox.capability_enabled", return_value=True):
            resumed = self.upload(token, ["root/recovered.txt"])

        self.assertEqual(200, resumed.status_code, resumed.get_data(as_text=True))
        inbox = InboxStore(self.root)
        inbox_items = inbox.list(actor="android-batch-tester", source="web")
        self.assertEqual([], inbox.list(actor="different-uploader", source="web"))
        self.assertEqual(1, len(inbox_items))
        self.assertEqual("accepted", inbox_items[0].status)
        self.assertEqual("recovered.txt", inbox_items[0].original_name)
        self.assertEqual(1, len(list(self.root.rglob("recovered.txt"))))

    def test_provenance_failure_does_not_confirm_import_and_replay_repairs_it(self):
        original_update = DocumentStore.update_metadata

        def reject_provenance(store, reference, **kwargs):
            if "folder_import_origin" in (kwargs.get("attributes") or {}):
                raise OSError("synthetic provenance failure")
            return original_update(store, reference, **kwargs)

        token = "7" * 32
        paths = ["root/provenance.txt"]
        identities = ["a" * 64]
        with patch.object(DocumentStore, "update_metadata", new=reject_provenance):
            interrupted = self.upload(token, paths, identities)
            repeated = self.upload(token, paths, identities)
        for response in (interrupted, repeated):
            self.assertEqual(409, response.status_code, response.get_data(as_text=True))
            self.assertEqual(0, response.get_json()["stored"])
            self.assertTrue(response.get_json()["retryable"])
        files = list(self.root.rglob("provenance.txt"))
        self.assertEqual(1, len(files))
        self.assertEqual(b"root/provenance.txt", files[0].read_bytes())
        resumed = self.upload(token, paths, identities)
        self.assertEqual(200, resumed.status_code, resumed.get_data(as_text=True))
        self.assertEqual({"ok": True, "stored": 1}, resumed.get_json())
        self.assertEqual(1, len(list(self.root.rglob("provenance.txt"))))
        document = DocumentStore(self.root).get_document(files[0])
        self.assertEqual(identities[0], document["attributes"]["folder_import_origin"]["source_identity"])

    def test_unconfirmed_replay_requires_original_batch_metadata_without_overwriting(self):
        import hashlib

        payload = b"synthetic original"
        store = DocumentStore(self.root)
        for index, writer in enumerate(("set_tags", "set_state"), 1):
            with self.subTest(writer=writer):
                token = str(index) * 32
                relative = f"root/metadata-{index}.txt"
                filename = Path(relative).name

                def send(tags, state):
                    return self.client.post("/documents/upload", data={
                        "folder_import": "1", "import_id": token,
                        "relative_paths": json.dumps([relative]),
                        "preview_tags": tags, "preview_state": state,
                        "files": [(io.BytesIO(payload), filename)],
                    })

                with patch.object(DocumentStore, writer, side_effect=OSError("synthetic metadata failure")):
                    interrupted = send("original-tag", "reviewed")
                self.assertEqual(409, interrupted.status_code)
                self.assertTrue(interrupted.get_json()["retryable"])
                files = list(self.root.rglob(filename))
                self.assertEqual(1, len(files))
                document = store.get_document(files[0])
                identifier = document["document_id"]
                self.assertEqual(hashlib.sha256(payload).hexdigest(), document["sha256"])
                self.assertNotIn("folder_import_origin", document.get("attributes", {}))
                for language, text in (("de", "keinen neuen Import starten"),
                                       ("en", "do not start a new import")):
                    with self.client.session_transaction() as state:
                        state["simpleoffice_language"] = language
                    repeated = send("changed-tag", "new")
                    self.assertEqual(409, repeated.status_code, repeated.get_json())
                    self.assertEqual(0, repeated.get_json()["stored"])
                    self.assertTrue(repeated.get_json()["retryable"])
                    self.assertIn(text, " ".join(repeated.get_json()["errors"]))
                    self.assertEqual(document, store.get_document(identifier))
                self.assertEqual(payload, files[0].read_bytes())
                # The existing editor can explicitly restore the expected defaults.
                # A retry must not silently overwrite an intervening user edit.
                store.set_tags(identifier, ["original-tag"], "android-batch-tester")
                store.set_state(identifier, "reviewed", "android-batch-tester")
                self.assertEqual(200, send("changed-tag", "new").status_code)
                confirmed = store.get_document(identifier)
                origin = confirmed["attributes"]["folder_import_origin"]
                self.assertEqual(relative, origin["source_file_path"])
                self.assertEqual(confirmed["first_seen_at"], origin["imported_at"])
                self.assertEqual(document["sha256"], confirmed["sha256"])
                self.assertEqual(1, len(list(self.root.rglob(filename))))
                store.set_tags(identifier, ["later-user-tag"], "android-batch-tester")
                store.set_state(identifier, "processed", "android-batch-tester")
                edited = store.get_document(identifier)
                self.assertEqual(200, send("changed-tag", "new").status_code)
                self.assertEqual(edited, store.get_document(identifier))
                self.assertEqual(payload, files[0].read_bytes())

    def test_unpersisted_initial_metadata_not_acknowledged_as_confirmed_origin(self):
        token, filename = "e" * 32, "unconfirmed-metadata.txt"
        with patch.object(DocumentStore, "set_tags", return_value={"tags": ["expected-tag"]}):
            response = self.client.post("/documents/upload", data={
                "folder_import": "1", "import_id": token,
                "relative_paths": json.dumps([filename]), "preview_tags": "expected-tag",
                "files": [(io.BytesIO(b"synthetic immutable original"), filename)],
            })
        self.assertEqual(409, response.status_code)
        self.assertTrue(response.get_json()["retryable"])
        self.assertEqual(0, response.get_json()["stored"])
        original, = list(self.root.rglob(filename))
        self.assertEqual(b"synthetic immutable original", original.read_bytes())
        metadata = DocumentStore(self.root).get_document(original)
        self.assertNotIn("folder_import_origin", metadata.get("attributes", {}))
        self.assertNotIn("expected-tag", metadata.get("tags", []))

    def test_new_import_rejects_mismatched_storage_version_and_can_retry(self):
        from dataclasses import replace
        from unittest.mock import Mock

        import app.documents_routes_upload as upload_routes
        from app.v2.contracts import OperationResult

        original_storage = upload_routes._storage

        def inconsistent_storage(actor):
            adapter = original_storage(actor)
            proxy = Mock(wraps=adapter)

            def import_with_mismatched_version(*args, **kwargs):
                result = adapter.import_stream_at(*args, **kwargs)
                self.assertTrue(result.ok)
                return OperationResult.success(replace(result.value, version="0" * 64))

            proxy.import_stream_at.side_effect = import_with_mismatched_version
            return proxy

        token, paths = "8" * 32, ["root/snapshot.txt"]
        with patch.object(upload_routes, "_storage", side_effect=inconsistent_storage):
            rejected = self.upload(token, paths)
        self.assertEqual(409, rejected.status_code)
        self.assertEqual(0, rejected.get_json()["stored"])
        self.assertTrue(rejected.get_json()["retryable"])
        files = list(self.root.rglob("snapshot.txt"))
        self.assertEqual(1, len(files))
        self.assertEqual(b"root/snapshot.txt", files[0].read_bytes())
        metadata = DocumentStore(self.root).get_document(files[0])
        self.assertNotIn("folder_import_origin", metadata.get("attributes", {}))
        self.assertEqual(200, self.upload(token, paths).status_code)
        self.assertEqual(1, len(list(self.root.rglob("snapshot.txt"))))

    def test_distinct_import_occurrences_preserve_original_file_provenance(self):
        paths = ["root/first.txt", "root/nested/second.txt", "loose.txt"]
        payloads = {path: b"identical content" for path in paths}
        self.assertEqual(200, self.upload("2" * 32, paths, contents=payloads).status_code)
        self.assertEqual(200, self.upload("3" * 32, paths, contents=payloads).status_code)
        store = DocumentStore(self.root)
        store.initialize()
        occurrences = {}
        for path in paths:
            files = list(self.root.rglob(path.rsplit("/", 1)[-1]))
            self.assertEqual(2, len(files))
            for file in files:
                metadata = store.get_document(file)
                origin = metadata["attributes"]["folder_import_origin"]
                self.assertEqual(path, origin["source_file_path"])
                self.assertEqual(file.name, origin["source_file_name"])
                self.assertEqual(metadata["first_seen_at"], origin["imported_at"])
                self.assertEqual(b"identical content", file.read_bytes())
                occurrences[metadata["document_id"]] = origin
        self.assertEqual(6, len(occurrences))
        self.assertEqual(200, self.upload("2" * 32, paths, contents=payloads).status_code)
        for document_id, origin in occurrences.items():
            self.assertEqual(origin, store.get_document(document_id)["attributes"]["folder_import_origin"])

    def test_flat_import_provenance_distinguishes_epoch_unknown_and_replay(self):
        token = "7" * 32
        paths = ["epoch & sample.txt", "unknown.txt"]
        self.assertEqual(200, self.upload(token, paths, source_modified_ms=[0, None]).status_code)
        store = DocumentStore(self.root)
        store.initialize()
        snapshot = {}
        for path in paths:
            metadata = store.get_document(next(self.root.rglob(path)))
            origin = metadata["attributes"]["folder_import_origin"]
            url = f"/documents/{metadata['document_id']}"
            response = self.client.get(url)
            self.assertEqual(200, response.status_code)
            self.assertEqual("private, no-store", response.headers["Cache-Control"])
            html = response.get_data(as_text=True)
            card = html.split(" data-import-provenance>", 1)[1].split("</details>", 1)[0]
            self.assertIn(path.replace("&", "&amp;"), card)
            self.assertNotIn("Ursprungsordner:", html)
            self.assertNotIn(token, card)
            if path == paths[0]:
                self.assertIn('datetime="1970-01-01T00:00:00.000+00:00"', card)
            else:
                self.assertRegex(card, r"data-import-modified>(Unbekannt|Unknown)</dd>")
            self.assertIn("data-import-time><time", card)
            snapshot[url] = card
            self.assertEqual(origin, store.get_document(metadata["document_id"])["attributes"]["folder_import_origin"])

        self.assertEqual(200, self.upload(token, paths, source_modified_ms=[0, None]).status_code)
        for url, card in snapshot.items():
            html = self.client.get(url).get_data(as_text=True)
            self.assertEqual(card, html.split(" data-import-provenance>", 1)[1].split("</details>", 1)[0])

    def test_private_document_import_provenance_stays_behind_document_access(self):
        path = "private-provenance-fixture.txt"
        self.assertEqual(200, self.upload("8" * 32, [path], source_modified_ms=[0]).status_code)
        store = DocumentStore(self.root)
        store.initialize()
        document_id = store.get_document(next(self.root.rglob(path)))["document_id"]
        url = f"/documents/{document_id}"
        store.update_metadata(document_id, attributes={"chat_attachment": {
            "visibility": "chat", "allowed_local_users": ["android-batch-tester"],
        }}, author="android-batch-tester")
        self.assertIn(b"data-import-provenance", self.client.get(url).data)
        credentials = {"username": "different-reader", "password": "test-password-long"}
        other = app.test_client()
        self.assertNotEqual(200, other.get(url).status_code)
        with app.app_context():
            db = get_db()
            db.execute("INSERT INTO user(username,password,is_admin) VALUES (?,?,0)",
                       (credentials["username"], hash_password(credentials["password"])))
            db.commit()
        self.assertIn(other.post("/auth/login", data=credentials).status_code, {302, 303})
        denied = other.get(url)
        self.assertEqual(404, denied.status_code)
        self.assertNotIn(path.encode(), denied.data)
        self.assertNotIn(b"data-import-provenance", denied.data)

    def test_source_modification_times_are_aligned_and_not_overwritten_on_retry(self):
        token = "6" * 32
        paths = ["root/dated.txt", "root/unknown.txt"]
        self.assertEqual(200, self.upload(token, paths, source_modified_ms=[0, None]).status_code)
        store = DocumentStore(self.root)
        store.initialize()
        dated = next(self.root.rglob("dated.txt"))
        unknown = next(self.root.rglob("unknown.txt"))
        def origin(file):
            return store.get_document(file)["attributes"]["folder_import_origin"]
        self.assertEqual(0, origin(dated)["source_modified_ms"])
        self.assertNotIn("source_modified_ms", origin(unknown))
        self.assertEqual(200, self.upload(token, paths).status_code)
        self.assertEqual(200, self.upload(token, paths, source_modified_ms=[0, None]).status_code)
        rejected = self.upload(token, paths, source_modified_ms=[1, None])
        self.assertEqual(409, rejected.status_code)
        self.assertFalse(rejected.get_json()["retryable"])
        self.assertEqual(0, origin(dated)["source_modified_ms"])
        self.assertEqual(1, len(list(self.root.rglob("dated.txt"))))
        self.assertEqual(b"root/dated.txt", dated.read_bytes())
        self.assertEqual(200, self.upload("5" * 32, paths, source_modified_ms=[1, None]).status_code)
        self.assertEqual({0, 1}, {origin(file)["source_modified_ms"] for file in self.root.rglob("dated.txt")})

    def test_invalid_timestamp_manifest_leaves_entire_batch_untouched(self):
        paths = ["root/a.txt", "root/b.txt"]
        for values in ([1], [1, True], [1, 253402300800000], [1, "2"]):
            with self.subTest(values=values):
                response = self.upload("4" * 32, paths, source_modified_ms=values)
                self.assertEqual(400, response.status_code)
                self.assertEqual(0, response.get_json()["stored"])
                self.assertEqual([], list(self.root.rglob("a.txt")))
                self.assertEqual([], list(self.root.rglob("b.txt")))

    def test_malformed_string_manifests_reject_entire_batch(self):
        for field in ("relative_paths", "source_ids"):
            for malformed in ("[" + "9" * 5000 + "]", "[" * 2000 + "]" * 2000):
                with self.subTest(field=field, payload=malformed[:10]):
                    data = {
                        "folder_import": "1", "import_id": "4" * 32,
                        "relative_paths": json.dumps(["root/a.txt", "root/b.txt"]),
                        "files": [(io.BytesIO(b"a"), "a.txt"), (io.BytesIO(b"b"), "b.txt")],
                    }
                    data[field] = malformed
                    response = self.client.post("/documents/upload", data=data)
                    self.assertEqual(400, response.status_code)
                    self.assertEqual(0, response.get_json()["stored"])
                    self.assertFalse(response.get_json()["retryable"])
                    self.assertEqual([], list(self.root.rglob("a.txt")))
                    self.assertEqual([], list(self.root.rglob("b.txt")))

    def test_file_directory_collision_rejects_batch_before_storage(self):
        for paths in (["root/a", "root/a/b.txt"], ["root/a/b.txt", "root/a"],
                      ["root/A", "ROOT/a/b.txt"]):
            with self.subTest(paths=paths):
                with patch("app.documents_routes_upload.begin_web_inbox_upload") as begin:
                    response = self.upload("4" * 32, paths)
                self.assertEqual(400, response.status_code)
                self.assertEqual(0, response.get_json()["stored"])
                self.assertFalse(response.get_json()["retryable"])
                begin.assert_not_called()
                self.assertEqual([], list(self.root.rglob("b.txt")))

    def test_trailing_unicode_whitespace_rejects_batch_before_storage(self):
        for path in ("root/file.txt\u00a0", "root/folder\u2003/file.txt"):
            with self.subTest(path=path):
                with patch("app.documents_routes_upload.begin_web_inbox_upload") as begin:
                    response = self.upload("4" * 32, ["root/safe.txt", path])
                self.assertEqual(400, response.status_code)
                self.assertEqual(0, response.get_json()["stored"])
                self.assertFalse(response.get_json()["retryable"])
                begin.assert_not_called()
                self.assertEqual([], list(self.root.rglob("safe.txt")))

    def test_invalid_batch_id_is_rejected(self):
        response = self.upload("../other", ["root/file.txt"])
        self.assertNotEqual(200, response.status_code)
        self.assertEqual([], list(self.root.rglob("file.txt")))

    def test_collision_suffixed_roots_keep_distinct_source_identities(self):
        token = "c" * 32
        first_id = "a" * 64
        second_id = "b" * 64
        first_path = "Books (aaaaaaaa)/nested/first.txt"
        second_path = "Books (bbbbbbbb)/nested/second.txt"

        first = self.upload(token, [first_path], [first_id])
        second = self.upload(token, [second_path], [second_id])

        self.assertEqual(200, first.status_code, first.get_data(as_text=True))
        self.assertEqual(200, second.status_code, second.get_data(as_text=True))
        first_file = list(self.root.rglob("first.txt"))
        second_file = list(self.root.rglob("second.txt"))
        self.assertEqual(1, len(first_file))
        self.assertEqual(1, len(second_file))
        self.assertNotEqual(first_file[0].parents[1], second_file[0].parents[1])
        store = DocumentStore(self.root)
        store.initialize()
        first_document = store.get_document(first_file[0])
        second_document = store.get_document(second_file[0])
        self.assertEqual(
            first_id,
            first_document["attributes"]["folder_import_origin"]["source_identity"],
        )
        self.assertEqual(
            second_id,
            second_document["attributes"]["folder_import_origin"]["source_identity"],
        )


if __name__ == "__main__":
    unittest.main()
