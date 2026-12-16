from __future__ import annotations
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from werkzeug.security import generate_password_hash

from app import app, db as database
from app.attachment_security import QuarantineCapacityError
from app.v3_inbox import InboxSourceOwnerConflict, InboxStore, record_completed_best_effort
from app.v3_inbox_web import begin_web_inbox_upload


class V3InboxTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.store=InboxStore(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def test_same_source_key_is_idempotent(self):
        first=self.store.begin("web","req:file","a.txt","alice")
        second=self.store.begin("web","req:file","a.txt","alice")
        self.assertEqual(first.item_id,second.item_id)

    def test_same_source_key_other_actor_is_rejected(self):
        original = self.store.begin("web", "key", "a.txt", "alice")
        self.assertEqual(original.item_id, self.store.begin("web", "key", "a.txt", "alice").item_id)
        steps = self.store.steps(original.item_id)
        with self.assertRaises(InboxSourceOwnerConflict):
            self.store.begin("web", "key", "b.txt", "bob")
        self.assertEqual(original, self.store.get(original.item_id))
        self.assertEqual(steps, self.store.steps(original.item_id))

    def test_web_adapter_conflict_returns_without_item_or_scan(self):
        original = self.store.begin("web", "key", "a.txt", "alice")
        with patch("app.v3_inbox_web.v3_capability_enabled", return_value=True), patch(
            "app.attachment_security.AttachmentSecurity.scan_webdav_upload"
        ) as scan:
            result = begin_web_inbox_upload(
                {"DOCUMENT_ROOT": str(self.root), "WEBDAV_UPLOAD_SCAN": True},
                SimpleNamespace(filename="b.txt", mimetype="text/plain"),
                "bob", "key",
            )
        scan.assert_not_called()
        self.assertEqual(409, result["error_status"])
        self.assertIsNone(result["item"])
        self.assertTrue(result["error"])
        self.assertEqual(original, self.store.get(original.item_id))

    def test_completion_cannot_replace_other_actors_record(self):
        original = self.store.begin("s3", "inbox/key", "a.txt", "alice")
        original = self.store.complete_import(
            original.item_id, document_id="a-doc", sha256="a"*64, size=1, malware_status="clean",
        )
        steps = self.store.steps(original.item_id)
        with patch("app.v3_inbox.capability_enabled", return_value=True), self.assertLogs(
            "app.v3_inbox", level="WARNING"
        ) as log:
            result = record_completed_best_effort(
                self.root, source="s3", source_key="inbox/key", original_name="b.txt",
                actor="bob", document_id="b-doc", sha256="b"*64, size=2, malware_status="clean",
            )
        self.assertIsNone(result)
        self.assertEqual(["Inbox provenance source ownership conflict"],
                         [record.getMessage() for record in log.records])
        self.assertEqual(original, self.store.get(original.item_id))
        self.assertEqual(steps, self.store.steps(original.item_id))

    def test_completed_import_keeps_provenance_and_steps(self):
        item=self.store.begin("s3","inbox/a.txt","a.txt","alice")
        done=self.store.complete_import(
            item.item_id,
            document_id="doc-1",
            sha256="a"*64,
            size=12,
            malware_status="clean",
        )
        self.assertEqual("accepted",done.status)
        self.assertEqual("s3",done.source)
        steps=[row["step"] for row in self.store.steps(item.item_id)]
        self.assertIn("malware_check",steps)
        self.assertIn("persist_import",steps)

    def test_quarantine_has_no_document(self):
        item=self.store.begin("web","req:bad","bad.bin","alice")
        quarantined=self.store.transition(
            item.item_id,
            "quarantined",
            step="malware_check",
            detail="blocked",
        )
        self.assertEqual("",quarantined.document_id)

    def test_filters_are_bounded(self):
        self.store.begin("web","1","a.txt","alice")
        self.store.begin("s3","2","b.txt","alice")
        self.assertEqual(1,len(self.store.list(actor="alice",source="s3",limit=9999)))

    def test_web_upload_scan_failures_report_service_unavailable(self):
        class Uploaded:
            filename = "photo.jpg"
            mimetype = "image/jpeg"

            def __init__(self):
                self.stream = io.BytesIO(b"image bytes")

        for failure in (QuarantineCapacityError(), OSError("scanner unavailable")):
            with self.subTest(failure=type(failure).__name__), patch(
                "app.v3_inbox_web.v3_capability_enabled", return_value=True
            ), patch(
                "app.attachment_security.AttachmentSecurity.scan_webdav_upload",
                side_effect=failure,
            ):
                result = begin_web_inbox_upload({
                    "DOCUMENT_ROOT": str(self.root),
                    "WEBDAV_UPLOAD_SCAN": True,
                    "WEBDAV_QUARANTINE_BYTES": 1024,
                }, Uploaded(), "alice", f"photo-{type(failure).__name__}")

                self.assertEqual(503, result["error_status"])
                self.assertTrue(result["error"])
                saved = self.store.get(result["item"].item_id)
                self.assertEqual("failed", saved.status)


    def test_owner_scope_applies_before_limit(self):
        own = self.store.begin("web", "own", "own.txt", "alice")
        self.store.begin("web", "other", "other.txt", "bob")
        with self.store._db() as db:
            db.execute("UPDATE v3_inbox_item SET received_at=0 WHERE item_id=?", (own.item_id,))
        found = self.store.list(actor="alice", source="web", status="received", limit=1)
        self.assertEqual([own.item_id], [item.item_id for item in found])


class V3InboxOverviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        saved = {key: app.config.get(key) for key in ("DATABASE", "DOCUMENT_ROOT", "TESTING")}
        self.addCleanup(app.config.update, saved)
        app.config.update(TESTING=True, DATABASE=str(root / "users.sqlite"), DOCUMENT_ROOT=str(root / "docs"))
        with app.app_context():
            database.ensure_auth_database()
            db = database.get_db()
            self.users = {}
            for name in ("fixture-alice", "fixture-bob", "fixture-admin"):
                self.users[name] = db.execute(
                    "INSERT INTO user(username,password,is_admin,created_at,updated_at) "
                    "VALUES (?,?,?,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                    (name, generate_password_hash("synthetic-test-secret"), int(name == "fixture-admin")),
                ).lastrowid
            db.commit()
        self.store = InboxStore(app.config["DOCUMENT_ROOT"])
        self.rows = {
            name: self.store.begin("web", name, name + ".txt", name)
            for name in ("fixture-alice", "fixture-bob")
        }
        self.store.begin("s3", "other-source", "other-source.txt", "fixture-alice")
        rejected = self.store.begin("web", "other-status", "other-status.txt", "fixture-alice")
        self.store.transition(rejected.item_id, "failed", step="fixture")
        self.client = app.test_client()

    def overview(self, account):
        with self.client.session_transaction() as state:
            state.clear()
            state["user_id"] = self.users[account]
        with patch("app.v3_inbox_routes.enabled", return_value=True), patch(
            "app.inbox_stuck_hints.suggest_inbox_attention", return_value=[],
        ) as hints:
            response = self.client.get("/documents/inbox-v3?source=web&status=received")
        self.assertEqual(200, response.status_code)
        hints.assert_called_once()
        return response.get_data(as_text=True), {row.item_id for row in hints.call_args.args[0]}

    def test_each_actor_sees_only_own_rows_and_hint_inputs(self):
        owners = ("fixture-alice", "fixture-bob")
        for owner, other in (owners, owners[::-1]):
            with self.subTest(owner=owner):
                html, hint_ids = self.overview(owner)
                self.assertIn(owner + ".txt", html)
                self.assertNotIn(other + ".txt", html)
                self.assertNotIn("other-source.txt", html)
                self.assertNotIn("other-status.txt", html)
                self.assertEqual({self.rows[owner].item_id}, hint_ids)

    def test_authenticated_list_and_detail_are_private_and_not_stored(self):
        for owner in ("fixture-alice", "fixture-bob"):
            with self.subTest(owner=owner):
                with self.client.session_transaction() as state:
                    state.clear()
                    state["user_id"] = self.users[owner]
                with patch("app.v3_inbox_routes.enabled", return_value=True):
                    for suffix in ("", "/" + self.rows[owner].item_id):
                        response = self.client.get("/documents/inbox-v3" + suffix)
                        self.assertEqual(200, response.status_code)
                        self.assertTrue(response.cache_control.private)
                        self.assertTrue(response.cache_control.no_store)

    def test_admin_still_sees_both_owners_and_keeps_filters(self):
        html, hint_ids = self.overview("fixture-admin")
        self.assertIn("fixture-alice.txt", html)
        self.assertIn("fixture-bob.txt", html)
        self.assertNotIn("other-source.txt", html)
        self.assertNotIn("other-status.txt", html)
        self.assertEqual({row.item_id for row in self.rows.values()}, hint_ids)


if __name__=="__main__":
    unittest.main()
