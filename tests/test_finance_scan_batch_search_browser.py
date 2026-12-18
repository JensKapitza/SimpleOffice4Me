"""Keyboard acceptance for selecting two old, same-name saved statement PDFs."""
import importlib.util
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from app import app, db
from app.document_store import DocumentStore
from app.finance_scan_profiles import FolderScanProfiles
from app.finance_store import FinanceStore
from tests.http_api_fixture import PublicHttpTestCase
from tests.test_finance_scan_batch_http import URL, pdf


@unittest.skipUnless(os.environ.get("SIMPLEOFFICE_FINANCE_SCAN_BROWSER") == "1"
                     and importlib.util.find_spec("playwright"), "run on the prepared Chromium runner")
class OlderStatementSearchBrowserTests(PublicHttpTestCase):
    def test_mobile_search_keeps_first_old_pdf_when_finding_second(self):
        from playwright.sync_api import expect, sync_playwright
        from tests.test_inventory_work_hub_browser import app_origin

        with self.client.session_transaction() as session:
            session["simpleoffice_language"] = "de"
        with app.app_context():
            actor_id = db.get_db().execute("SELECT id FROM user WHERE username=?", ("owner",)).fetchone()[0]
        root = Path(app.config["DOCUMENT_ROOT"])
        owner = f"user:{actor_id}"
        profiles = FolderScanProfiles(root)
        folder = profiles.create_target(owner, "Testvorlage")
        profile = profiles.save(owner, folder.folder_id, folder.folder_id, {
            "version": 2, "statement": {
                "booking_band": [.30, .60],
                "columns": {"date": [.05, .24], "purpose": [.25, .65], "amount": [.67, .91]},
                "folio": [.68, .05, .96, .14],
            },
        }, expected_version=0)
        account = FinanceStore(root).create_account({"name": "Testkonto"}, "owner")
        store = DocumentStore(root)
        documents = []
        for i, subfolder in enumerate(("Archiv-Nord", "Archiv-Sued"), 1):
            item = store.import_upload(pdf(i), "Alt-Auszug.pdf", "owner")
            documents.append(store.move_document(item["document_id"], subfolder, "owner"))
        tokens = [f"{doc['document_id']}:{doc['sha256']}" for doc in documents]
        shell = {"documents": [], "has_next": True}
        cookie_name = app.config["SESSION_COOKIE_NAME"]
        cookie = self.client.get_cookie(cookie_name)
        with patch("app.finance_scan_batch_web.DocumentStore.document_page", return_value=shell), \
                app_origin(drain_requests=True) as origin, sync_playwright() as pw:
            executable = os.getenv("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH") or None
            browser = pw.chromium.launch(executable_path=executable)
            try:
                context = browser.new_context(viewport={"width": 390, "height": 850})
                context.add_cookies([{"name": cookie_name, "value": cookie.value, "url": origin}])
                page = context.new_page()
                page.goto(origin + URL)
                expect(page.locator("#batch-source-intro")).to_contain_text(
                    "Suche hier nach Dateiname oder Ordner, auch für ältere Auszüge."
                )
                page.locator("#batch-account").select_option(account["account_id"])
                key = f"{folder.folder_id}:{profile.version}:{profile.digest}"
                page.locator("#batch-profile").select_option(key)
                page.locator("#batch-number").fill("Test-01")
                page.locator("#batch-month").fill("2026-11")
                for i, folder_name in enumerate(("Archiv-Nord", "Archiv-Sued")):
                    page.locator("#batch-document-search").fill(folder_name)
                    page.get_by_role("button", name="PDFs suchen").press("Enter")
                    expect(page.locator("#batch-document-search-result")).to_contain_text("Passende PDFs: 1")
                    expect(page.locator("#batch-review-title")).to_have_count(0)
                    page.locator(f"#batch-src-{i}").select_option(tokens[i])
                    expect(page.locator("#batch-src-0")).to_have_value(tokens[0])
                    expect(page.locator("#batch-profile")).to_have_value(key)
                    expect(page.locator("#batch-account")).to_have_value(account["account_id"])
                page.locator("#batch-confirmed").press("Space")
                page.get_by_role("button", name="Vorschau öffnen").press("Enter")
                for doc in documents:
                    link = page.get_by_role("link", name=doc["last_path"])
                    expect(link).to_have_attribute("href", f"/documents/{doc['document_id']}")
            finally:
                browser.close()
