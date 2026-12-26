"""Public library page contracts for metadata and location filters."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app import app
from app import db as database

from app.library.store import LibraryStore
from app.object_store import ObjectStore


class LibraryMetadataFiltersHttpTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        saved = {key: app.config.get(key) for key in ("TESTING", "DATABASE", "DOCUMENT_ROOT")}
        self.addCleanup(lambda: app.config.update(saved))
        app.config.update(
            TESTING=True,
            DATABASE=str(self.root / "users.sqlite3"),
            DOCUMENT_ROOT=str(self.root),
        )
        with app.app_context():
            database.ensure_auth_database()
            db = database.get_db()
            db.execute(
                "INSERT INTO user(username,password,is_admin) VALUES('filter-reader','unused',1)"
            )
            db.commit()
            self.user_id = db.execute(
                "SELECT id FROM user WHERE username='filter-reader'"
            ).fetchone()["id"]
        self.client = app.test_client()
        with self.client.session_transaction() as state:
            state["user_id"] = self.user_id
            state["_csrf_token"] = "library-filter-csrf-token"

        self.objects = ObjectStore(self.root)
        self.library = LibraryStore(self.root)
        self.history = self.library.create_location("History", "reader")
        self.fiction = self.library.create_location("Fiction", "reader")
        self.target = self.objects.create(
            {
                "name": "Harbor Atlas",
                "type": "book",
                "identifier": "9780000000001",
                "fields": {"authors": "Maya Rivers", "genre": "History"},
            },
            "reader",
        )
        self.same_location_other_genre = self.objects.create(
            {
                "name": "Night Letters",
                "type": "book",
                "fields": {"authors": "Maya Rivers", "genre": "Fiction"},
            },
            "reader",
        )
        self.other_location = self.objects.create(
            {
                "name": "Old Maps",
                "type": "book",
                "fields": {"authors": "Ari Stone", "genre": "History"},
            },
            "reader",
        )
        self.library.assign(self.target["object_id"], self.history["location_id"], "reader")
        self.library.assign(self.same_location_other_genre["object_id"], self.history["location_id"], "reader")
        self.library.assign(self.other_location["object_id"], self.fiction["location_id"], "reader")

    def test_bulk_scan_entry_uses_ui_language_without_translating_location(self):
        from bs4 import BeautifulSoup
        expected = {
            "de": ("Sitzung starten", "Pause", "Fortsetzen", "Abschließen",
                   "Sitzung wird geladen…", "Aktives Regal", "Nächstes Buch", "Scannen", "Mögliche Lagerorte"),
            "en": ("Start session", "Pause", "Resume", "Finish", "Loading session…",
                   "Active shelf", "Next book", "Scan", "Possible locations"),
        }
        for language, labels in expected.items():
            with self.subTest(language=language):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = language
                response = self.client.get("/library", query_string={"location": self.history["location_id"]})
                self.assertEqual(200, response.status_code)
                page = BeautifulSoup(response.data, "html.parser")
                selectors = ("#bulk-session-start", "#bulk-session-pause", "#bulk-session-resume",
                             "#bulk-session-finish", "#bulk-session-status", "label[for=bulk-location]",
                             "label[for=bulk-book-code]", "#bulk-scan-book")
                for selector, label in zip(selectors, labels[:-1], strict=True):
                    self.assertEqual(label, page.select_one(selector).get_text(" ", strip=True))
                self.assertEqual(labels[-1], page.select_one("#bulk-location-choices")["aria-label"])
                option = page.select_one("#bulk-location option[selected]")
                self.assertEqual(self.history["location_id"], option["value"])
                self.assertIn("History", option.get_text(" ", strip=True))
                self.assertEqual(self.history["code"], option["data-code"])

    def test_bulk_scan_direct_links_follow_saved_language_without_starting_session(self):
        from bs4 import BeautifulSoup
        expected = {
            "de": ("Massen-Scan starten", "Fotoeingang", "Kamera starten", "3 · Ein Regal voller Bücher erfassen"),
            "en": ("Start bulk scan", "Photo inbox", "Start camera", "3 · Scan a shelf of books"),
        }
        for language, labels in expected.items():
            with self.subTest(language=language):
                # Exercise the existing language-switch action, then drop the
                # session hint: the selected language must come from the saved account.
                switched = self.client.post("/documents/settings/language", data={
                    "language": language, "_csrf_token": "library-filter-csrf-token",
                })
                self.assertEqual(302, switched.status_code)
                with self.client.session_transaction() as state:
                    state.pop("simpleoffice_language", None)
                response = self.client.get("/library", query_string={"location": self.history["location_id"]})
                self.assertEqual(200, response.status_code)
                page = BeautifulSoup(response.data, "html.parser")
                self.assertEqual(language, page.html["lang"])
                link = page.select_one('a[href="#bulk-scan"]')
                photo = page.select_one('main a[href="/inventory/capture"]')
                camera = page.select_one('#bulk-scan button[data-scan-target="bulk-book-code"]')
                for action, label in zip((link, photo, camera), labels[:3], strict=True):
                    self.assertIsNotNone(action)
                    self.assertEqual(label, action.get_text(" ", strip=True))
                    self.assertIsNone(action.select_one('i[class*="fa-"]'))
                self.assertEqual(labels[3], page.select_one("#bulk-scan .card-header").get_text(" ", strip=True))
                self.assertEqual(self.history["location_id"], page.select_one("#bulk-location option[selected]")["value"])
                status = self.client.get("/library/scan-session")
                self.assertEqual(200, status.status_code)
                self.assertIsNone(status.json["session"], "Opening the page never starts a scan session")
                self.assertEqual(200, self.client.get(photo["href"]).status_code)
                returned = self.client.get("/library", query_string={"location": self.history["location_id"]})
                page = BeautifulSoup(returned.data, "html.parser")
                self.assertEqual(language, page.html["lang"])
                self.assertEqual(self.history["code"], page.select_one("#bulk-location option[selected]")["data-code"])

    def test_german_scan_links_survive_real_login_in_a_fresh_browser(self):
        from bs4 import BeautifulSoup
        from unittest.mock import patch
        from app.password_security import hash_password

        password = "test-only-library-language"
        with app.app_context():
            db = database.get_db()
            db.execute("UPDATE user SET password=? WHERE id=?", (hash_password(password), self.user_id))
            db.commit()

        headers = {"Accept-Language": "en-US,en;q=0.9"}

        def csrf(client, path):
            page = client.get(path, headers=headers)
            self.assertEqual(200, page.status_code)
            return BeautifulSoup(page.data, "html.parser").select_one('meta[name="csrf-token"]')["content"]

        def login(client):
            response = client.post("/auth/login", headers=headers, data={
                "username": "filter-reader", "password": password,
                "_csrf_token": csrf(client, "/auth/login"),
            })
            self.assertEqual(302, response.status_code)

        def assert_german_library(client):
            response = client.get("/library", headers=headers,
                                  query_string={"location": self.history["location_id"]})
            self.assertEqual(200, response.status_code)
            page = BeautifulSoup(response.data, "html.parser")
            self.assertEqual("de", page.html["lang"])
            self.assertEqual("Massen-Scan starten", page.select_one('a[href="#bulk-scan"]').get_text(" ", strip=True))
            self.assertEqual("Fotoeingang", page.select_one('main a[href="/inventory/capture"]').get_text(" ", strip=True))
            self.assertEqual("Kamera starten", page.select_one('#bulk-scan button[data-scan-target="bulk-book-code"]').get_text(" ", strip=True))
            shelf = page.select_one("#bulk-location option[selected]")
            self.assertEqual(self.history["location_id"], shelf["value"])
            self.assertEqual(self.history["code"], shelf["data-code"])
            self.assertIn("History", shelf.get_text(" ", strip=True))
            self.assertIsNone(client.get("/library/scan-session").json["session"])

        with patch.dict(app.config, {"TEST_CSRF_PROTECTION": True}):
            first = app.test_client()
            login(first)
            switched = first.post("/documents/settings/language", headers=headers, data={
                "language": "de-DE", "_csrf_token": csrf(first, "/documents/settings"),
            })
            self.assertEqual(302, switched.status_code)
            assert_german_library(first)
            logged_out = first.post("/auth/logout", headers=headers, data={"_csrf_token": csrf(first, "/documents/settings")})
            self.assertEqual(302, logged_out.status_code)
            # New browser without the old session cookie: English browser
            # language must not override this account's explicit German choice.
            fresh = app.test_client()
            login(fresh)
            assert_german_library(fresh)
            invalid = fresh.post("/documents/settings/language", headers={
                **headers, "X-SimpleOffice-Language-Reload": "1",
            }, data={"language": "xx-XX", "_csrf_token": csrf(fresh, "/documents/settings")})
            self.assertEqual(400, invalid.status_code)
            assert_german_library(fresh)

    def test_combined_author_genre_and_location_filters_limit_visible_and_selectable_books(self):
        response = self.client.get(
            "/library",
            query_string={
                "author": "rivers",
                "genre": "history",
                "location": self.history["location_id"],
            },
        )

        self.assertEqual(200, response.status_code)
        body = response.get_data(as_text=True)
        self.assertIn("Harbor Atlas", body)
        self.assertNotIn("Night Letters", body)
        self.assertNotIn("Old Maps", body)
        self.assertIn(f'value="{self.target["object_id"]}"', body)
        self.assertIn('name="author" value="rivers"', body)
        self.assertIn('name="genre" value="history"', body)

    def test_free_text_search_combines_with_author_filter(self):
        response = self.client.get(
            "/library",
            query_string={"q": "9780000000001", "author": "Rivers"},
        )

        self.assertEqual(200, response.status_code)
        body = response.get_data(as_text=True)
        self.assertIn("Harbor Atlas", body)
        self.assertNotIn("Night Letters", body)
        self.assertNotIn("Old Maps", body)

    def test_search_finds_saved_isbn_field_in_both_notations(self):
        self.objects.create({
            "name": "Mathematical Shore",
            "type": "book",
            "fields": {"isbn": "0-306-40615-2"},
        }, "reader")
        self.objects.create({
            "name": "Other Edition",
            "type": "book",
            "fields": {"isbn": "9780306406164"},
        }, "reader")
        for query in ("9780306406157", "0-306-40615-2"):
            with self.subTest(query=query):
                r = self.client.get("/library", query_string={"q": query})
                self.assertEqual(200, r.status_code)
                self.assertIn(b"Mathematical Shore", r.data)
                self.assertNotIn(b"Other Edition", r.data)
        invalid = self.client.get("/library", query_string={"q": "9780306406156"})
        self.assertNotIn(b"Mathematical Shore", invalid.data)

    def test_filter_controls_submit_to_the_library_page_not_an_export_endpoint(self):
        response = self.client.get("/library")

        self.assertEqual(200, response.status_code)
        body = response.get_data(as_text=True)
        self.assertIn('<form method="get" action="/library">', body)
        self.assertIn('id="apply-library-filters" type="submit">Filtern</button>', body)
        self.assertIn('href="/library">Filter zurücksetzen</a>', body)
        self.assertIn('formaction="/library/export/books.csv">CSV</button>', body)

    def test_csv_export_uses_active_filters_when_nothing_is_selected(self):
        response = self.client.get(
            "/library/export/books.csv",
            query_string={
                "author": "rivers",
                "genre": "history",
                "location": self.history["location_id"],
            },
        )

        self.assertEqual(200, response.status_code)
        body = response.get_data(as_text=True)
        self.assertIn("Harbor Atlas", body)
        self.assertNotIn("Night Letters", body)
        self.assertNotIn("Old Maps", body)

    def test_csv_export_with_filters_that_match_no_books_does_not_export_the_entire_library(self):
        response = self.client.get(
            "/library/export/books.csv",
            query_string={"author": "no such author"},
        )

        self.assertEqual(200, response.status_code)
        body = response.get_data(as_text=True)
        self.assertIn("ID,Titel,ISBN", body)
        self.assertNotIn("Harbor Atlas", body)
        self.assertNotIn("Night Letters", body)
        self.assertNotIn("Old Maps", body)

    def test_csv_export_explicit_selection_takes_precedence_over_active_filters(self):
        response = self.client.get(
            "/library/export/books.csv",
            query_string={
                "object_id": self.target["object_id"],
                "author": "no such author",
            },
        )

        self.assertEqual(200, response.status_code)
        body = response.get_data(as_text=True)
        self.assertIn("Harbor Atlas", body)
        self.assertNotIn("Night Letters", body)
        self.assertNotIn("Old Maps", body)


if __name__ == "__main__":
    unittest.main()
