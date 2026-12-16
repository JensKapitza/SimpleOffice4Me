import re
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
from werkzeug.security import generate_password_hash

from app import app
from app import db as database
from app.feature_index import SECTIONS, _page_url


class FeatureIndexTest(unittest.TestCase):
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
            for username, admin in (("index-admin", 1), ("index-reader", 0)):
                self.users[username] = db.execute(
                    "INSERT INTO user(username,password,is_admin,created_at,updated_at) "
                    "VALUES (?,?,?,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                    (username, generate_password_hash("synthetische-passphrase"), admin),
                ).lastrowid
            db.commit()
        self.client = app.test_client()

    def login(self, username):
        with self.client.session_transaction() as state:
            state["user_id"] = self.users[username]
            state["simpleoffice_language"] = "de"

    def read_index(self):
        response = self.client.get("/funktionen")
        self.assertEqual(200, response.status_code)
        self.assertIn("no-store", response.headers["Cache-Control"])
        return BeautifulSoup(response.data, "html.parser").find("main")

    def test_requires_login_and_dashboard_links_to_index(self):
        self.assertEqual("/auth/login", urlsplit(self.client.get("/funktionen").location).path)
        self.login("index-admin")
        page = BeautifulSoup(self.client.get("/documents/dashboard").data, "html.parser")
        self.assertIsNotNone(page.select_one('main a[href="/funktionen"]'))

    def test_catalogue_targets_are_buildable_local_get_pages(self):
        with app.test_request_context("/funktionen"):
            for _, _, links in SECTIONS:
                for link in links:
                    with self.subTest(endpoint=link.endpoint, args=link.arguments):
                        target = _page_url(link)
                        self.assertIsNotNone(target)
                        self.assertEqual("", urlsplit(target).netloc)

    def test_every_static_menu_page_has_a_catalogue_destination(self):
        nav = (Path(__file__).resolve().parents[1] / "templates/documents/nav.html").read_text(encoding="utf-8")
        menu_pages = set(re.findall(r"<a [^>]+href=\"{{ url_for\('([a-zA-Z0-9._]+)'", nav))
        menu_pages.discard("feature_index.index")
        catalogue = {link.endpoint for _, _, links in SECTIONS for link in links}
        self.assertTrue(menu_pages, "main navigation must have page links")
        self.assertEqual(set(), menu_pages - catalogue)

    def test_direct_links_include_exact_section_and_clock_view(self):
        self.login("index-admin")
        index = self.read_index()
        targets = {a.get_text(strip=True): a["href"] for a in index.select("a[href]")}
        self.assertEqual("/personnel?pwa=clock", targets["Stempeluhr"])
        self.assertEqual("bulk-scan", urlsplit(targets["Massen-Scan"]).fragment)
        self.assertEqual("/documents/accounting/receipts", targets["EÜR-Belege"])
        self.assertEqual(200, self.client.get(targets["Dokumentensuche"]).status_code)

    def test_denied_function_is_marked_but_not_linked_and_direct_access_is_denied(self):
        self.login("index-reader")
        with app.app_context():
            db = database.get_db()
            db.execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES (?,?,0,CURRENT_TIMESTAMP)",
                       (self.users["index-reader"], "documents"))
            db.commit()
        index = self.read_index()
        for name, target in (("Dokumentensuche", "/documents/search"), ("Benutzerverwaltung", "/admin/users")):
            with self.subTest(name=name):
                row = next(item for item in index.select("li") if name in item.get_text(" ", strip=True))
                self.assertIn("Kein Zugriff", row.get_text(" ", strip=True))
                self.assertIsNone(row.find("a"))
                self.assertEqual(403, self.client.get(target).status_code)
        self.assertIsNotNone(index.select_one('a[href="/personnel?pwa=clock"]'))
