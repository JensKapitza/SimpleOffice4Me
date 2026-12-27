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

    def test_known_period_link_opens_exact_import_outside_recent_list(self):
        from urllib.parse import parse_qs, urlsplit

        store = FinanceStore(app.config["DOCUMENT_ROOT"])
        own = store.create_account({"name": "Own statement"}, "owner")["account_id"]
        other_own = store.create_account({"name": "Other own account"}, "owner")["account_id"]
        foreign = store.create_account({"name": "Foreign account"}, "other")["account_id"]
        empty = store.create_account({"name": "Empty account"}, "owner")["account_id"]
        unknown = store.create_account({"name": "Unknown account"}, "owner")["account_id"]

        def add(account, name, start="", end="", actor="owner"):
            entry, _ = store.create_import_batch(account, {"source_type": "csv", "source_name": name,
                "period_start": start, "period_end": end}, actor)
            return entry["batch_id"]

        target = add(own, "known-december.csv", "2026-12-01", "2026-12-31")
        with store._db() as db:
            db.execute("UPDATE finance_import_batch SET imported_at=1 WHERE batch_id=?", (target,))
        older = ""
        for i in range(26):
            older = add(own, f"older-{i}.csv", "2026-01-01", "2026-01-31")
        selected_booking, _ = store.import_bank_transaction(
            {"account_id": own, "import_batch_id": target, "booking_date": "2026-12-05",
             "amount_cents": -1200, "bank_transaction_id": "selected-fixture"}, "owner")
        older_booking, _ = store.import_bank_transaction(
            {"account_id": own, "import_batch_id": older, "booking_date": "2026-01-05",
             "amount_cents": -2300, "bank_transaction_id": "other-fixture"}, "owner")
        before_bookings = store.bank_transactions(own, "owner")
        wrong = add(other_own, "other-own.csv", "2026-12-01", "2026-12-31")
        hidden = add(foreign, "foreign-private.csv", "2026-12-01", "2026-12-31", "other")
        add(unknown, "unknown.csv")
        self.assertNotIn(target, [row["batch_id"] for row in store.statement_imports(own, "owner")])
        url = "/documents/business/bookkeeping/finances"
        for lang, label in (("de", "Diesen Import anzeigen"), ("en", "Show this import")):
            with self.subTest(lang=lang):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = lang
                response = self.client.get(url)
                dom = BeautifulSoup(response.data, "html.parser")
                rows = {r.find("strong").get_text(strip=True): r for r in dom.select("#finance-accounts > .list-group-item")}
                link = rows["Own statement"].select_one("[data-finance-known-period-link]")
                self.assertIsNotNone(link)
                self.assertEqual(label, link.get_text(strip=True))
                self.assertEqual([target], parse_qs(urlsplit(link["href"]).query)["statement_focus"])
                for name in ("Empty account", "Unknown account"):
                    self.assertIsNone(rows[name].select_one("[data-finance-known-period-link]"))
                detail = self.client.get(link["href"])
                self.assertEqual(200, detail.status_code)
                self.assertEqual("private, no-store", detail.headers["Cache-Control"])
                detail_dom = BeautifulSoup(detail.data, "html.parser")
                imports = detail_dom.select_one("#statement-imports")
                self.assertTrue(imports.has_attr("open"))
                self.assertIn("known-december.csv", imports.get_text(" ", strip=True))
                self.assertNotIn("older-", imports.get_text(" ", strip=True))
                self.assertNotIn("foreign-private.csv", detail.get_data(as_text=True))
                self.assertIsNotNone(imports.select_one("[data-finance-all-imports-link]"))
                booking_link = imports.select_one("a[href*='booking_import=']")
                self.assertIsNotNone(booking_link)
                query = parse_qs(urlsplit(booking_link["href"]).query)
                self.assertEqual([target], query["statement_focus"])
                self.assertEqual([target], query["booking_import"])
                booked = self.client.get(booking_link["href"])
                self.assertEqual(200, booked.status_code)
                self.assertEqual("private, no-store", booked.headers["Cache-Control"])
                booked_dom = BeautifulSoup(booked.data, "html.parser")
                booked_imports = booked_dom.select_one("#statement-imports")
                self.assertIn("known-december.csv", booked_imports.get_text(" ", strip=True))
                self.assertNotIn("older-", booked_imports.get_text(" ", strip=True))
                self.assertIsNotNone(booked_dom.find(id="bank-booking-" + selected_booking["transaction_id"]))
                self.assertIsNone(booked_dom.find(id="bank-booking-" + older_booking["transaction_id"]))
                for account, batch in ((own, wrong), (own, hidden), (foreign, hidden), (own, "missing"),
                                       (empty, target), (unknown, target)):
                    denied = self.client.get(url, query_string={"account_id": account, "statement_focus": batch})
                    self.assertEqual(404, denied.status_code)
                    self.assertNotIn("foreign-private.csv", denied.get_data(as_text=True))
        self.assertEqual(before_bookings, store.bank_transactions(own, "owner"))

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
        target, _ = store.create_import_batch(own, {"source_type": "csv", "source_name": "selected-period.csv",
                "period_start": "2026-12-01", "period_end": "2026-12-31"}, "owner")
        with store._db() as db:
            db.execute("UPDATE finance_import_batch SET imported_at=1 WHERE batch_id=?", (target["batch_id"],))
        previous = None
        for i in range(26):
            previous, _ = store.create_import_batch(own, {"source_type": "csv", "source_name": f"old-{i}.csv",
                "period_start": "2026-01-01", "period_end": "2026-01-31"}, "owner")
        selected_booking, _ = store.import_bank_transaction(
            {"account_id": own, "import_batch_id": target["batch_id"], "booking_date": "2026-12-05",
             "amount_cents": -1200, "bank_transaction_id": "selected-browser-fixture"}, "owner")
        older_booking, _ = store.import_bank_transaction(
            {"account_id": own, "import_batch_id": previous["batch_id"], "booking_date": "2026-01-05",
             "amount_cents": -2300, "bank_transaction_id": "other-browser-fixture"}, "owner")
        before_bookings = store.bank_transactions(own, "owner")
        self.assertEqual(2, len(before_bookings))
        store.create_import_batch(other, {"source_type": "csv", "source_name": "foreign.csv",
                "period_start": "2026-07-01", "period_end": "2026-07-31"}, "other")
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
                                    page.wait_for_load_state("load")
                                    page.bring_to_front()
                                    page.wait_for_function("document.hasFocus() && document.visibilityState === 'visible'")
                                    row = page.locator("#finance-accounts > .list-group-item").filter(
                                        has_text="Period fixture")
                                    period = row.locator("[data-finance-statement-period]")
                                    expect(period).to_be_visible()
                                    expect(period).to_contain_text(label)
                                    expect(period).to_contain_text("2026-12-01")
                                    expect(period).to_contain_text("2026-12-31")
                                    expect(page.locator("#finance-accounts")).not_to_contain_text("Other period fixture")
                                    focused = row.get_by_role("link", name=("Diesen Import anzeigen" if lang == "de" else "Show this import"), exact=True)
                                    # Real sequential keyboard navigation, not a programmatic focus shortcut.
                                    for _ in range(100):
                                        page.keyboard.press("Tab")
                                        if focused.evaluate("el => el === document.activeElement"):
                                            break
                                    expect(focused).to_be_focused()
                                    first_destination = focused.evaluate("el => el.href")
                                    page.keyboard.press("Enter")
                                    expect(page).to_have_url(first_destination)
                                    page.wait_for_load_state("load")
                                    imports = page.locator("#statement-imports")
                                    expect(imports).to_have_attribute("open", "")
                                    expect(imports).to_contain_text("selected-period.csv")
                                    expect(imports).not_to_contain_text("old-")
                                    expect(imports).not_to_contain_text("foreign.csv")
                                    self.assertEqual([target["batch_id"]], parse_qs(urlsplit(page.url).query)["statement_focus"])
                                    bookings = imports.get_by_role("link", name=(
                                        "Neue Buchungen aus diesem Import anzeigen" if lang == "de"
                                        else "Show new bookings from this import"), exact=True)
                                    # The previous fragment navigation must finish before the next
                                    # keyboard action. Verify native page and link focus, not just
                                    # visibility; a real missing Enter/GET still fails the gate.
                                    page.bring_to_front()
                                    page.wait_for_function("document.hasFocus() && document.visibilityState === 'visible'")
                                    expect(bookings).to_be_visible()
                                    destination = bookings.evaluate("el => el.href")
                                    bookings.focus()
                                    expect(bookings).to_be_focused()
                                    self.assertTrue(bookings.evaluate(
                                        "el => document.hasFocus() && document.activeElement === el"))
                                    try:
                                        with page.expect_navigation(wait_until="domcontentloaded") as navigation:
                                            page.keyboard.press("Enter")
                                        self.assertIsNotNone(navigation.value)
                                        self.assertEqual(200, navigation.value.status)
                                        self.assertEqual("GET", navigation.value.request.method)
                                        expect(page).to_have_url(destination)
                                        page.wait_for_load_state("load")
                                    except Exception as error:
                                        # Fixed booleans only; no account, link or page text, and
                                        # never retry the key or replace it with a click.
                                        try:
                                            status = bookings.evaluate("""el => ({
                                                linkFocused: document.activeElement === el,
                                                documentFocused: document.hasFocus(),
                                                visibleDocument: document.visibilityState === 'visible',
                                                connected: el.isConnected,
                                                importsOpen: el.closest("details")?.open === true
                                            })""", timeout=1000)
                                        except Exception:
                                            status = {"linkAvailable": False}
                                        error.add_note(f"Finance import keyboard navigation: {status}")
                                        raise
                                    query = parse_qs(urlsplit(page.url).query)
                                    self.assertEqual([target["batch_id"]], query["statement_focus"])
                                    self.assertEqual([target["batch_id"]], query["booking_import"])
                                    expect(imports).to_contain_text("selected-period.csv")
                                    expect(page.locator("#bank-booking-" + selected_booking["transaction_id"])).to_be_visible()
                                    expect(page.locator("#bank-booking-" + older_booking["transaction_id"])).to_have_count(0)
                                    back = imports.locator("[data-finance-all-imports-link]")
                                    back.focus()
                                    expect(back).to_be_focused()
                                    back_destination = back.evaluate("el => el.href")
                                    page.keyboard.press("Enter")
                                    expect(page).to_have_url(back_destination)
                                    page.wait_for_load_state("load")
                                    expect(imports).to_contain_text("old-")
                                    expect(imports).not_to_contain_text("selected-period.csv")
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
        self.assertEqual(before_bookings, store.bank_transactions(own, "owner"))
