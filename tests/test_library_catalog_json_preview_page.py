import io
import json

from bs4 import BeautifulSoup
from app.library.catalog_json_preview import FORMAT
from tests.http_api_fixture import PublicHttpTestCase


class CatalogPreviewPageTests(PublicHttpTestCase):
    path = "/library/import/own-books.json"

    def test_from_library_to_preview_without_script_or_save(self):
        index = BeautifulSoup(self.client.get("/library").data, "html.parser")
        link = index.select_one(f'a[href="{self.path}"]')
        self.assertIsNotNone(link)
        page = self.client.get(link["href"])
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.headers["Cache-Control"], "no-store")
        doc = BeautifulSoup(page.data, "html.parser")
        form = doc.select_one("main form")
        self.assertEqual(form["enctype"], "multipart/form-data")
        csrf = form.select_one('[name="_csrf_token"]')["value"]
        books = [{"source_id": key, "title": "<b>Sicherer Titel</b>",
                  "identities": {}, "metadata": {"isbn": "9783161484100", "page_count": "<245>"}, "location": key}
                 for key in ("Regal A", "Regal B")]
        data = {"_csrf_token": csrf, "source": "probe", "file": (
            io.BytesIO(json.dumps({"format": FORMAT, "version": 3, "books": books}).encode()), "Bücher.json")}
        response = self.client.post(self.path, data=data)
        self.assertEqual(response.status_code, 200)
        result = BeautifulSoup(response.data, "html.parser").select_one('section[aria-labelledby="book-json-results"]')
        self.assertIsNotNone(result)
        self.assertIn("Regal A", result.get_text())
        self.assertIn("Regal B", result.get_text())
        self.assertIn("<b>Sicherer Titel</b>", result.get_text())
        self.assertIsNone(result.select_one("b"))
        self.assertIn("<245>", result.get_text())
        self.assertEqual(len(result.select("button, form")), 0)
        member = self.client.application.test_client()
        self._register(self.client, "member")
        self._login(member, "member")
        self.assertEqual(member.get(self.path).status_code, 403)
        index = BeautifulSoup(member.get("/library").data, "html.parser")
        self.assertIsNone(index.select_one(f'a[href="{self.path}"]'))

    def test_bad_version_or_source_explains_what_to_do(self):
        for language, source, version, help_text in (
            ("de", "probe", 77, "Version 1"),
            ("de", "kein gültiger Name", 1, "1–64 Zeichen"),
            ("en", "probe", 77, "version 1"),
            ("en", "invalid name", 1, "1–64 letters"),
        ):
            with self.subTest(language=language, source=source, version=version):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = language
                doc = BeautifulSoup(self.client.get(self.path).data, "html.parser")
                token = doc.select_one('main form [name="_csrf_token"]')["value"]
                data = {"_csrf_token": token, "source": source, "file": (
                    io.BytesIO(json.dumps({"format": FORMAT, "version": version, "books": []}).encode()), "Bücher.json")}
                response = self.client.post(self.path, data=data)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                doc = BeautifulSoup(response.data, "html.parser")
                self.assertIn(help_text, doc.select_one('main [role="alert"]').get_text())
                self.assertIsNone(doc.select_one("#book-json-results"))

    def test_explicit_form_confirm_shows_count_and_retains_two_copies(self):
        from app import app
        from app.object_store import ObjectStore

        doc = BeautifulSoup(self.client.get(self.path).data, "html.parser")
        csrf = doc.select_one('main form [name="_csrf_token"]')["value"]
        books = [{"source_id": key, "title": "Atlas example", "identities": {},
                  "metadata": {"isbn": "9783161484100"}, "location": key}
                 for key in ("Regal A", "Regal B")]
        raw = json.dumps({"format": FORMAT, "version": 1, "books": books}).encode()
        response = self.client.post(self.path, data={"_csrf_token": csrf, "source": "probe", "file": (
            io.BytesIO(raw), "Bücher.json")})
        self.assertEqual(response.status_code, 200)
        doc = BeautifulSoup(response.data, "html.parser")
        confirm = doc.select_one("#book-json-confirm-form")
        self.assertIsNotNone(confirm)
        store = ObjectStore(app.config["DOCUMENT_ROOT"])
        self.assertEqual(list(store.iter_owned_inventory("owner")), [])
        hidden = {item["name"]: item["value"] for item in confirm.select('input[type="hidden"]')}

        def submit():
            return self.client.post(self.path, data={**hidden, "approve": "1",
                                                     "file": (io.BytesIO(raw), "Bücher.json")})

        done = submit()
        self.assertEqual(done.status_code, 200)
        self.assertIn("Copies added: 2", BeautifulSoup(done.data, "html.parser").select_one(
            'section[aria-labelledby="book-json-imported"]').get_text())
        self.assertEqual({row["location"] for row in store.iter_owned_inventory("owner")}, {"Regal A", "Regal B"})
        self.assertIn("Copies added: 0", BeautifulSoup(submit().data, "html.parser").select_one(
            'section[aria-labelledby="book-json-imported"]').get_text())
