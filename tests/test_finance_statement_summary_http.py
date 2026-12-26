"""Owner-scoped statement interval in existing finance account list."""
import os
import unittest

from bs4 import BeautifulSoup
from app import app
from app.finance_store import FinanceStore
from tests.http_api_fixture import PublicHttpTestCase


class FinanceStatementSummaryHTTPTests(PublicHttpTestCase):
    def test_account_rows_show_period_without_source_or_balance_claim(self):
        store = FinanceStore(app.config["DOCUMENT_ROOT"])
        accounts = {name: store.create_account({"name": name}, "owner")["account_id"]
                    for name in ("Known", "Unknown", "Digital only")}
        foreign = store.create_account({"name": "Foreign fixture"}, "other")["account_id"]

        def add(account, start="", end="", actor="owner"):
            store.create_import_batch(account, {"source_type": "csv", "source_name": "secret-source.csv",
                                              "period_start": start, "period_end": end}, actor)
        add(accounts["Known"], "2026-12-01", "2026-12-31")
        add(accounts["Known"], "2026-01-01", "2026-01-31")
        add(accounts["Unknown"])
        add(foreign, "2026-08-01", "2026-08-31", actor="other")
        store.import_bank_transaction({"account_id": accounts["Digital only"], "booking_date": "2026-12-06",
                                       "amount_cents": -100, "bank_transaction_id": "digital-only"}, "owner")
        before = store.accounts("owner")
        for lang, labels in (
            ("de", ("Letzter bekannter Importzeitraum: 2026-12-01 – 2026-12-31",
                    "Importzeitraum unbekannt", "Kein Auszugsimport erfasst")),
            ("en", ("Latest known import period: 2026-12-01 – 2026-12-31",
                    "Import period unknown", "No statement import recorded")),
        ):
            with self.subTest(lang=lang):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = lang
                response = self.client.get("/documents/business/bookkeeping/finances")
                self.assertEqual(200, response.status_code)
                self.assertEqual("private, no-store", response.headers["Cache-Control"])
                dom = BeautifulSoup(response.data, "html.parser")
                rows = {}
                for row in dom.select("#finance-accounts > .list-group-item"):
                    period = row.select_one("[data-finance-statement-period]")
                    self.assertIsNotNone(period, "each visible account needs its own period status")
                    rows[row.find("strong").get_text(strip=True)] = " ".join(period.get_text(" ", strip=True).split())
                self.assertEqual(dict(zip(accounts, labels)), rows)
                self.assertNotIn("secret-source.csv", response.get_data(as_text=True))
                self.assertNotIn("2026-08-31", response.get_data(as_text=True))
                self.assertEqual(before, store.accounts("owner"))
                self.assertEqual(1, len(store.bank_transactions(accounts["Digital only"], "owner")))

    def test_missing_summary_does_not_claim_no_import(self):
        from unittest.mock import patch

        store = FinanceStore(app.config["DOCUMENT_ROOT"])
        store.create_account({"name": "Period fixture"}, "owner")
        with self.client.session_transaction() as state:
            state["simpleoffice_language"] = "de"
        with patch("app.finance_store.FinanceStore.statement_period_summaries", return_value={}):
            response = self.client.get("/documents/business/bookkeeping/finances")
        self.assertEqual(200, response.status_code)
        dom = BeautifulSoup(response.data, "html.parser")
        period = dom.select_one("[data-finance-statement-period]")
        self.assertIsNotNone(period)
        self.assertEqual("Importzeitraum unbekannt", period.get_text(strip=True))

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_STATEMENT_PERIOD_BROWSER") == "1",
                         "run on the prepared Chromium runner")
    def test_mobile_and_desktop_period_and_existing_statement_link(self):
        import threading
        from urllib.parse import parse_qs, urlsplit

        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        store = FinanceStore(app.config["DOCUMENT_ROOT"])
        own = store.create_account({"name": "Period fixture"}, "owner")["account_id"]
        other = store.create_account({"name": "Other period fixture"}, "other")["account_id"]
        for account, actor, start, end in (
            (own, "owner", "2026-12-01", "2026-12-31"),
            (other, "other", "2026-07-01", "2026-07-31"),
        ):
            store.create_import_batch(account, {"source_type": "csv", "period_start": start,
                                                "period_end": end}, actor)
        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            origin = f"http://127.0.0.1:{server.server_port}"
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(
                        executable_path=os.environ.get("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH") or None)
                    try:
                        for width, lang, label, action in (
                            (390, "de", "Letzter bekannter Importzeitraum", "Auszüge"),
                            (1280, "en", "Latest known import period", "Statements"),
                        ):
                            with self.subTest(width=width, lang=lang):
                                with self.client.session_transaction() as state:
                                    state["simpleoffice_language"] = lang
                                name = app.config.get("SESSION_COOKIE_NAME", "session")
                                cookie = self.client.get_cookie(name)
                                self.assertIsNotNone(cookie)
                                context = browser.new_context(viewport={"width": width, "height": 850})
                                try:
                                    context.add_cookies([{"name": name, "value": cookie.value, "url": origin}])
                                    page = context.new_page()
                                    page.goto(origin + "/documents/business/bookkeeping/finances")
                                    row = page.locator("#finance-accounts > .list-group-item").filter(
                                        has_text="Period fixture")
                                    period = row.locator("[data-finance-statement-period]")
                                    expect(period).to_be_visible()
                                    expect(period).to_contain_text(label)
                                    expect(period).to_contain_text("2026-12-01")
                                    expect(period).to_contain_text("2026-12-31")
                                    expect(page.locator("#finance-accounts")).not_to_contain_text("Other period fixture")
                                    link = row.get_by_role("link", name=action, exact=True)
                                    link.focus()
                                    expect(link).to_be_focused()
                                    page.keyboard.press("Enter")
                                    expect(page.locator("#statement-imports")).to_have_attribute("open", "")
                                    self.assertEqual([own], parse_qs(urlsplit(page.url).query)["account_id"])
                                    self.assertEqual("statement-imports-heading", urlsplit(page.url).fragment)
                                finally:
                                    context.close()
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join(timeout=5)
        self.assertEqual([], store.bank_transactions(own, "owner"))
