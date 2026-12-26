"""The recovery control is rendered on the actual library page, with a read-only status endpoint."""
from pathlib import Path

from bs4 import BeautifulSoup
from app import app
from app.library.store import LibraryStore
from app.object_store import ObjectStore
from tests.http_api_fixture import PublicHttpTestCase


class LibraryScanRecoveryHttpTests(PublicHttpTestCase):
    def test_recovery_button_and_authoritative_status_read_preserve_exact_assignment(self):
        root = Path(app.config["DOCUMENT_ROOT"])
        location = LibraryStore(root).create_location("Synthetic shelf", "owner")
        book = ObjectStore(root).create(
            {"name": "Synthetic book A", "type": "book", "identifier": "9780306406157"}, "owner",
        )
        for language, label in (("de", "Sitzungsstatus prüfen"), ("en", "Check session status")):
            with self.client.session_transaction() as state:
                state["simpleoffice_language"] = language
            response = self.client.get("/library")
            self.assertEqual(200, response.status_code)
            markup = BeautifulSoup(response.data, "html.parser")
            button = markup.select_one("#bulk-session-recovery")
            self.assertEqual(label, button.get_text(strip=True))
            self.assertEqual("button", button["type"])
            self.assertTrue(button.has_attr("hidden"))
            self.assertIsNotNone(markup.select_one("#bulk-session-status[aria-live='polite'][tabindex='-1']"))

        headers = self._csrf_headers(self.client, "/library")
        url = "/library/scan-session"
        start = self.client.post(url, data={"action": "start", "location_id": location["location_id"]}, headers=headers)
        self.assertEqual(200, start.status_code)
        session = start.json["session"]
        assigned = self.client.post("/library/assign", data={
            "book_code": "9780306406157", "location_id": location["location_id"],
            "scan_session_id": session["session_id"], "scan_id": "fixture-assignment-a",
        }, headers=headers)
        self.assertEqual(200, assigned.status_code)
        before = self.client.get(url).json["session"]
        self.assertEqual(1, before["assigned"])
        self.assertEqual(1, before["total"])
        paused = self.client.post(url, data={"action": "pause"}, headers=headers)
        self.assertEqual(200, paused.status_code)
        first = self.client.get(url).json["session"]
        second = self.client.get(url).json["session"]
        self.assertEqual(paused.json["session"], first)
        self.assertEqual(first, second)
        self.assertEqual("paused", first["status"])
        self.assertEqual(1, first["total"])
        self.assertEqual(1, first["assigned"])
        finished = self.client.post(url, data={"action": "finish"}, headers=headers)
        self.assertEqual(200, finished.status_code)
        self.assertIsNone(self.client.get(url).json["session"])
        self.assertIsNone(self.client.get(url).json["session"])
        self.assertEqual(location["location_id"], LibraryStore(root).assignment(book["object_id"])["location_id"])
