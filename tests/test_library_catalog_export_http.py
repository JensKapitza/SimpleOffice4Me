"""Authenticated route and library page coverage for owned catalog exports."""
from bs4 import BeautifulSoup
from app.library.store import LibraryStore
from tests import test_library_migration_http
from tests.http_api_fixture import PublicHttpTestCase


class CatalogExportHttpTests(test_library_migration_http.LibraryMigrationHttpTests):
    def test_scoped_export_keeps_copies_and_does_not_change_storage(self):
        path = "/library/export/own-books.json"
        token = self._post("preview").get_json()["token"]
        self.assertEqual(self._post("commit", preview_token=token, confirm="1").status_code, 200)
        foreign = self.objects.create({"name": "OTHER_OWNER", "type": "book"}, "foreign")
        owned = list(self.objects.iter_owned_inventory("admin"))
        shelves = LibraryStore(self.root)
        home = shelves.create_location("Regal A", "admin")["location_id"]
        other = shelves.create_location("FREMDES_REGAL", "foreign")["location_id"]
        shelves.assign(owned[0]["object_id"], home, "admin")
        shelves.assign(owned[1]["object_id"], other, "admin")
        before = {str(p): p.read_bytes() for p in self.root.rglob("*.json")}
        page = self.client.get(path)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.headers["Cache-Control"], "no-store")
        self.assertEqual(page.headers["X-Content-Type-Options"], "nosniff")
        self.assertIn("attachment", page.headers["Content-Disposition"])
        body = page.get_json()
        self.assertEqual(body["version"], 2)
        self.assertEqual(len(body["books"]), 3)
        rows = {b["source_id"]: b for b in body["books"]}
        copies = [b for b in rows.values() if b["metadata"].get("isbn") == "9783161484100"]
        self.assertEqual(len(copies), 2)
        self.assertEqual(len({b["identities"]["library_copy_id"] for b in copies}), 2)
        self.assertEqual(rows[owned[0]["object_id"]]["location"], "Regal A")
        self.assertNotIn("location", rows[owned[1]["object_id"]])
        self.assertNotIn(foreign["object_id"], rows)
        self.assertNotIn("FREMDES_REGAL", page.get_data(as_text=True))
        self.assertEqual(self.client.get(path).data, page.data)
        self.assertEqual(before, {str(p): p.read_bytes() for p in self.root.rglob("*.json")})
        self.assertEqual(self._session(admin=False).get(path).status_code, 403)
        self.assertEqual(self.app.test_client().get(path).status_code, 302)
        self.assertEqual(self.client.post(path, data={"_csrf_token": self.CSRF}).status_code, 405)


class CatalogExportLibraryPageTests(PublicHttpTestCase):
    def test_library_links_to_download_for_admin_only(self):
        path = "/library/export/own-books.json"
        page = self.client.get("/library")
        self.assertEqual(page.status_code, 200)
        links = BeautifulSoup(page.data, "html.parser")
        entry = links.select_one(f'a[href="{path}"]')
        self.assertIsNotNone(entry)
        self.assertRegex(entry.get_text(" ", strip=True), r"^(Eigene Bücher|Own books) \(JSON\)$")
        self.assertIsNotNone(links.select_one('a[href="/library/export/books.csv"]'))
        download = self.client.get(entry["href"])
        self.assertEqual(download.get_json(), {"version": 2, "format": "simpleoffice.library.owned-catalog",
                                                 "books": []})
        member = self.client.application.test_client()
        self._register(self.client, "member")
        self._login(member, "member")
        self.assertEqual(member.get(path).status_code, 403)
        index = member.get("/library")
        self.assertEqual(index.status_code, 200)
        self.assertIsNone(BeautifulSoup(index.data, "html.parser").select_one(f'a[href="{path}"]'))
