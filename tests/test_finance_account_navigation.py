"""Finance overview navigation without new banking actions."""
import os
import unittest

from bs4 import BeautifulSoup
from werkzeug.security import generate_password_hash

from app import app, db
from app.finance_store import FinanceStore
from tests.http_api_fixture import PublicHttpTestCase


OVERVIEW = "/documents/business/bookkeeping/finances"


class FinanceAccountNavigationTest(PublicHttpTestCase):
    def test_account_jump_is_distinct_from_source_profiles_and_retains_import(self):
        store = FinanceStore(app.config["DOCUMENT_ROOT"])
        own = store.create_account({"name": "Eigenes Testkonto"}, "owner")
        other = store.create_account({"name": "Fremdes Testkonto"}, "other")
        selected = {"account_id": own["account_id"], "booking_from": "2026-10-01",
                    "booking_to": "2026-10-31"}
        before = store.accounts("owner")
        for lang, label, title in (("de", "Bankkonten und Buchungen", "Konten"),
                                   ("en", "Bank accounts and bookings", "Accounts")):
            with self.subTest(lang=lang):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = lang
                response = self.client.get(OVERVIEW, query_string=selected)
                self.assertEqual(200, response.status_code)
                dom = BeautifulSoup(response.data, "html.parser")
                link = dom.select_one("a[data-finance-account-jump]")
                self.assertIsNotNone(link)
                self.assertEqual(label, link.get_text(strip=True))
                self.assertEqual("#finance-accounts-heading", link["href"])
                heading = dom.select("#finance-accounts-heading")
                self.assertEqual(1, len(heading))
                self.assertEqual("h2", heading[0].name)
                self.assertEqual("-1", heading[0]["tabindex"])
                self.assertEqual(title, heading[0].get_text(strip=True))
                self.assertIsNotNone(dom.select_one('a[href$="/source-profiles"]'))
                self.assertIsNotNone(dom.select_one("form[action$='/statements/preview'] input[type=file]"))
                account = dom.select_one("#finance-accounts a[aria-current=true]")
                self.assertIn(own["name"], account.get_text(strip=True))
                self.assertNotIn(other["name"], response.get_data(as_text=True))
                self.assertEqual(before, store.accounts("owner"))
                self.assertEqual([], store.bank_transactions(own["account_id"], "owner"))

    def test_empty_account_list_and_denied_finance_access(self):
        empty = self.client.get(OVERVIEW)
        self.assertEqual(200, empty.status_code)
        dom = BeautifulSoup(empty.data, "html.parser")
        self.assertIsNotNone(dom.select_one("a[data-finance-account-jump]"))
        self.assertIsNotNone(dom.select_one("#finance-accounts-heading"))
        other = app.test_client()
        with app.app_context():
            connection = db.get_db()
            connection.execute(
                "INSERT INTO user(username,password,is_admin,created_at,updated_at) "
                "VALUES(?,?,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                ("denied", generate_password_hash("test-only-api-password")),
            )
            connection.execute(
                "INSERT INTO user_permission(user_id,feature,enabled,updated_at) "
                "SELECT id,'contacts',0,CURRENT_TIMESTAMP FROM user WHERE username='denied'"
            )
            connection.commit()
        self._login(other, "denied")
        denied = other.get(OVERVIEW)
        self.assertEqual(403, denied.status_code)
        self.assertNotIn(b"data-finance-account-jump", denied.data)


@unittest.skipUnless(os.environ.get("SIMPLEOFFICE_FINANCE_SCAN_BROWSER") == "1",
                     "run on the prepared Chromium runner")
class FinanceAccountNavigationBrowserTest(PublicHttpTestCase):
    def test_account_jump_by_keyboard_at_mobile_and_desktop(self):
        import threading
        from urllib.parse import parse_qs, urlencode, urlsplit

        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        store = FinanceStore(app.config["DOCUMENT_ROOT"])
        own = store.create_account({"name": "Eigenes Testkonto"}, "owner")
        other = store.create_account({"name": "Fremdes Testkonto"}, "other")
        selected = {"account_id": own["account_id"], "booking_from": "2026-10-01",
                    "booking_to": "2026-10-31"}
        before = store.accounts("owner")
        with self.client.session_transaction() as state:
            state["simpleoffice_language"] = "de"
        server = make_server("127.0.0.1", 0, app, threaded=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def stop_server():
            server.shutdown()
            thread.join(timeout=5)
            server.server_close()

        self.addCleanup(stop_server)
        base = f"http://127.0.0.1:{server.server_port}"
        name = app.config.get("SESSION_COOKIE_NAME", "session")
        cookie = self.client.get_cookie(name)
        self.assertIsNotNone(cookie)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ.get("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH") or None)
            try:
                for width in (390, 1280):
                    with self.subTest(width=width):
                        context = browser.new_context(viewport={"width": width, "height": 850})
                        try:
                            context.add_cookies([{"name": name, "value": cookie.value, "url": base}])
                            page = context.new_page()
                            page.goto(base + OVERVIEW + "?" + urlencode(selected))
                            jump = page.get_by_role("link", name="Bankkonten und Buchungen", exact=True)
                            expect(jump).to_be_visible()
                            jump.focus()
                            expect(jump).to_be_focused()
                            page.keyboard.press("Enter")
                            heading = page.get_by_role("heading", name="Konten", exact=True)
                            expect(heading).to_be_in_viewport()
                            expect(heading).to_be_focused()
                            self.assertEqual("finance-accounts-heading", urlsplit(page.url).fragment)
                            self.assertEqual({key: [value] for key, value in selected.items()},
                                             parse_qs(urlsplit(page.url).query))
                            page.keyboard.press("Tab")
                            own_link = page.locator("#finance-accounts a[aria-current=true]")
                            expect(own_link).to_be_focused()
                            expect(own_link).to_contain_text(own["name"])
                            expect(page.locator("#finance-accounts")).not_to_contain_text(other["name"])
                            expect(page.locator("form[action$='/statements/preview'] input[type=file]")).to_have_count(1)
                            expect(page.locator("a[href$='/source-profiles']")).to_have_count(1)
                        finally:
                            context.close()
            finally:
                browser.close()
        self.assertEqual(before, store.accounts("owner"))
        self.assertEqual([], store.bank_transactions(own["account_id"], "owner"))
