"""HTTP contracts for capturing a scanned book into its selected library shelf."""
from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import app
from app import db as database
from app.library.store import LibraryStore
from app.object_store import ObjectStore


class InventoryLibraryCaptureHttpContracts(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.document_root = root / "documents"
        keys = ("TESTING", "DATABASE", "DOCUMENT_ROOT", "TEST_CSRF_PROTECTION", "SECRET_KEY")
        saved = {key: app.config.get(key) for key in keys}
        self.addCleanup(lambda: app.config.update(saved))
        app.config.update(
            TESTING=True,
            DATABASE=str(root / "users.sqlite"),
            DOCUMENT_ROOT=str(self.document_root),
            TEST_CSRF_PROTECTION=True,
            SECRET_KEY="inventory-capture-test-secret",
        )
        with app.app_context():
            database.ensure_auth_database()
            db = database.get_db()
            db.execute("INSERT INTO user(username,password,is_admin) VALUES('capture-member','unused',0)")
            db.commit()
            self.user_id = db.execute("SELECT id FROM user WHERE username='capture-member'").fetchone()[0]
        self.client = app.test_client()
        with self.client.session_transaction() as state:
            state["user_id"] = self.user_id
            state["_csrf_token"] = "inventory-capture-csrf-token-long-enough"
        self.location = LibraryStore(self.document_root).create_location("Regal A", "capture-member")
        self.capture_token = "a" * 32

    def capture_url(self):
        return (
            "/inventory?barcode=9780131103627&book=1&library_return=1"
            f"&library_location={self.location['location_id']}"
        )

    def capture_form(self, **overrides):
        values = {
            "_csrf_token": "inventory-capture-csrf-token-long-enough",
            "library_return": "1",
            "capture_request_id": self.capture_token,
            "library_location_id": self.location["location_id"],
            "item_type": "book",
            "title": "Offline Handbuch",
            "barcode": "9780131103627",
            "isbn": "9780131103627",
        }
        values.update(overrides)
        return values

    def book_items(self):
        return [item for item in ObjectStore(self.document_root).objects() if item.get("type") == "book"]

    def test_capture_form_prefills_scanned_code_and_exposes_editable_shelf(self):
        response = self.client.get(self.capture_url())

        self.assertEqual(200, response.status_code)
        self.assertIn(b'name="barcode" value="9780131103627"', response.data)
        self.assertIn(b'name="isbn" value="9780131103627"', response.data)
        self.assertIn(b'name="library_location_id"', response.data)
        self.assertIn(self.location["location_id"].encode(), response.data)
        self.assertIn(b"Titel manuell eingeben oder Buchdaten laden", response.data)

    def test_manual_offline_capture_assigns_book_and_shows_direct_inventory_link(self):
        response = self.client.post("/inventory/items", data=self.capture_form())

        self.assertEqual(302, response.status_code)
        self.assertIn("/library?", response.location)
        item = self.book_items()[0]
        assignment = LibraryStore(self.document_root).assignment(item["object_id"])
        self.assertEqual(self.location["location_id"], assignment["location_id"])
        self.assertEqual("Offline Handbuch", item["name"])
        self.assertEqual("book", item["type"])

        listing = self.client.get(response.location)
        self.assertEqual(200, listing.status_code)
        self.assertIn(b"Offline Handbuch", listing.data)
        self.assertIn("Inventareintrag öffnen".encode("utf-8"), listing.data)
        self.assertIn(f"/inventory/{item['object_id']}".encode(), listing.data)

    def test_capture_return_link_is_read_only_and_preserves_session(self):
        from bs4 import BeautifulSoup
        from app.library.scan_sessions import ScanSessionStore

        sessions = ScanSessionStore(self.document_root)
        initial = sessions.start("capture-member", self.location["location_id"], "Regal A")
        response = self.client.post("/inventory/items", data=self.capture_form())
        self.assertEqual(302, response.status_code)
        self.assertTrue(response.location.endswith("#books"))
        self.assertEqual(initial, sessions.get("capture-member"))
        for language, label in (("de", "Zum Massen-Scan zurück"), ("en", "Return to bulk scan")):
            with self.subTest(language=language):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = language
                listing = self.client.get(response.location)
                self.assertEqual(200, listing.status_code)
                page = BeautifulSoup(listing.data, "html.parser")
                link = page.select_one("#books [data-capture-return-to-scan]")
                self.assertIsNotNone(link)
                self.assertEqual("#bulk-scan", link["href"])
                self.assertEqual(label, link.get_text(strip=True))
                self.assertEqual("-1", page.select_one("#bulk-scan")["tabindex"])
                self.assertEqual(self.location["location_id"], page.select_one("#bulk-location option[selected]")["value"])
                self.assertEqual(initial, sessions.get("capture-member"))
        self.assertEqual(1, len(self.book_items()))

    def test_original_book_title_is_marked_in_library_and_inventory(self):
        from bs4 import BeautifulSoup

        name = "Dokumente zur Zeit"
        response = self.client.post("/inventory/items", data=self.capture_form(title=name))
        self.assertEqual(302, response.status_code)
        item_id = self.book_items()[0]["object_id"]
        for language in ("de", "en"):
            with self.subTest(language=language):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = language
                for path, target in (
                    (response.location, "main summary[translate='no']"),
                    (f"/inventory/{item_id}", "main h1[translate='no']"),
                ):
                    page = self.client.get(path)
                    self.assertEqual(200, page.status_code)
                    html = BeautifulSoup(page.data, "html.parser")
                    self.assertEqual(language, html.html["lang"])
                    self.assertIn(name, [entry.get_text(strip=True) for entry in html.select(target)])
                    self.assertIsNone(html.select_one("main[translate='no']"))
                    if path == response.location:
                        checkbox = html.select_one(f'input[name="object_id"][value="{item_id}"]')
                        self.assertIsNotNone(checkbox)
                        label = checkbox.find_parent("label")
                        self.assertIsNotNone(label)
                        self.assertEqual(name, label.select_one('span[translate="no"]').get_text(strip=True))
                        suffix = "select for label or export" if language == "en" else "für Etikett oder Export auswählen"
                        self.assertEqual(f"{name} {suffix}", label.get_text(" ", strip=True))
                        title_id, action_id = checkbox["aria-labelledby"].split()
                        self.assertEqual(name, label.find(id=title_id).get_text(strip=True))
                        self.assertEqual("no", label.find(id=title_id)["translate"])
                        self.assertEqual(suffix, label.find(id=action_id).get_text(strip=True))
                        self.assertIsNone(label.find(id=action_id).get("translate"))

    def test_capture_uses_the_shelf_selected_in_the_editable_assignment_field(self):
        other = LibraryStore(self.document_root).create_location("Regal B", "capture-member")

        response = self.client.post(
            "/inventory/items",
            data=self.capture_form(library_location_id=other["location_id"]),
        )

        item = self.book_items()[0]
        assignment = LibraryStore(self.document_root).assignment(item["object_id"])
        self.assertEqual(302, response.status_code)
        self.assertEqual(other["location_id"], assignment["location_id"])
        self.assertIn(f"location={other['location_id']}", response.location)

    def test_edition_isbn_cannot_move_either_identical_copy(self):
        library = LibraryStore(self.document_root)
        second = library.create_location("Regal B", "capture-member")
        target = library.create_location("Regal C", "capture-member")
        for token, place, title in (
            ("a" * 32, self.location, "Handbuch, Exemplar A"),
            ("b" * 32, second, "Handbuch, Exemplar B"),
        ):
            response = self.client.post("/inventory/items", data=self.capture_form(
                library_location_id=place["location_id"], capture_request_id=token,
                title=title, allow_duplicate="1",
            ))
            self.assertEqual(302, response.status_code)
        books = self.book_items()
        self.assertEqual(2, len(books))
        before = {item["object_id"]: library.assignment(item["object_id"]) for item in books}

        response = self.client.post("/inventory/items", data=self.capture_form(
            library_location_id=target["location_id"], capture_request_id="c" * 32,
            response_format="json",
        ))

        self.assertEqual(before, {key: library.assignment(key) for key in before})
        self.assertEqual(409, response.status_code)
        self.assertFalse(response.json["assigned"])
        rows = {row["title"]: row for row in response.json["copies"]}
        self.assertEqual({"Regal A", "Regal B"}, {row["location"] for row in rows.values()})

        review = self.client.post("/inventory/items", data=self.capture_form(
            library_location_id=target["location_id"], capture_request_id="c" * 32,
        ))
        self.assertEqual(409, review.status_code)
        self.assertIn("Gewähltes Ziel: <strong>Regal C</strong>".encode(), review.data)
        self.assertEqual(before, {key: library.assignment(key) for key in before})
        copy_a, copy_b = (rows[f"Handbuch, Exemplar {letter}"] for letter in ("A", "B"))
        moved = self.client.post("/library/scan", data={
            "_csrf_token": "inventory-capture-csrf-token-long-enough",
            "mode": "einlagern", "target": target["location_id"], "code": f"#{copy_b['reference']}",
        }, headers={"Accept": "application/json"})
        self.assertEqual((200, copy_b["object_id"]), (moved.status_code, moved.json["object_id"]))
        self.assertEqual(target["location_id"], library.assignment(copy_b["object_id"])["location_id"])
        self.assertEqual(before[copy_a["object_id"]], library.assignment(copy_a["object_id"]))
        self.assertEqual(2, len(self.book_items()))

    def test_shelf_isbn_uses_owned_copy_not_another_actors_record(self):
        library = LibraryStore(self.document_root)
        second = library.create_location("Regal B", "capture-member")
        other = ObjectStore(self.document_root).create(
            {"name": "Unrelated personal book", "type": "book", "identifier": "9780131103627"},
            "other-owner",
        )
        self.assertEqual(302, self.client.post("/inventory/items", data=self.capture_form()).status_code)
        owned, = [item for item in self.book_items() if item["created_by"] == "capture-member"]
        response = self.client.post("/inventory/items", data=self.capture_form(
            library_location_id=second["location_id"], capture_request_id="b" * 32,
            response_format="json",
        ))
        self.assertEqual((200, owned["object_id"]), (response.status_code, response.json["object_id"]))
        self.assertNotIn(other["object_id"], response.get_data(as_text=True))
        self.assertIsNone(library.assignment(other["object_id"]))
        self.assertEqual(second["location_id"], library.assignment(owned["object_id"])["location_id"])
        self.assertEqual(2, len(self.book_items()))

    def test_same_capture_request_is_idempotent_even_when_duplicate_option_is_checked(self):
        form = self.capture_form(allow_duplicate="1")
        first = self.client.post("/inventory/items", data=form)
        second = self.client.post("/inventory/items", data=form)

        self.assertEqual(302, first.status_code)
        self.assertEqual(first.location, second.location)
        self.assertEqual(1, len(self.book_items()))
        self.assertEqual(1, len(LibraryStore(self.document_root).contents(self.location["location_id"])))

    def test_retry_completes_a_saved_book_after_the_first_shelf_assignment_fails(self):
        form = self.capture_form()
        with patch("app.library.routes.assign_object_to_location", side_effect=OSError("shelf store unavailable")):
            failed_assignment = self.client.post("/inventory/items", data=form)

        self.assertEqual(302, failed_assignment.status_code)
        item = self.book_items()[0]
        self.assertIsNone(LibraryStore(self.document_root).assignment(item["object_id"]))

        retry = self.client.post("/inventory/items", data=form)

        self.assertEqual(302, retry.status_code)
        self.assertIn("/library?", retry.location)
        self.assertEqual(1, len(self.book_items()))
        assignment = LibraryStore(self.document_root).assignment(item["object_id"])
        self.assertEqual(self.location["location_id"], assignment["location_id"])

    def test_missing_title_does_not_create_an_unnamed_book_and_keeps_capture_context(self):
        response = self.client.post("/inventory/items", data=self.capture_form(title=""))

        self.assertEqual(302, response.status_code)
        self.assertIn("library_return=1", response.location)
        self.assertEqual([], self.book_items())
        page = self.client.get(response.location)
        self.assertEqual(200, page.status_code)
        self.assertIn("Bitte vor der Übernahme einen Buchtitel eingeben".encode("utf-8"), page.data)
        self.assertIn(b'name="barcode" value="9780131103627"', page.data)

    def test_invalid_shelf_is_rejected_before_object_creation(self):
        response = self.client.post(
            "/inventory/items",
            data=self.capture_form(library_location_id="missing-location"),
        )

        self.assertEqual(302, response.status_code)
        self.assertTrue(response.location.startswith("/inventory"))
        self.assertEqual([], self.book_items())

    def test_item_validation_response_does_not_expose_internal_paths(self):
        private_path = str(Path(self.temp.name) / "private" / "inventory.json")
        with patch("app.inventory._object_fields", side_effect=ValueError(private_path)):
            response = self.client.post(
                "/inventory/items",
                data=self.capture_form(response_format="json"),
            )

        self.assertEqual(400, response.status_code)
        self.assertNotIn(private_path, response.get_data(as_text=True))
        self.assertEqual([], self.book_items())

    def test_partial_photo_and_inspection_failures_do_not_expose_paths(self):
        private_path = str(Path(self.temp.name) / "private" / "inventory.json")
        form = self.capture_form(
            response_format="json",
            photo=(io.BytesIO(b"synthetic photo"), "photo.jpg"),
            inspection_name="Annual check",
            inspection_due="2026-12-01",
        )
        with (
            patch(
                "app.inventory.InventoryEnrichmentStore.save_photo",
                side_effect=OSError(private_path),
            ),
            patch(
                "app.inventory._inspection_input",
                return_value={"name": "Annual check", "due": "2026-12-01"},
            ),
            patch("app.inventory._create_inspection_task", side_effect=OSError(private_path)),
        ):
            response = self.client.post("/inventory/items", data=form)

        self.assertEqual(200, response.status_code)
        payload = response.get_json()
        self.assertTrue(payload["saved"])
        self.assertEqual(2, len(payload["notices"]))
        self.assertNotIn(private_path, response.get_data(as_text=True))
        self.assertEqual(1, len(self.book_items()))


if __name__ == "__main__":
    unittest.main()
