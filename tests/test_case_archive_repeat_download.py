"""Case original download stays repeatable on the same form."""
import io
import os
import unittest
from zipfile import ZipFile

from bs4 import BeautifulSoup

from app import app
from app.document_store import DocumentStore
from tests.http_api_fixture import PublicHttpTestCase


URL = "/documents/case-files"


class CaseArchiveRepeatDownloadTest(PublicHttpTestCase):
    def test_existing_read_only_archive_form_can_be_used_twice(self):
        store = DocumentStore(app.config["DOCUMENT_ROOT"])
        original = store.import_upload(io.BytesIO(b"synthetic original"), "original.txt", "owner")
        created = self.client.post(URL, data={"title": "Repeat download"},
                                   headers=self._csrf_headers(self.client, URL))
        self.assertEqual(303, created.status_code)
        case_url = created.location
        headers = self._csrf_headers(self.client, case_url)
        linked = self.client.post(case_url + "/documents",
                                  data={"action": "add", "document_ids": original["document_id"]},
                                  headers=headers)
        self.assertEqual(303, linked.status_code)
        page = self.client.get(case_url)
        dom = BeautifulSoup(page.data, "html.parser")
        archive = dom.select_one('form[action$="/archive"]')
        upload = dom.select_one('form[enctype="multipart/form-data"]')
        self.assertIsNotNone(archive)
        self.assertIsNotNone(upload)
        from app.document_case_archive import ZIP_SLOT

        self._register(self.client, "stranger")
        stranger = app.test_client()
        self._login(stranger, "stranger")
        denied_headers = self._csrf_headers(stranger, URL)
        self.assertEqual(404, stranger.post(archive["action"], data={"download": "1"}, headers=denied_headers).status_code)
        self.assertIn(self.client.post(archive["action"], data={"download": "1"}).status_code, (400, 403))
        self.assertTrue(ZIP_SLOT.acquire(blocking=False))
        try:
            self.assertEqual(503, self.client.post(archive["action"], data={"download": "1"}, headers=headers).status_code)
        finally:
            ZIP_SLOT.release()
        for _ in range(2):
            response = self.client.post(archive["action"], data={"_csrf_token": archive.select_one('input[name="_csrf_token"]')["value"]}, headers=headers)
            self.assertEqual(200, response.status_code)
            with ZipFile(io.BytesIO(response.data)) as content:
                self.assertEqual(["original.txt"], content.namelist())
                self.assertEqual(b"synthetic original", content.read("original.txt"))
            response.close()
        self.assertEqual([original["document_id"]], [record["document_id"] for record in store.list_documents()])
        self.assertEqual("true", archive.get("data-allow-multiple-submit"))
        self.assertNotEqual("true", upload.get("data-allow-multiple-submit"))

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_CASE_REPEAT_BROWSER") == "1",
                         "run on the prepared Chromium runner")
    def test_same_case_zip_can_be_downloaded_twice_with_keyboard(self):
        import threading
        from urllib.parse import urlsplit

        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        store = DocumentStore(app.config["DOCUMENT_ROOT"])
        payload = b"repeat download synthetic original"
        original = store.import_upload(io.BytesIO(payload), "repeat.txt", "owner")
        created = self.client.post(URL, data={"title": "Repeat ZIP"},
                                   headers=self._csrf_headers(self.client, URL))
        self.assertEqual(303, created.status_code)
        case_url = created.location
        linked = self.client.post(case_url + "/documents",
                                  data={"action": "add", "document_ids": original["document_id"]},
                                  headers=self._csrf_headers(self.client, case_url))
        self.assertEqual(303, linked.status_code)
        name = app.config.get("SESSION_COOKIE_NAME", "session")
        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            origin = f"http://127.0.0.1:{server.server_port}"
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(
                        executable_path=os.environ.get("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH") or None)
                    try:
                        for width, language, label in (
                            (390, "de", "Akte als ZIP herunterladen"),
                            (1280, "en", "Download case as ZIP"),
                        ):
                            with self.subTest(width=width, language=language):
                                with self.client.session_transaction() as state:
                                    state["simpleoffice_language"] = language
                                cookie = self.client.get_cookie(name)
                                self.assertIsNotNone(cookie)
                                context = browser.new_context(viewport={"width": width, "height": 900})
                                try:
                                    context.add_cookies([{"name": name, "value": cookie.value, "url": origin}])
                                    page = context.new_page()
                                    page.goto(origin + case_url, wait_until="domcontentloaded")
                                    button = page.get_by_role("button", name=label, exact=True)
                                    expect(button).to_be_visible()
                                    for _ in range(2):
                                        expect(button).to_be_enabled()
                                        button.focus()
                                        expect(button).to_be_focused()
                                        with page.expect_download() as downloaded:
                                            button.press("Enter")
                                        with ZipFile(downloaded.value.path()) as content:
                                            self.assertEqual(["repeat.txt"], content.namelist())
                                            self.assertEqual(payload, content.read("repeat.txt"))
                                        expect(button).to_be_enabled()
                                        self.assertEqual(urlsplit(case_url).path, urlsplit(page.url).path)
                                        expect(page.locator("[data-case-member]")).to_have_count(1)
                                finally:
                                    context.close()
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join(timeout=5)
        self.assertEqual([original["document_id"]], [record["document_id"] for record in store.list_documents()])
