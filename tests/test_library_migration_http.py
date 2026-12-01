"""HTTP contract for generic CSV mapping and explicit, replay-safe import."""
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from flask import Flask, g, session

from app import db as database
from app.library.migration_csv import CsvMigrationError
from app.library.routes import bp
from app.object_store import ObjectStore
from app.security_controls import protect_browser_mutation
from tests.test_library_migration_csv import BOOKS, MAPPING


class LibraryMigrationHttpTests(unittest.TestCase):
    PATH = "/library/import/books.csv"
    CSRF = "copy-csv-test-session-token-1234567890"
    OTHER_CSRF = "other-csv-test-session-token-1234567890"

    def setUp(self):
        location = TemporaryDirectory()
        self.addCleanup(location.cleanup)
        self.root = Path(location.name)
        self.app = Flask(__name__)
        self.app.config.update(TESTING=True, TEST_CSRF_PROTECTION=True, DOCUMENT_ROOT=str(self.root),
                               DATABASE=str(self.root / "users.sqlite3"), SECRET_KEY="test-migration-123")
        with self.app.app_context():
            database.ensure_auth_database()

        @self.app.before_request
        def identify_user():
            g.language = session.get("simpleoffice_language", "de")
            if username := session.get("username"):
                g.user = {"id": 1, "username": username, "is_admin": session.get("admin", True),
                          "is_disabled": False}
            else:
                g.user = None

        self.app.add_url_rule("/login", endpoint="auth.login", view_func=lambda: "login")
        self.app.before_request(protect_browser_mutation)
        self.app.register_blueprint(bp)
        self.client = self._session()
        self.objects = ObjectStore(self.root)

    def _session(self, token=CSRF, admin=True, language="de"):
        client = self.app.test_client()
        with client.session_transaction() as state:
            state.update(username="admin", admin=admin, _csrf_token=token, simpleoffice_language=language)
        return client

    def test_import_page_uses_selected_english_language_and_shows_limits(self):
        with patch("app.library.migration_routes.render_template",
                   return_value='data-language="en" 10000 rows Read columns') as render:
            response = self._session(language="en").get(self.PATH)
        self.assertEqual(200, response.status_code)
        page = response.get_data(as_text=True)
        self.assertIn('data-language="en"', page)
        self.assertTrue(render.call_args.kwargs["english"])
        self.assertEqual(10000, render.call_args.kwargs["max_rows"])

    def _post(self, action, *, content=BOOKS, client=None, csrf=CSRF, **overrides):
        data = {"action": action, "delimiter": "comma", "source": "books", "mapping": json.dumps(MAPPING),
                "file": (io.BytesIO(content), "books.csv"), **overrides}
        if csrf:
            data["_csrf_token"] = csrf
        return (self.client if client is None else client).post(self.PATH, data=data)

    def test_headers_preview_commit_and_actual_replay(self):
        headers = self._post("headers")
        self.assertEqual(200, headers.status_code)
        self.assertIn("printed_title", headers.get_json()["headers"])
        self.assertFalse(self.objects.directory.exists())
        preview = self._post("preview")
        self.assertEqual(200, preview.status_code)
        self.assertEqual("no-store", preview.headers.get("Cache-Control"))
        readout = preview.get_json()
        self.assertEqual(3, readout["summary"]["new"])
        self.assertEqual("Unser Atlas", readout["rows"][0]["values"]["handwritten_title"])
        self.assertFalse(self.objects.directory.exists())

        token = readout["token"]
        without_confirmation = self._post("commit", preview_token=token)
        self.assertEqual(400, without_confirmation.status_code)
        self.assertFalse(self.objects.directory.exists())
        commit = self._post("commit", preview_token=token, confirm="1")
        self.assertEqual(200, commit.status_code)
        self.assertEqual(3, commit.get_json()["summary"]["created"])
        rows = list(self.objects.iter_owned_inventory("admin"))
        self.assertEqual(3, len(rows))
        self.assertEqual({"R-01", "R-07", "R-12"}, {item["fields"]["library_location_code"] for item in rows})
        replay = self._post("commit", preview_token=token, confirm="1")
        self.assertEqual(200, replay.status_code)
        self.assertEqual(3, replay.get_json()["summary"]["already_imported"])
        self.assertEqual(3, len(list(self.objects.iter_owned_inventory("admin"))))

    def test_confirm_is_bound_to_exact_file_mapping_source_and_login_session(self):
        token = self._post("preview").get_json()["token"]
        for opts in (
            {"content": BOOKS + b"\n"},
            {"mapping": json.dumps({**MAPPING, "title": "handwritten_title"})},
            {"source": "other-books"},
            {"client": self._session(self.OTHER_CSRF), "csrf": self.OTHER_CSRF},
            {"preview_token": token + "bad"},
        ):
            with self.subTest(changed=tuple(opts)):
                arguments = {"preview_token": token, "confirm": "1", **opts}
                response = self._post("commit", **arguments)
                self.assertEqual(409, response.status_code)
                self.assertEqual("preview_required", response.get_json()["error"])
        self.assertFalse(self.objects.directory.exists())

    def test_admin_role_and_csrf_required_before_processing(self):
        forbidden = self._post("preview", client=self._session(admin=False))
        self.assertEqual(403, forbidden.status_code)
        token = self._post("preview").get_json()["token"]
        rejected = self._post("commit", csrf=None, preview_token=token, confirm="1")
        self.assertIn(rejected.status_code, (400, 403))
        self.assertFalse(self.objects.directory.exists())

    def test_internal_parser_exception_details_are_not_reflected(self):
        with patch("app.library.migration_routes.csv_headers",
                   side_effect=CsvMigrationError("private parser details")):
            response = self._post("headers")
        self.assertEqual(400, response.status_code)
        self.assertEqual("import_failed", response.get_json()["error"])
        self.assertNotIn("private parser details", response.get_data(as_text=True))

    def test_conflicting_input_only_accepts_explicit_valid_only_mode(self):
        dataset = BOOKS + b"fixture-01,Conflicting,,,,\n"
        preview = self._post("preview", content=dataset).get_json()
        self.assertTrue(preview["requires_valid_only"])
        self.assertEqual(2, preview["summary"]["conflicting_source_key"])
        token = preview["token"]
        response = self._post("commit", content=dataset, preview_token=token, confirm="1")
        self.assertEqual(400, response.status_code)
        self.assertEqual("confirm_valid_only", response.get_json()["error"])
        self.assertEqual(0, len(list(self.objects.iter_owned_inventory("admin"))))
        accepted = self._post("commit", content=dataset, preview_token=token, confirm="1", valid_only="1")
        self.assertEqual((200, 2), (accepted.status_code, accepted.get_json()["summary"]["created"]))

    def test_existing_csv_export_can_be_read_as_a_separate_collection(self):
        token = self._post("preview").get_json()["token"]
        self.assertEqual(200, self._post("commit", preview_token=token, confirm="1").status_code)
        exported = self.client.get("/library/export/books.csv")
        self.assertEqual(200, exported.status_code)
        content = exported.get_data()
        mapping = json.dumps({"copy_key": "ID", "title": "Titel", "isbn": "ISBN",
                              "location": "Standort", "shelf_code": "Regalcode"})
        args = {"content": content, "mapping": mapping, "source": "round-trip"}
        preview = self._post("preview", **args).get_json()
        self.assertEqual(3, preview["summary"]["new"])
        self.assertEqual(3, self._post("commit", preview_token=preview["token"], confirm="1", **args)
                         .get_json()["summary"]["created"])
        self.assertEqual(6, len(list(self.objects.iter_owned_inventory("admin"))))
