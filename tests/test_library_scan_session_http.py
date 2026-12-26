"""HTTP contracts for resumable physical-library scan sessions."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from flask import Flask, g, session

from app.db import close_db
from app.library.routes import bp as library_blueprint
from app.library.store import LibraryStore
from app.object_store import ObjectStore
from app.security_controls import protect_browser_mutation
from app.sqlite_utils import connect as sqlite_connect


class LibraryScanSessionHttpTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.app = Flask(__name__)
        self.app.config.update(
            TESTING=True,
            TEST_CSRF_PROTECTION=True,
            DATABASE=str(self.root / "test.sqlite"),
            DOCUMENT_ROOT=str(self.root),
            SECRET_KEY="library-scan-session-test",
        )
        # ClosingConnection: plain sqlite3 context managers never close the
        # handle, which blocks TemporaryDirectory.cleanup() on Windows.
        with sqlite_connect(self.app.config["DATABASE"]) as database:
            database.execute(
                """CREATE TABLE security_event (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    occurred_at TEXT NOT NULL,
                    actor_id INTEGER,
                    actor_name TEXT,
                    action TEXT NOT NULL,
                    target_type TEXT NOT NULL,
                    target_id TEXT,
                    outcome TEXT NOT NULL,
                    detail TEXT NOT NULL DEFAULT '{}'
                )"""
            )
        self.app.teardown_appcontext(close_db)

        @self.app.before_request
        def authenticate_test_user():
            g.language = session.get("simpleoffice_language", "de")
            username = session.get("username")
            g.user = {
                "id": 1, "username": username, "is_admin": False, "is_disabled": False,
            } if username else None

        self.app.add_url_rule("/inventory", endpoint="inventory.index", view_func=lambda: "inventory")
        self.app.add_url_rule(
            "/inventory/item/<object_id>", endpoint="inventory.item_detail",
            view_func=lambda object_id: "item",
        )
        self.app.before_request(protect_browser_mutation)
        self.app.register_blueprint(library_blueprint)
        self.client = self.app.test_client()
        with self.client.session_transaction() as state:
            state["username"] = "reader"
            state["_csrf_token"] = "scan-session-csrf"
        self.location = LibraryStore(self.root).create_location("Regal A", "reader")
        self.book = ObjectStore(self.root).create(
            {"name": "A Book", "type": "book", "identifier": "9780306406157"},
            "reader",
        )

    def post_session(self, action, **values):
        return self.client.post(
            "/library/scan-session",
            data={"_csrf_token": "scan-session-csrf", "action": action, **values},
        )

    def start(self):
        response = self.post_session("start", location_id=self.location["location_id"])
        self.assertEqual(200, response.status_code)
        return response.json["session"]

    def assign(self, scan_session, code="9780306406157", scan_id="scan-1"):
        return self.client.post(
            "/library/assign",
            data={
                "_csrf_token": "scan-session-csrf",
                "book_code": code,
                "location_id": self.location["location_id"],
                "scan_session_id": scan_session["session_id"],
                "scan_id": scan_id,
            },
        )

    def test_ambiguous_isbn_requires_explicit_owned_copy_choice(self):
        from app.library.routes import assign_object_to_location
        lib, objects = LibraryStore(self.root), ObjectStore(self.root)
        second = objects.create({"name": "Second synthetic book", "type": "book",
                                 "identifier": "9780306406157"}, "reader")
        foreign = objects.create({"name": "Foreign private copy", "type": "book",
                                  "identifier": "9780306406157"}, "other")
        first_shelf = lib.create_location("Regal B", "reader")
        second_shelf = lib.create_location("Regal C", "reader")
        foreign_shelf = lib.create_location("Foreign private shelf", "other")
        with self.app.app_context():
            for item, shelf, actor in ((self.book, first_shelf, "reader"), (second, second_shelf, "reader"),
                                        (foreign, foreign_shelf, "other")):
                assign_object_to_location(item["object_id"], shelf["location_id"], actor, root=self.root)
        ids = (self.book["object_id"], second["object_id"], foreign["object_id"])
        before = {key: lib.assignment(key) for key in ids}
        scan_session = self.start()
        for language in ("de", "en"):
            with self.subTest(language=language):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = language
                response = self.assign(scan_session)
                self.assertEqual(409, response.status_code)
                self.assertTrue(response.json["ambiguous"])
                self.assertEqual(set(ids[:2]), {row["object_id"] for row in response.json["choices"]})
                self.assertNotIn(foreign["object_id"], response.get_data(as_text=True))
                self.assertNotIn("Foreign private shelf", response.get_data(as_text=True))
                self.assertEqual(before, {key: lib.assignment(key) for key in ids})
                self.assertEqual(0, self.client.get("/library/scan-session").json["session"]["total"])
        form = {"_csrf_token": "scan-session-csrf", "book_code": "9780306406157",
                "location_id": self.location["location_id"], "scan_session_id": scan_session["session_id"],
                "scan_id": "scan-1", "selected_copy_id": foreign["object_id"]}
        forbidden = self.client.post("/library/assign", data=form)
        self.assertEqual(409, forbidden.status_code)
        self.assertEqual(before, {key: lib.assignment(key) for key in ids})
        form["selected_copy_id"] = second["object_id"]
        response = self.client.post("/library/assign", data=form)
        self.assertEqual(200, response.status_code)
        self.assertEqual(second["object_id"], response.json["object_id"])
        self.assertEqual(self.location["location_id"], lib.assignment(second["object_id"])["location_id"])
        self.assertEqual(before[ids[0]], lib.assignment(ids[0]))
        self.assertEqual(before[ids[2]], lib.assignment(ids[2]))
        self.assertEqual(1, response.json["scan_session"]["assigned"])
        replay = self.client.post("/library/assign", data=form)
        self.assertTrue(replay.json["replayed"])
        self.assertEqual(1, replay.json["scan_session"]["total"])

    def test_shared_isbn_can_still_use_individual_object_code(self):
        second = ObjectStore(self.root).create({"name": "Another synthetic copy", "type": "book",
                                               "identifier": "9780306406157"}, "reader")
        response = self.assign(self.start(), code=second["object_id"])
        self.assertEqual(200, response.status_code)
        self.assertEqual(second["object_id"], response.json["object_id"])
        self.assertIsNone(LibraryStore(self.root).assignment(self.book["object_id"]))

    def test_session_survives_requests_and_records_assignment(self):
        scan_session = self.start()
        response = self.assign(scan_session)
        self.assertEqual(200, response.status_code)
        self.assertEqual(1, response.json["scan_session"]["assigned"])

        restored = self.client.get("/library/scan-session")
        self.assertEqual(200, restored.status_code)
        self.assertEqual(scan_session["session_id"], restored.json["session"]["session_id"])
        self.assertEqual("no-store", restored.headers["Cache-Control"])

    def test_repeated_scan_request_is_idempotent(self):
        scan_session = self.start()
        self.assertEqual(200, self.assign(scan_session).status_code)
        repeated = self.assign(scan_session)
        self.assertEqual(200, repeated.status_code)
        self.assertTrue(repeated.json["replayed"])
        self.assertEqual(1, repeated.json["scan_session"]["total"])

    def test_missing_book_is_recorded_without_creating_an_object(self):
        scan_session = self.start()
        response = self.assign(scan_session, code="9780000000000")
        self.assertEqual(404, response.status_code)
        self.assertTrue(response.json["not_found"])
        self.assertEqual(1, response.json["scan_session"]["missing"])
        self.assertEqual(1, len(ObjectStore(self.root).objects("A Book")))

    def test_missing_replay_keeps_capture_url_and_count(self):
        session = self.start()
        first = self.assign(session, code="9780000000000")
        repeated = self.assign(session, code="9780000000000")
        self.assertEqual(404, first.status_code)
        self.assertEqual(404, repeated.status_code)
        self.assertTrue(repeated.json["replayed"])
        self.assertTrue(repeated.json["not_found"])
        self.assertEqual(first.json["capture_url"], repeated.json["capture_url"])
        self.assertEqual(1, repeated.json["scan_session"]["total"])
        self.assertNotIn("request_fingerprint", first.json["scan_session"]["recent"][0])
        self.assertNotIn("request_fingerprint", repeated.json["scan_session"]["recent"][0])
        self.assertNotIn("request_fingerprint", self.client.get("/library/scan-session").json["session"]["recent"][0])
        self.assertIsNone(LibraryStore(self.root).assignment(self.book["object_id"]))

    def test_replay_with_different_input_is_not_success(self):
        session = self.start()
        self.assertEqual(200, self.assign(session).status_code)
        repeated = self.assign(session, code="9780000000000")
        self.assertEqual(409, repeated.status_code)
        self.assertFalse(repeated.json["ok"])
        self.assertTrue(repeated.json["replay_unknown"])
        self.assertNotIn("capture_url", repeated.json)
        self.assertEqual(1, repeated.json["scan_session"]["total"])

    def test_failed_assignment_replay_is_not_success(self):
        from unittest.mock import patch
        scan_session = self.start()
        with patch("app.library.scan_routes.assign_object_to_location", side_effect=ValueError("fixture")) as assign:
            first = self.assign(scan_session)
            repeated = self.assign(scan_session)
            self.assertEqual(1, assign.call_count)
        self.assertEqual(400, first.status_code)
        self.assertEqual(400, repeated.status_code)
        self.assertFalse(repeated.json["ok"])
        self.assertTrue(repeated.json["replayed"])
        self.assertEqual(1, repeated.json["scan_session"]["errors"])
        self.assertEqual(1, repeated.json["scan_session"]["total"])

    def test_old_ack_without_recent_result_remains_unknown(self):
        from app.library.scan_sessions import MAX_RECENT_SCANS, ScanSessionStore
        scan_session = self.start()
        self.assertEqual(200, self.assign(scan_session).status_code)
        sessions = ScanSessionStore(self.root)
        for i in range(MAX_RECENT_SCANS):
            sessions.record("reader", session_id=scan_session["session_id"],
                            scan_id=f"other-{i}", location_id=self.location["location_id"],
                            outcome="missing")
        repeated = self.assign(scan_session)
        self.assertEqual(409, repeated.status_code)
        self.assertTrue(repeated.json["replay_unknown"])
        self.assertFalse(repeated.json["ok"])
        self.assertEqual(1 + MAX_RECENT_SCANS, repeated.json["scan_session"]["total"])

    def test_malformed_legacy_recent_result_is_unknown_not_success(self):
        from unittest.mock import patch
        scan_session = self.start()
        self.assertEqual(200, self.assign(scan_session).status_code)
        with patch("app.library.scan_sessions.ScanSessionStore.get", return_value={
            **scan_session, "processed_scan_ids": ["scan-1"], "recent": ["legacy-invalid"],
        }):
            checked = self.client.get("/library/scan-session")
            self.assertEqual(200, checked.status_code)
            self.assertEqual([], checked.json["session"]["recent"])
            repeated = self.assign(scan_session)
            self.assertEqual(409, repeated.status_code)
            self.assertTrue(repeated.json["replay_unknown"])
            self.assertFalse(repeated.json["ok"])

    def test_scan_errors_follow_the_selected_interface_language(self):
        with self.client.session_transaction() as state:
            state["simpleoffice_language"] = "en"

        missing = self.assign({"session_id": "invalid"})
        self.assertEqual(409, missing.status_code)
        self.assertEqual(
            "The scan session is inactive or belongs to another location.",
            missing.json["error"],
        )

        scan_session = self.start()
        not_found = self.assign(scan_session, code="9780000000000")
        self.assertEqual(404, not_found.status_code)
        self.assertEqual("This book is not in the inventory yet.", not_found.json["error"])

    def test_scan_errors_remain_german_for_german_sessions(self):
        response = self.assign({"session_id": "invalid"})
        self.assertEqual(409, response.status_code)
        self.assertEqual(
            "Scan-Sitzung ist nicht aktiv oder gehört zu einem anderen Standort.",
            response.json["error"],
        )

    def test_paused_session_rejects_assignment_before_mutation(self):
        scan_session = self.start()
        self.assertEqual(200, self.post_session("pause").status_code)
        response = self.assign(scan_session)
        self.assertEqual(409, response.status_code)
        self.assertIsNone(LibraryStore(self.root).assignment(self.book["object_id"]))
        self.assertEqual("active", self.post_session("resume").json["session"]["status"])

    def test_session_is_bound_to_authenticated_user(self):
        self.start()
        with self.client.session_transaction() as state:
            state["username"] = "other-reader"
        response = self.client.get("/library/scan-session")
        self.assertEqual(200, response.status_code)
        self.assertIsNone(response.json["session"])

    def test_post_requires_csrf_and_finish_removes_progress(self):
        rejected = self.client.post(
            "/library/scan-session",
            data={"action": "start", "location_id": self.location["location_id"]},
        )
        self.assertEqual(403, rejected.status_code)
        self.start()
        self.assertEqual(200, self.post_session("finish").status_code)
        self.assertIsNone(self.client.get("/library/scan-session").json["session"])


if __name__ == "__main__":
    unittest.main()
