"""Hosted Chromium acceptance for configuring a private scan template."""
import importlib.util
import json
import os
import threading
import unittest
from pathlib import Path

from werkzeug.serving import make_server

from app import app, db
from app.finance_scan_profiles import FolderScanProfiles
from tests import http_api_fixture
from tests.finance_scan_fixtures import sample_pdf

_SCAN = "/documents/business/bookkeeping/finances/statements/scan-sample"


@unittest.skipUnless(os.environ.get("SIMPLEOFFICE_FINANCE_SCAN_BROWSER") == "1"
                     and importlib.util.find_spec("playwright"), "run on the prepared Chromium runner")
class FinanceScanBrowserTests(http_api_fixture.PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        self.server = make_server("127.0.0.1", 0, app, threaded=True)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        name = app.config.get("SESSION_COOKIE_NAME", "session")
        cookie = self.client.get_cookie(name)
        self.assertIsNotNone(cookie)
        self.cookie = {"name": name, "value": cookie.value, "url": self.base}

    def stop_server(self):
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.server.server_close()

    def test_mobile_and_desktop_group_export_and_private_folder_save(self):
        from playwright.sync_api import expect, sync_playwright

        chromium = os.environ.get("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH") or None
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=chromium)
            try:
                for width in (390, 1250):
                    with self.subTest(width=width):
                        context = browser.new_context(viewport={"width": width, "height": 850})
                        try:
                            context.add_cookies([self.cookie])
                            page = context.new_page()
                            page.goto(self.base + _SCAN)
                            self._check_sample(page, width, expect)
                        finally:
                            context.close()
            finally:
                browser.close()

    def _check_sample(self, page, width, expect):
        upload = page.locator("#scan-sample")
        upload.set_input_files({"name": "sample.pdf", "mimeType": "application/pdf", "buffer": sample_pdf()})
        page.locator("form").filter(has=upload).locator("button[type=submit]").click()
        result = page.locator("#scan-sample-result")
        expect(result).to_be_visible(timeout=20_000)
        expect(result.locator("svg image")).to_be_visible()
        choices = result.locator("[data-scan-line]")
        expect(choices).to_have_count(3)
        merge = result.locator("[data-scan-merge]")

        def merge_first_two():
            for index in range(2):
                line = choices.nth(index)
                # The HTML starts disabled until the deferred editor is ready.
                expect(line).to_be_enabled()
                line.focus()
                expect(line).to_be_focused()
                line.press("Space")
                expect(line).to_be_checked()
            merge.click()
            expect(result.locator("[data-scan-selected-overlay] rect")).to_have_count(2)

        merge_first_two()
        with page.expect_download() as downloaded:
            result.locator("[data-scan-export]").click()
        file = downloaded.value.path()
        exported = json.loads(file.read_text())
        self.assertEqual(len(exported["groups"]), 1)
        self.assertEqual(len(exported["groups"][0]["lines"]), 2)
        self.assertNotIn("Sensitive-looking", file.read_text())
        result.locator("[data-scan-undo]").click()
        expect(result.locator("[data-scan-selected-overlay] rect")).to_have_count(0)
        expect(choices.first).to_be_enabled()
        merge_first_two()
        expected_regions = result.locator("[data-scan-layout-region]").evaluate_all(
            "(nodes) => nodes.map(n => ({kind: n.dataset.kind, bounds: JSON.parse(n.dataset.bounds)}))"
        )
        self.assertIn("booking_table", [region["kind"] for region in expected_regions])
        label = f"Synthetic intake {width}"
        result.locator("#scan-new-folder").fill(label)
        result.locator("[data-scan-save-button]").click()
        expect(page.locator("main")).to_contain_text(label + " · v1")

        with app.app_context():
            actor_id = db.get_db().execute("SELECT id FROM user WHERE username=?", ("owner",)).fetchone()[0]
        scope = f"user:{actor_id}"
        profiles = FolderScanProfiles(Path(app.config["DOCUMENT_ROOT"]))
        folder, = (target for target in profiles.targets(scope) if target.label == label)
        saved = profiles.read(scope, folder.folder_id, folder.folder_id, version=1)
        self.assertIsNotNone(saved)
        self.assertEqual(saved.layout, {**exported, "regions": expected_regions})
        self.assertNotIn("Sensitive-looking", json.dumps(saved.layout))
        self.assertNotIn("K-001", json.dumps(saved.layout))

        comparison = page.locator("#scan-compare-folder")
        comparison.select_option(value=folder.folder_id)
        upload.set_input_files({"name": "new.pdf", "mimeType": "application/pdf", "buffer": sample_pdf(shift=36)})
        page.locator("form").filter(has=upload).locator("button[type=submit]").click()
        matches = page.locator("[data-scan-template-comparison]")
        expect(matches).to_contain_text(label + " · v1")
        expect(matches.locator("li")).to_have_count(1)
        expect(matches.locator("li")).to_contain_text("4, 5")
        show_match = matches.locator("[data-scan-show-match]")
        expect(page.locator("[data-scan-match-overlay]")).to_be_hidden()
        show_match.focus()
        show_match.press("Enter")
        expect(page.locator("#scan-page-preview")).to_be_focused()
        expect(page.locator("[data-scan-match-status]")).to_contain_text("4, 5")
        visible = page.locator("[data-scan-match-overlay]:visible")
        expect(visible.locator("rect:visible")).to_have_count(2)
        expect(page.locator("[data-scan-selected-overlay] rect")).to_have_count(0)
        self.assertEqual(profiles.read(scope, folder.folder_id, folder.folder_id), saved)
