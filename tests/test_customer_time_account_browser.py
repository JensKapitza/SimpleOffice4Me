"""Practical browser workflow for a synthetic monthly time entitlement."""
import importlib.util
import tempfile
import threading
import unittest
from pathlib import Path

from werkzeug.serving import make_server

from app import app
from app.contact_store import ContactStore
from app.db import ensure_auth_database


@unittest.skipUnless(importlib.util.find_spec("playwright"), "install the optional web-export extra")
class CustomerTimeBrowserTest(unittest.TestCase):
    def test_create_book_reopen_and_carry_in_narrow_and_wide_viewports(self):
        from playwright.sync_api import expect, sync_playwright

        with tempfile.TemporaryDirectory() as work:
            saved = {k: app.config.get(k) for k in ("DATABASE", "DOCUMENT_ROOT", "TESTING", "TEST_CSRF_PROTECTION")}
            self.addCleanup(app.config.update, saved)
            root = Path(work) / "documents"
            app.config.update(TESTING=True, TEST_CSRF_PROTECTION=False, DATABASE=str(Path(work) / "users.sqlite"), DOCUMENT_ROOT=str(root))
            with app.app_context():
                ensure_auth_database()
            client = app.test_client()
            credentials = {"username": "test-browser", "password": "synthetic-browser-password"}
            client.post("/auth/register", data=credentials)
            client.post("/auth/login", data=credentials)
            with client.session_transaction() as session:
                session["simpleoffice_language"] = "de"
            contact = ContactStore(root).upsert({"display_name": "TEST Vertragszeit"}, "test-browser")
            cookie_name = app.config.get("SESSION_COOKIE_NAME", "session")
            cookie = client.get_cookie(cookie_name)
            self.assertIsNotNone(cookie)
            app.config["TEST_CSRF_PROTECTION"] = True
            server = make_server("127.0.0.1", 0, app, threaded=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_port}"
            billing = f"{base}/documents/business/contacts/{contact['contact_id']}/billing"
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch()
                    try:
                        context = browser.new_context(viewport={"width": 1024, "height": 576}, service_workers="block")
                        context.add_cookies([{"name": cookie_name, "value": cookie.value, "url": base}])
                        page = context.new_page()
                        page.goto(billing)
                        page.get_by_role("link", name="Vertragszeitkonto").click()
                        page.locator("#new-month").fill("2026-12")
                        page.locator("#allocation").fill("36:00")
                        page.locator("#cadence").select_option("15")
                        page.get_by_role("button", name="Kontingent speichern").click()
                        expect(page.locator("#time-allocation")).to_have_text("36:00")
                        page.locator("#service-date").fill("2026-12-31")
                        page.locator("#duration").fill("33:15")
                        page.locator("#reference").fill("TEST-2026-12-31-remote")
                        description = "TEST 31.12.2026 Remote-Support\n" + "Längerer synthetischer Tätigkeitstext. " * 12
                        page.locator("#description").fill(description)
                        # Keyboard focus goes from reference to multiline description, then Save.
                        page.locator("#description").press("Tab")
                        expect(page.get_by_role("button", name="Zeit speichern")).to_be_focused()
                        page.get_by_role("button", name="Zeit speichern").press("Enter")
                        expect(page.locator("#time-remaining")).to_have_text("2:45")
                        expect(page.locator("#time-entries article .text-break").first).to_have_text(description)
                        for width, height in ((1024, 576), (1440, 900)):
                            page.set_viewport_size({"width": width, "height": height})
                            page.reload()
                            expect(page.locator("#time-usage")).to_have_text("33:15")
                            self.assertTrue(page.locator("main").evaluate("node => node.scrollWidth <= node.clientWidth + 1"))
                            self.assertTrue(page.locator("#description").evaluate("node => node.clientWidth > 300"))
                        page.locator("#allocation").fill("6:00")
                        page.locator("#rollover").select_option("carry")
                        page.get_by_role("button", name="Periode schließen und Folgemonat eröffnen").click()
                        expect(page.locator("#time-carry")).to_have_text("2:45")
                        expect(page.locator("#time-remaining")).to_have_text("8:45")
                        page.locator("#period-select").select_option("2026-12")
                        page.get_by_role("button", name="Anzeigen", exact=True).click()
                        expect(page.locator("#time-remaining")).to_have_text("2:45")
                        expect(page.locator("#duration")).to_have_count(0)
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join(timeout=5)
