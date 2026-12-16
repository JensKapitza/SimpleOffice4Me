"""Browser acceptance for a neutral conflict in the authenticated flat upload."""
from __future__ import annotations

import importlib.util
import os
import re
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from werkzeug.serving import make_server

from app import app
from tests import http_api_fixture

_FILE_COMPLETED_RE = re.compile(r"(File import completed|Dateiimport abgeschlossen)")


@unittest.skipUnless(importlib.util.find_spec("playwright"), "install the web-export extra")
class InboxImportRecoveryBrowserTests(http_api_fixture.PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        self.server = make_server("127.0.0.1", 0, app, threaded=True)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"
        name = app.config.get("SESSION_COOKIE_NAME", "session")
        cookie = self.client.get_cookie(name)
        self.assertIsNotNone(cookie)
        self.browser_cookie = {"name": name, "value": cookie.value, "url": self.base_url}

    def _stop_server(self):
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.server.server_close()

    def test_flat_upload_conflict_leaves_no_confirmation_and_allows_new_file(self):
        from playwright.sync_api import expect, sync_playwright

        from app.v3_inbox_web import begin_web_inbox_upload

        failed_name = "neutral-conflict.txt"
        next_name = "different-file.txt"
        next_bytes = b"synthetic successful document"
        message = "Eingang konnte nicht eindeutig zugeordnet werden."
        root = Path(app.config["DOCUMENT_ROOT"])
        attempts = []

        def begin_inbox(config, item, actor, source_key):
            attempts.append(item.filename)
            if item.filename == failed_name:
                # Model only the adapter's neutral outcome. Use the actual HTTP
                # upload route, and do not create or inspect any other account.
                return {"item": None, "malware_status": "not_configured",
                        "error": message, "error_status": 409}
            return begin_web_inbox_upload(config, item, actor, source_key)

        chromium = os.environ.get("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH", "").strip() or None
        with (
            patch("app.documents_routes_upload.begin_web_inbox_upload", side_effect=begin_inbox),
            sync_playwright() as playwright,
        ):
            browser = playwright.chromium.launch(executable_path=chromium)
            context = browser.new_context(viewport={"width": 390, "height": 844})
            try:
                context.add_cookies([self.browser_cookie])
                page = context.new_page()
                page.goto(f"{self.base_url}/documents/")
                attempts_to_navigate = []

                def record_navigation(frame):
                    if frame == page.main_frame:
                        attempts_to_navigate.append(frame.url)

                page.on("framenavigated", record_navigation)
                pick = page.locator("#pick-document-files")
                submit = page.locator("#document-upload-form button[type=submit]")
                status = page.locator("#document-selection")
                total = page.locator("#document-import-total")
                confirmed = page.locator("#document-import-confirmed")

                def upload(name, payload):
                    with page.expect_file_chooser() as picker:
                        pick.click()
                    picker.value.set_files({"name": name, "mimeType": "text/plain", "buffer": payload})
                    with page.expect_response(
                        lambda response: response.url == f"{self.base_url}/documents/upload"
                        and response.request.method == "POST"
                    ) as pending:
                        submit.click()
                    return pending.value

                rejected = upload(failed_name, b"synthetic neutral conflict")
                self.assertEqual(409, rejected.status)
                self.assertEqual(0, rejected.json()["stored"])
                expect(status).to_be_visible()
                expect(status).to_have_attribute("role", "alert")
                expect(status).to_contain_text(message)
                expect(total).to_have_attribute("value", "0")
                expect(confirmed).to_contain_text("0 / 1")
                expect(pick).to_be_enabled()
                self.assertEqual([], attempts_to_navigate)
                self.assertEqual([failed_name], attempts)
                self.assertEqual([], list(root.rglob(failed_name)))

                accepted = upload(next_name, next_bytes)
                self.assertEqual(200, accepted.status)
                self.assertEqual(1, accepted.json()["stored"])
                expect(status).to_contain_text(_FILE_COMPLETED_RE)
                expect(confirmed).to_contain_text("1 / 1")
                stored = list(root.rglob(next_name))
                self.assertEqual([failed_name, next_name], attempts)
                self.assertEqual(1, len(stored))
                self.assertEqual(next_bytes, stored[0].read_bytes())
            finally:
                context.close()
                browser.close()
