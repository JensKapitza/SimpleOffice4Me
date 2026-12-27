"""Private local agent draft boundary; no provider/model/automation requests."""
import hashlib
import json
import secrets
import sqlite3
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from unittest.mock import patch

from bs4 import BeautifulSoup
from flask import render_template

from app import app
from app.agent_profile_drafts import create_draft, remove_draft, update_draft
from app.chat_federation import event_payload
from app.chat_federation_auth import ChatRequestProof, headers_for, new_nonce
from app.chat_store import ChatStore
from app.db import ensure_auth_database, get_db
from app.federation_store import FederationStore
from app.password_security import hash_password
from app.private_agent_transcripts import (
    MAX_BODY_BYTES, append_owner_draft, create_private_thread, read_private_thread,
)
from tests.http_api_fixture import PublicHttpTestCase


class PrivateAgentTranscriptTests(PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        with app.app_context():
            db = get_db()
            # The ordinary owner is not an administrator here; the second
            # account IS, so app-wide human-chat admin behavior is tested.
            db.execute("UPDATE user SET is_admin=0 WHERE username='owner'")
            self.owner = int(db.execute("SELECT id FROM user WHERE username='owner'").fetchone()[0])
            self.admin = int(db.execute("INSERT INTO user(username,password,is_admin) VALUES (?,?,1)",
                                      ("other-admin", hash_password("test-only-api-password"))).lastrowid)
            db.commit()
            self.owner_profile = create_draft(db, self.owner, 1, ("Local profile", "assistant", "local", ""))
            self.admin_profile = create_draft(db, self.admin, 1, ("Other profile", "assistant", "local", ""))
            self.thread_id = create_private_thread(db, self.owner, 1, self.owner_profile)
            self.secret_body = "Synthetic private text <img src=x onerror=alert(1)>\nZeile zwei"
            self.entry_id = append_owner_draft(db, self.owner, 1, self.thread_id, self.secret_body)
        self.admin_client = app.test_client()
        self._login(self.admin_client, "other-admin")
        self.path = "/chat/private-agent/" + self.thread_id
        self.chat = ChatStore(app.config["DOCUMENT_ROOT"])

    def test_owner_only_html_no_reply_no_export_no_write_and_no_human_chat_leak(self):
        room = self.chat.create_room("Existing human chat", "owner", [])
        msg = self.chat.add_message(room["room_id"], "owner", "Ordinary message")
        for language in ("de", "en"):
            with self.client.session_transaction() as state:
                state["simpleoffice_language"] = language
            response = self.client.get(self.path)
            self.assertEqual(200, response.status_code)
            self.assertEqual("private, no-store", response.headers["Cache-Control"])
            self.assertEqual("no-referrer", response.headers["Referrer-Policy"])
            page = BeautifulSoup(response.data, "html.parser")
            entries = page.select("[data-private-agent-draft]")
            self.assertEqual(1, len(entries))
            self.assertEqual(self.secret_body, entries[0].select_one('p[translate="no"]').get_text())
            self.assertIsNone(entries[0].select_one("img"))
            self.assertIsNone(page.select_one("[data-web-export-toolbar]"))
            self.assertIn("Your draft" if language == "en" else "Dein Entwurf", entries[0].get_text())
            self.assertIn("unsent drafts" if language == "en" else "ungesendete Entwürfe", page.get_text())
        other = self.admin_client.get(self.path)
        self.assertEqual(404, other.status_code)
        self.assertEqual(b"", other.data)
        self.assertEqual("private, no-store", other.headers["Cache-Control"])
        anonymous = app.test_client().get(self.path)
        self.assertEqual(302, anonymous.status_code)
        self.assertNotIn(self.secret_body.encode(), anonymous.data)
        ordinary = self.admin_client.get("/chat/")
        self.assertEqual(200, ordinary.status_code)
        self.assertIn(b"Existing human chat", ordinary.data)
        ordinary_room = self.admin_client.get("/chat/rooms/" + room["room_id"])
        self.assertEqual(200, ordinary_room.status_code)
        self.assertIn(b"Ordinary message", ordinary_room.data)
        self.assertNotIn(self.thread_id.encode(), ordinary.data)
        self.assertNotIn(b"Synthetic private text", ordinary.data)
        self.assertEqual("Ordinary message", self.chat.message(msg["message_id"])["body"])
        self.assertEqual(404, self.admin_client.get("/chat/rooms/" + self.thread_id).status_code)
        self.assertEqual(404, self.admin_client.get("/chat/rooms/" + self.thread_id + "/state.json").status_code)
        self.assertEqual(404, self.admin_client.get("/chat/messages/" + self.entry_id + "/contact.vcf").status_code)
        response = self.client.post(self.path, data={"body": "unsent mutation"},
                                    headers=self._csrf_headers(self.client, self.path))
        self.assertEqual(405, response.status_code)
        with self.client.session_transaction() as state:
            state["web_export_read_only"] = True
        render_worker = self.client.get(self.path)
        self.assertEqual(403, render_worker.status_code)
        self.assertEqual(b"", render_worker.data)
        with app.app_context():
            self.assertEqual(1, len(read_private_thread(get_db(), self.owner, 1, self.thread_id)["entries"]))
        self.assertEqual([room["room_id"]], [r["room_id"] for r in self.chat.rooms_for("owner", is_admin=True)])

    def test_private_store_current_owner_profile_binding_and_rebinding_blocked(self):
        with app.app_context():
            db = get_db()
            with self.assertRaises(LookupError):
                create_private_thread(db, self.owner, 1, self.admin_profile)
            with self.assertRaises(LookupError):
                read_private_thread(db, self.admin, 1, self.thread_id)
            with self.assertRaises(LookupError):
                append_owner_draft(db, self.admin, 1, self.thread_id, "foreign")
            with self.assertRaises(PermissionError):
                append_owner_draft(db, self.owner, 0, self.thread_id, "stale")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("INSERT INTO private_agent_thread(thread_id,owner_id,profile_ref,profile_id) VALUES(?,?,?,?)",
                           ("agent-" + uuid4().hex, self.owner, self.admin_profile, self.admin_profile))
            db.rollback()
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE private_agent_thread SET owner_id=? WHERE thread_id=?", (self.admin,self.thread_id))
            db.rollback()
            db.execute("UPDATE user SET username='owner-renamed' WHERE id=?", (self.owner,))
            db.commit()
            self.assertTrue(update_draft(db, self.owner, 1, self.owner_profile, ("Renamed", "assistant", "local", "")))
            saved = read_private_thread(db, self.owner, 1, self.thread_id)
            self.assertEqual(self.owner_profile, saved["profile_ref"])
            self.assertEqual("Renamed", saved["profile_name"])
            self.assertEqual(self.secret_body, saved["entries"][0]["body"])
            ensure_auth_database()
            self.assertEqual(saved, read_private_thread(db, self.owner, 1, self.thread_id))

    def test_bounded_exact_text_no_fake_reply_or_duplicate_mutation(self):
        with app.app_context():
            db = get_db()
            self.assertRegex(self.thread_id, r"^agent-[0-9a-f]{32}$")
            self.assertRegex(self.entry_id, r"^agent-entry-[0-9a-f]{32}$")
            for invalid in ("", " \n ", "null\x00", "ä" * (MAX_BODY_BYTES // 2 + 1), "\ud800"):
                with self.assertRaises(ValueError):
                    append_owner_draft(db, self.owner, 1, self.thread_id, invalid)
            boundary = "ä" * (MAX_BODY_BYTES // 2)
            append_owner_draft(db, self.owner, 1, self.thread_id, boundary)
            with patch("app.private_agent_transcripts.MAX_ENTRIES", 2):
                with self.assertRaises(ValueError):
                    append_owner_draft(db, self.owner, 1, self.thread_id, "past limit")
            with patch("app.private_agent_transcripts.MAX_THREADS", 1):
                with self.assertRaises(ValueError):
                    create_private_thread(db, self.owner, 1, self.owner_profile)
            saved = read_private_thread(db, self.owner, 1, self.thread_id)
            self.assertEqual(["owner_draft", "owner_draft"], [e["kind"] for e in saved["entries"]])
            self.assertEqual([1, 2], [e["ordinal"] for e in saved["entries"]])
            self.assertEqual(boundary, saved["entries"][1]["body"])
            self.assertFalse(self.chat.rooms_for("owner", is_admin=True))

    def test_profile_removal_retains_history_read_only_and_owner_delete_cascades(self):
        with app.app_context():
            db = get_db()
            self.assertTrue(remove_draft(db, self.owner, 1, self.owner_profile))
            retired = read_private_thread(db, self.owner, 1, self.thread_id)
            self.assertFalse(retired["profile_present"])
            self.assertEqual(self.secret_body, retired["entries"][0]["body"])
            with self.assertRaises(LookupError):
                append_owner_draft(db, self.owner, 1, self.thread_id, "not allowed after removal")
            replacement = create_draft(db, self.owner, 1, ("Local profile", "assistant", "local", ""))
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE private_agent_thread SET profile_id=? WHERE thread_id=?", (replacement,self.thread_id))
            db.rollback()
            retired = read_private_thread(db, self.owner, 1, self.thread_id)
            self.assertFalse(retired["profile_present"])
            self.assertEqual(self.owner_profile, retired["profile_ref"])
            # A second disposable owner is deleted under actual FK constraints.
            temp_owner = int(db.execute("INSERT INTO user(username,password) VALUES (?,?)",
                                        ("discardable-fixture", hash_password("test-only-api-password"))).lastrowid)
            db.commit()
            profile = create_draft(db, temp_owner, 1, ("Delete fixture", "qa", "local", ""))
            thread = create_private_thread(db, temp_owner, 1, profile)
            entry = append_owner_draft(db, temp_owner, 1, thread, "delete fixture note")
            db.execute("DELETE FROM user WHERE id=?", (temp_owner,))
            db.commit()
            self.assertIsNone(db.execute("SELECT 1 FROM private_agent_thread WHERE thread_id=?", (thread,)).fetchone())
            self.assertIsNone(db.execute("SELECT 1 FROM private_agent_entry WHERE entry_id=?", (entry,)).fetchone())
            self.assertIsNone(db.execute("SELECT 1 FROM agent_profile_draft WHERE profile_id=?", (profile,)).fetchone())
            with self.assertRaises(PermissionError):
                read_private_thread(db, temp_owner, 1, thread)
        response = self.client.get(self.path)
        self.assertEqual(200, response.status_code)
        self.assertIn(b"Synthetic private text", response.data)

    def test_mid_render_revocation_does_not_release_content_and_fresh_session_required(self):
        def revoked(*args, **kwargs):
            html = render_template(*args, **kwargs)
            db = get_db()
            db.execute("UPDATE user SET is_disabled=1,auth_version=auth_version+1 WHERE id=?", (self.owner,))
            db.commit()
            return html

        with patch("app.chat_private_agent.render_template", side_effect=revoked):
            response = self.client.get(self.path)
        self.assertEqual(403, response.status_code)
        self.assertEqual(b"", response.data)
        with app.app_context():
            db = get_db()
            with self.assertRaises(PermissionError):
                read_private_thread(db, self.owner, 1, self.thread_id)
            db.execute("UPDATE user SET is_disabled=0,auth_version=auth_version+1 WHERE id=?", (self.owner,))
            db.commit()
        self.assertEqual(302, self.client.get(self.path).status_code)
        self._login(self.client, "owner")
        self.assertEqual(200, self.client.get(self.path).status_code)

    def test_signed_local_peer_cannot_adopt_private_id_human_peer_still_works(self):
        token = secrets.token_urlsafe(32)
        with app.app_context():
            FederationStore(app.config["DOCUMENT_ROOT"]).save_peer("peer-fixture", "Test peer",
                "https://peer.invalid", token, {"chat": {"receive": True}})
        peer = app.test_client()

        def event(room_id, message_id):
            data = json.dumps({
                "schema": 1, "room": {"room_id": room_id, "title": "Synthetic peer room"},
                "source_users": ["remote-fixture"], "target_users": ["owner"],
                "message": {"message_id": message_id, "sender_username": "remote-fixture",
                            "message_type": "text", "body": "Ordinary peer text"},
                "attachments": [],
            }).encode()
            proof = ChatRequestProof("peer-fixture", int(time.time()), new_nonce(), "event", message_id,
                                     hashlib.sha256(data).hexdigest(), len(data))
            return peer.post("/federation/v1/chat/events", data=data, content_type="application/json",
                             headers=headers_for(proof, token))

        ordinary_room, ordinary_message = str(uuid4()), str(uuid4())
        self.assertEqual(201, event(ordinary_room, ordinary_message).status_code)
        self.assertEqual("Ordinary peer text", self.chat.message(ordinary_message)["body"])
        self.assertEqual(400, event(self.thread_id, str(uuid4())).status_code)
        self.assertEqual(400, event(ordinary_room, self.entry_id).status_code)
        with self.assertRaises(ValueError):
            self.chat.upsert_remote_room(self.thread_id, "Wrong", "peer-fixture", ["owner"], ["remote-fixture"])
        with self.assertRaises(ValueError):
            self.chat.receive_remote_event_atomic(self.thread_id, "Wrong", "peer-fixture", ["owner"], ["remote-fixture"],
                "remote-fixture", str(uuid4()), "Wrong", "text", {}, None, [])
        with self.assertRaises(ValueError):
            event_payload(self.chat, self.entry_id)
        self.assertEqual([ordinary_room], [row["room_id"] for row in self.chat.rooms_for("owner", is_admin=True)])
        self.assertEqual(1, len(self.chat.messages(ordinary_room)))
        with app.app_context():
            self.assertEqual(self.secret_body, read_private_thread(get_db(), self.owner, 1, self.thread_id)["entries"][0]["body"])

    def test_same_numeric_owner_in_separate_account_database_cannot_read_private_thread(self):
        original_database = app.config["DATABASE"]
        try:
            with TemporaryDirectory() as isolated:
                app.config["DATABASE"] = str(Path(isolated) / "separate-auth.sqlite3")
                with app.app_context():
                    ensure_auth_database()
                    db = get_db()
                    db.execute("INSERT INTO user(id,username,password,is_admin) VALUES (?,?,?,1)",
                               (self.owner, "owner", hash_password("test-only-api-password")))
                    db.commit()
                    separate_profile = create_draft(db, self.owner, 1, ("Local profile", "assistant", "local", ""))
                    separate_thread = create_private_thread(db, self.owner, 1, separate_profile)
                    with self.assertRaises(LookupError):
                        read_private_thread(db, self.owner, 1, self.thread_id)
                    self.assertNotEqual(separate_thread, self.thread_id)
                    self.assertFalse(read_private_thread(db, self.owner, 1, separate_thread)["entries"])
        finally:
            app.config["DATABASE"] = original_database
        self.assertEqual(200, self.client.get(self.path).status_code)

    def test_profile_removed_during_render_retries_as_owner_history_only(self):
        def retired(*args, **kwargs):
            html = render_template(*args, **kwargs)
            self.assertTrue(remove_draft(get_db(), self.owner, 1, self.owner_profile))
            return html

        with patch("app.chat_private_agent.render_template", side_effect=retired):
            response = self.client.get(self.path)
        self.assertEqual(409, response.status_code)
        self.assertEqual(b"", response.data)
        later = self.client.get(self.path)
        self.assertEqual(200, later.status_code)
        self.assertIn(b"Synthetic private text", later.data)
        self.assertTrue(b"read-only" in later.data or "schreibgeschützt".encode() in later.data)
        with app.app_context():
            with self.assertRaises(LookupError):
                append_owner_draft(get_db(), self.owner, 1, self.thread_id, "no append")
