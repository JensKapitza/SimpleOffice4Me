"""Blackbox: storage locations move with their whole subtree (Issue #1111, P1)."""
from __future__ import annotations

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from bs4 import BeautifulSoup

from app import app
from app import db as database
from app.library.store import LibraryStore
from app.object_store import ObjectStore


class LibraryLocationMoveHttpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.saved = {key: app.config.get(key) for key in ("DATABASE", "DOCUMENT_ROOT", "TESTING", "TEST_CSRF_PROTECTION")}
        app.config.update(
            TESTING=True, TEST_CSRF_PROTECTION=False,
            DATABASE=str(base / "users.sqlite"), DOCUMENT_ROOT=str(base / "documents"),
        )
        with app.app_context():
            database.ensure_auth_database()
        self.client = app.test_client()
        self.client.post("/auth/register", data={"username": "mover", "password": "mover-password-123"})
        self.client.post("/auth/login", data={"username": "mover", "password": "mover-password-123"})
        self.root = base / "documents"
        store = LibraryStore(self.root)
        self.house = store.create_location("Haus", "mover")
        self.room = store.create_location("Raum", "mover", parent_id=self.house["location_id"])
        self.box = store.create_location("Kiste", "mover", parent_id=self.room["location_id"])
        self.inner = store.create_location("Innenfach", "mover", parent_id=self.box["location_id"])
        self.other_room = store.create_location("Anderer Raum", "mover", parent_id=self.house["location_id"])
        objects = ObjectStore(self.root)
        self.book_in_box = objects.create(
            {"name": "Box Book", "type": "book", "identifier": "9783000000001"}, "mover")
        self.book_in_inner = objects.create(
            {"name": "Inner Book", "type": "book", "identifier": "9783000000002"}, "mover")
        store.assign(self.book_in_box["object_id"], self.box["location_id"], "mover")
        store.assign(self.book_in_inner["object_id"], self.inner["location_id"], "mover")

    def tearDown(self):
        app.config.update(self.saved)

    def book_path(self, identifier):
        response = self.client.get("/library/find", query_string={"q": identifier})
        self.assertEqual(200, response.status_code)
        return response.get_json()["location_path"]

    def test_move_box_refreshes_recursive_paths(self):
        self.assertEqual("Haus / Raum / Kiste", self.book_path("9783000000001"))
        response = self.client.post(
            f"/library/locations/{self.box['location_id']}/move",
            json={"parent_id": self.other_room["code"]},
        )
        self.assertEqual(200, response.status_code)
        body = response.get_json()
        self.assertTrue(body["ok"])
        self.assertEqual("Haus / Anderer Raum / Kiste", body["path"])
        self.assertEqual([], body["failed"])
        self.assertIn(self.book_in_box["object_id"], body["remirrored"])
        self.assertIn(self.book_in_inner["object_id"], body["remirrored"])
        self.assertEqual("Haus / Anderer Raum / Kiste", self.book_path("9783000000001"))
        self.assertEqual("Haus / Anderer Raum / Kiste / Innenfach", self.book_path("9783000000002"))
        resolve = self.client.get(
            "/library/locations/resolve", query_string={"code": self.inner["code"]})
        self.assertEqual("Haus / Anderer Raum / Kiste / Innenfach", resolve.get_json()["path"])

    def test_moving_a_nested_box_keeps_scan_actor_and_dated_hold_on_exact_copy(self):
        store = LibraryStore(self.root)
        objects = ObjectStore(self.root)
        edition = "3b8ea511-2906-4b6c-a2c2-66e46a27b34a"
        fields = {"library_edition_id": edition}
        chosen = objects.create({"name": "Atlas", "type": "book", "identifier": "ATLAS-A",
                                 "fields": fields, "location": "Haus / Raum / Kiste / Innenfach"}, "intake")
        sibling = objects.create({"name": "Atlas", "type": "book", "identifier": "ATLAS-B",
                                  "fields": fields, "location": "Haus / Raum"}, "intake")
        due = (date.today() + timedelta(days=3)).isoformat()
        placement = store.assign(chosen["object_id"], self.inner["location_id"], "intake",
                                 scanned="ATLAS-A", return_date=due)
        untouched = store.assign(sibling["object_id"], self.room["location_id"], "intake", scanned="ATLAS-B")
        before = store._read()
        response = self.client.post(f"/library/locations/{self.box['location_id']}/move",
                                    json={"parent_id": self.other_room["location_id"]})
        self.assertEqual(200, response.status_code)
        self.assertEqual([], response.json["failed"])
        new_path = "Haus / Anderer Raum / Kiste / Innenfach"
        self.assertEqual(placement, store.assignment(chosen["object_id"]))
        self.assertEqual(untouched, store.assignment(sibling["object_id"]))
        after = store._read()
        self.assertEqual(before["assignments"], after["assignments"])
        new_events = after["events"][len(before["events"]):]
        self.assertIn("location_moved", {row["kind"] for row in new_events})
        self.assertNotIn("object_assigned", {row["kind"] for row in new_events})
        self.assertEqual(new_path, self.book_path("ATLAS-A"))
        self.assertEqual("Haus / Raum", self.book_path("ATLAS-B"))
        holds = self.client.get("/library/temporary-holds", query_string={"today": due}).json["holds"]
        self.assertEqual([(chosen["object_id"], due, "intake")],
                         [(row["object_id"], row["return_date"], row["assigned_by"]) for row in holds])
        page = self.client.get("/documents/objects", query_string={"view": "table", "q": new_path})
        self.assertEqual(200, page.status_code)
        rows = BeautifulSoup(page.data, "html.parser")
        self.assertIsNotNone(rows.select_one(f'a[href="/documents/objects/{chosen["object_id"]}"]'))
        self.assertIsNone(rows.select_one(f'a[href="/documents/objects/{sibling["object_id"]}"]'))

    def test_nfc_lookup_of_identical_books_follows_the_moved_box_without_rebooking(self):
        store = LibraryStore(self.root)
        objects = ObjectStore(self.root)
        name = "Testatlas"
        selected = objects.create({"type": "book", "name": name, "location": "Haus / Raum / Kiste",
                                   "fields": {"nfc_id": "04-A1-B2-C3"}}, "mover")
        sibling = objects.create({"type": "book", "name": name, "location": "Haus / Raum",
                                  "fields": {"nfc_id": "04-A1-B2-D4"}}, "mover")
        selected_id, sibling_id = selected["object_id"], sibling["object_id"]
        store.assign(selected_id, self.box["location_id"], "mover", scanned="04A1B2C3")
        store.assign(sibling_id, self.room["location_id"], "mover", scanned="04A1B2D4")

        def lookup(uid):
            answer = self.client.post("/inventory/nfc-find", json={"uid": uid})
            self.assertEqual(200, answer.status_code)
            self.assertEqual("private, no-store", answer.headers["Cache-Control"])
            hit, = answer.json["matches"]
            return hit["object_id"], hit["location"]

        self.assertEqual((selected_id, "Haus / Raum / Kiste"), lookup("04:a1:b2:c3"))
        before = store._read()
        move = self.client.post(f"/library/locations/{self.box['location_id']}/move",
                                json={"parent_id": self.other_room["location_id"]})
        self.assertEqual(200, move.status_code)
        after_move = store._read()
        self.assertEqual(before["assignments"], after_move["assignments"])
        self.assertEqual((selected_id, "Haus / Anderer Raum / Kiste"), lookup("04:a1:b2:c3"))
        self.assertEqual((sibling_id, "Haus / Raum"), lookup("04a1b2d4"))
        result = self.client.post("/inventory/nfc-find", json={"uid": "04A1B2C4"})
        self.assertEqual({"matches": [], "limited": False}, result.json)
        self.assertEqual(after_move, store._read())

    def test_move_into_own_descendant_is_rejected(self):
        response = self.client.post(
            f"/library/locations/{self.room['location_id']}/move",
            json={"parent_id": self.inner["location_id"]},
        )
        self.assertEqual(400, response.status_code)
        self.assertIn("eigenen Unterstandort", response.get_json()["error"])
        self.assertEqual("Haus / Raum / Kiste", self.book_path("9783000000001"))
        self.assertEqual("Haus / Raum / Kiste / Innenfach", self.book_path("9783000000002"))

    def test_move_validates_target_location_and_login(self):
        unknown_target = self.client.post(
            f"/library/locations/{self.box['location_id']}/move",
            json={"parent_id": "LIB-L9999"},
        )
        self.assertEqual(400, unknown_target.status_code)
        unknown_location = self.client.post(
            "/library/locations/00000000-0000-0000-0000-000000000000/move",
            json={"parent_id": self.room["location_id"]},
        )
        self.assertEqual(404, unknown_location.status_code)
        anonymous = app.test_client()
        denied = anonymous.post(
            f"/library/locations/{self.box['location_id']}/move",
            json={"parent_id": self.room["location_id"]}, follow_redirects=False,
        )
        self.assertIn(denied.status_code, (302, 303))

    def test_move_to_top_level_and_self_move(self):
        top = self.client.post(
            f"/library/locations/{self.box['location_id']}/move", json={"parent_id": ""})
        self.assertEqual(200, top.status_code)
        self.assertEqual("Kiste", top.get_json()["path"])
        self.assertEqual("Kiste / Innenfach", self.book_path("9783000000002"))
        itself = self.client.post(
            f"/library/locations/{self.box['location_id']}/move",
            json={"parent_id": self.box["location_id"]},
        )
        self.assertEqual(400, itself.status_code)
        self.assertIn("in sich selbst", itself.get_json()["error"])

    def test_move_form_is_visible_on_library_page(self):
        response = self.client.get("/library")
        self.assertEqual(200, response.status_code)
        html = response.get_data(as_text=True)
        self.assertIn("data-library-move", html)
        self.assertIn(f"/library/locations/{self.box['location_id']}/move", html)
        self.assertIn(self.other_room["code"], html)


if __name__ == "__main__":
    unittest.main()
