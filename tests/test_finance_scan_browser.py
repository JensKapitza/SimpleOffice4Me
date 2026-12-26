"""Hosted Chromium acceptance for configuring a private scan template."""
import importlib.util
import json
import os
import re
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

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
        with self.client.session_transaction() as session:
            session["simpleoffice_language"] = "de"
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
                for width in (390, 1280):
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

    def test_mobile_and_desktop_show_distinct_new_balance_regions(self):
        """Render parser-proposed balance regions through the real private preview route."""
        from playwright.sync_api import expect, sync_playwright

        from app.finance_scan_layout import LayoutRow, LayoutWord
        from app.finance_scan_sample import ScanSample
        from app.finance_scan_suggest import propose_statement_regions

        rows = []
        for y, label in ((.30, "Zwischensaldo"), (.40, "SaldoVortrag"), (.50, "UEBERTRAG")):
            rows.append(LayoutRow(1, "pdf_text", (
                LayoutWord(label, .10, y, .30, .02),
                LayoutWord("1.285,10", .75, y, .14, .02),
            )))
        rows.append(LayoutRow(1, "pdf_text", (
            LayoutWord("03.11.2026", .08, .70, .16, .02),
            LayoutWord("Material", .32, .70, .18, .02),
            LayoutWord("-39,90", .82, .70, .12, .02),
        )))
        regions = propose_statement_regions(rows)
        self.assertEqual([region.kind for region in regions].count("balance"), 3)
        self.assertIn("booking_group", [region.kind for region in regions])
        sample = ScanSample(
            page=1,
            image="iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/lS8AAAAASUVORK5CYII=",
            width=1,
            height=1,
            regions=regions,
            sources=("pdf_text",),
            recognized_rows=tuple(rows),
        )

        with patch("app.finance_scan_sample.render_scan_sample", return_value=sample), \
                patch("app.finance_scan_sample.SCAN_SAMPLE_SLOT.acquire", return_value=True), \
                patch("app.finance_scan_sample.SCAN_SAMPLE_SLOT.release"):
            chromium = os.environ.get("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH") or None
            with sync_playwright() as pw:
                browser = pw.chromium.launch(executable_path=chromium)
                try:
                    for width in (390, 1280):
                        with self.subTest(width=width):
                            context = browser.new_context(viewport={"width": width, "height": 850})
                            try:
                                context.add_cookies([self.cookie])
                                page = context.new_page()
                                page.goto(self.base + _SCAN)
                                upload = page.locator("#scan-sample")
                                upload.set_input_files({
                                    "name": "synthetic-statement.pdf", "mimeType": "application/pdf",
                                    "buffer": sample_pdf(),
                                })
                                page.locator("form").filter(has=upload).locator("button[type=submit]").click()
                                result = page.locator("#scan-sample-result")
                                expect(result).to_be_visible()
                                balances = result.locator('[data-kind="balance"]')
                                expect(balances).to_have_count(3)
                                expect(balances.nth(0)).to_contain_text("Seite 1")
                                expect(balances.nth(1)).to_contain_text("Seite 1")
                                expect(balances.nth(2)).to_contain_text("Seite 1")
                                expect(balances.locator("input[type=checkbox]")).to_have_count(0)
                                booking = result.locator("li").filter(has_text="Buchung / Folgezeilen")
                                expect(booking).to_have_count(1)
                                expect(booking.get_by_role("checkbox")).to_have_count(1)
                                expect(result).to_contain_text("Buchung / Folgezeilen")
                            finally:
                                context.close()
                finally:
                    browser.close()

    def test_statement_import_drilldown_is_keyboard_accessible_and_account_scoped(self):
        from playwright.sync_api import expect, sync_playwright

        from app.finance_store import FinanceStore

        store = FinanceStore(Path(app.config["DOCUMENT_ROOT"]))
        own = store.create_account({"name": "Konto A (Demo)"}, "owner")["account_id"]
        own_second = store.create_account({"name": "Konto B (Demo)"}, "owner")["account_id"]
        other = store.create_account({"name": "Fremdkonto (Demo)"}, "other")["account_id"]
        store.create_import_batch(own_second, {"source_name": "Nur-Konto-B.csv"}, "owner")
        first, _ = store.create_import_batch(own, {"source_type": "csv", "source_name": "Auszug-A.csv", "row_count": 1}, "owner")
        second, _ = store.create_import_batch(own, {"source_name": "Auszug-B.csv", "row_count": 1}, "owner")
        foreign, _ = store.create_import_batch(other, {"source_name": "Privat-Fremd.csv"}, "other")
        repeat, _ = store.create_import_batch(own, {"source_name": "Ueberlappend.csv", "row_count": 1}, "owner")
        saved_rows = []
        for batch, name in ((first, "Händler Eins"), (second, "Händler Zwei")):
            booked, _ = store.import_bank_transaction({
                "account_id": own, "import_batch_id": batch["batch_id"], "booking_date": "2026-12-01",
                "amount_cents": -2490, "counterparty_name": "Händler Demo", "purpose": "Zweck " + name,
                "value_date": "2026-12-02", "bank_transaction_id": name,
            }, "owner")
            saved_rows.append(booked["transaction_id"])
        _, status = store.import_bank_transaction({
            "account_id": own, "import_batch_id": repeat["batch_id"], "booking_date": "2026-12-01",
            "amount_cents": -2490, "counterparty_name": "Händler Eins", "purpose": "Händler Eins",
            "bank_transaction_id": "Händler Eins",
        }, "owner")
        self.assertEqual("existing", status)
        store.confirm_transaction_match(saved_rows[0], "contract", "synthetic-browser-partial", "owner",
                                        allocated_cents=1000)
        base = self.base + "/documents/business/bookkeeping/finances"
        chromium = os.environ.get("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH") or None
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=chromium)
            try:
                for width in (390, 1280):
                    with self.subTest(width=width):
                        context = browser.new_context(viewport={"width": width, "height": 850})
                        context.add_cookies([self.cookie])
                        try:
                            page = context.new_page()
                            page.goto(base)
                            bucket = page.locator("#statement-imports")
                            expect(bucket).to_have_count(0)
                            account_list = page.locator("#finance-accounts")
                            expect(account_list.get_by_text("Fremdkonto (Demo)", exact=True)).to_have_count(0)

                            for account_id, name, filename, excluded in (
                                (own, "Konto A (Demo)", "Auszug-A.csv", "Nur-Konto-B.csv"),
                                (own_second, "Konto B (Demo)", "Nur-Konto-B.csv", "Auszug-A.csv"),
                            ):
                                row = account_list.locator(".list-group-item").filter(has_text=name)
                                link = row.get_by_role("link", name="Auszüge")
                                expect(link).to_have_accessible_description(name)
                                row.get_by_role("link", name=re.compile(re.escape(name))).press("Tab")
                                expect(link).to_be_focused()
                                link.press("Enter")
                                expect(page).to_have_url(
                                    base + "?" + urlencode({"account_id": account_id, "show_statements": "1"})
                                    + "#statement-imports-heading"
                                )
                                expect(bucket).to_have_attribute("open", "")
                                expect(bucket.locator("summary")).to_be_in_viewport()
                                expect(bucket.get_by_text(filename, exact=False)).to_be_visible()
                                expect(bucket.get_by_text(excluded, exact=False)).to_have_count(0)
                                expect(page.get_by_text("Privat-Fremd.csv", exact=True)).to_have_count(0)

                            page.goto(base + "?" + urlencode({"account_id": other, "show_statements": "1"}))
                            expect(bucket).to_have_count(0)
                            expect(page.get_by_text("Privat-Fremd.csv", exact=True)).to_have_count(0)
                            period = {"booking_from": "2026-12-01", "booking_to": "2026-12-31"}
                            reply = page.goto(base + "?" + urlencode({"account_id": own, "booking_page": "2", **period}))
                            self.assertIn("no-store", reply.headers["cache-control"])
                            expect(bucket).not_to_have_attribute("open", "")
                            expect(page.get_by_text("Privat-Fremd.csv", exact=True)).to_have_count(0)
                            bucket.locator("summary").press("Enter")
                            expect(bucket).to_have_attribute("open", "")
                            row = bucket.locator("li").filter(has_text="Auszug-A.csv")
                            first_link = row.get_by_role("link", name="Neue Buchungen aus diesem Import anzeigen")
                            expect(first_link).to_have_accessible_description(re.compile(r"^\d+\. Auszug-A\.csv$"))
                            first_link.press("Enter")
                            expect(page).to_have_url(base + "?" + urlencode({
                                "account_id": own, "booking_import": first["batch_id"], **period,
                            }) + "#bank-bookings")
                            bookings = page.locator("#bank-bookings")
                            expect(bookings.get_by_text("Händler Demo", exact=True)).to_be_visible()
                            expect(bookings.get_by_text("Zweck Händler Zwei", exact=True)).to_have_count(0)
                            expect(bookings.get_by_role("link", name="Zuordnen")).to_have_attribute(
                                "href", re.compile("/transactions/" + re.escape(saved_rows[0]) + r"/matches(?:\?.*)?$"),
                            )
                            expect(bookings.get_by_role("link", name="Zuordnen")).to_have_count(1)
                            expect(bookings.locator("input[name=booking_import]")).to_have_value(first["batch_id"])
                            detail = bookings.locator("#bank-booking-" + saved_rows[0]).locator("details")
                            expect(detail.locator("[data-booking-origin]")).to_be_hidden()
                            detail.locator("summary").press("Enter")
                            expect(detail.locator("[data-booking-origin]")).to_be_visible()
                            expect(detail.locator("[data-booking-origin]")).to_contain_text("Dateiimport (CSV)")
                            expect(detail.locator("[data-booking-origin]")).to_contain_text("Auszug-A.csv")
                            expect(bookings.locator("[data-booking-allocation-state]")).to_have_text("Teilweise zugeordnet")
                            expect(detail.locator("[data-booking-assigned]")).to_be_visible()
                            expect(detail.locator("[data-booking-assigned]")).to_have_text("10,00 EUR")
                            expect(detail.locator("[data-booking-open]")).to_have_text("14,90 EUR")
                            page.goto(base + "?account_id=" + own + "&booking_import=" + repeat["batch_id"])
                            expect(bookings).to_contain_text("Keine in diesem Import neu gespeicherten Buchungen")
                            expect(bookings.get_by_role("link", name="Zuordnen")).to_have_count(0)
                            page.goto(base + "?account_id=" + own)
                            expect(bookings.get_by_role("link", name="Zuordnen")).to_have_count(2)
                            self._check_booking_detail_preferences(page, bookings, saved_rows, expect)
                            page.goto(base + "?account_id=" + own + "&booking_import=" + foreign["batch_id"])
                            expect(bookings.get_by_role("alert")).to_contain_text("nicht verfügbar")
                            expect(bookings.get_by_role("link", name="Zuordnen")).to_have_count(0)
                            expect(page.get_by_text("Privat-Fremd.csv", exact=True)).to_have_count(0)
                        finally:
                            context.close()
            finally:
                browser.close()

    def test_mobile_assignment_returns_to_filtered_booking(self):
        from playwright.sync_api import expect, sync_playwright

        from app.finance_store import FinanceStore

        store = FinanceStore(Path(app.config["DOCUMENT_ROOT"]))
        own = store.create_account({"name": "Konto A (Demo)"}, "owner")["account_id"]
        batch, _ = store.create_import_batch(own, {"source_name": "Auszug-A.csv", "row_count": 101}, "owner")
        for i in range(101):
            tx, _ = store.import_bank_transaction({
                "account_id": own, "import_batch_id": batch["batch_id"], "booking_date": "2026-12-01",
                "amount_cents": -(100 + i), "counterparty_name": "Demo",
                "purpose": str(i), "bank_transaction_id": f"case-{i}",
            }, "owner")
        # Read the actual ordered second page rather than assuming an ID ordering.
        [tx] = store.bank_transactions(own, "owner", limit=2, offset=100, import_batch_id=batch["batch_id"])
        query = {"account_id": own, "booking_page": "2", "booking_from": "2026-12-01",
                 "booking_to": "2026-12-31", "booking_import": batch["batch_id"]}
        marker = "bank-booking-" + tx["transaction_id"]
        base = self.base + "/documents/business/bookkeeping/finances"
        proposal = {"source_type": "contract", "source_id": "demo", "score": 90, "reasons": ["Test"]}
        chromium = os.environ.get("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH") or None
        with sync_playwright() as pw, patch("app.finance_web.proposals_for_transaction", return_value=[proposal]), \
                patch("app.finance_web._local_today_iso", return_value="2026-12-18"):
            browser = pw.chromium.launch(executable_path=chromium)
            try:
                context = browser.new_context(viewport={"width": 390, "height": 850})
                context.add_cookies([self.cookie])
                page = context.new_page()
                page.goto(base + "?" + urlencode(query))
                periods = page.get_by_role("navigation", name="Buchungszeiträume")
                periods.get_by_role("link", name="Dieser Monat", exact=True).press("Enter")
                self.assertEqual(
                    {key: [value] for key, value in query.items() if key != "booking_page"},
                    parse_qs(urlsplit(page.url).query),
                )
                self.assertEqual("bank-bookings", urlsplit(page.url).fragment)
                page.goto(base + "?" + urlencode(query))
                page.locator("#" + marker).get_by_role("link", name="Zuordnen", exact=True).press("Enter")
                receipt_link = page.get_by_role("link", name="Beleg eingeben", exact=True)
                receipt_link.press("Enter")
                expect(page.locator("#new-receipt-heading")).to_be_in_viewport()
                self.assertEqual("", urlsplit(page.url).query)
                self.assertEqual([], store.transaction_matches(tx["transaction_id"], "owner"))
                page.go_back()
                page.get_by_role("button", name="Zuordnung bestätigen", exact=True).press("Enter")
                expect(page.get_by_text("Bestätigte Zuordnung", exact=True)).to_be_visible()
                page.get_by_role("link", name="Zurück zu den Buchungen").press("Enter")
                destination = urlsplit(page.url)
                self.assertEqual({key: [value] for key, value in query.items()}, parse_qs(destination.query))
                self.assertEqual(marker, destination.fragment)
                expect(page.locator("#" + marker)).to_be_in_viewport()
                self.assertEqual(1, len(store.transaction_matches(tx["transaction_id"], "owner")))
            finally:
                browser.close()

    def test_mobile_can_choose_a_saved_unranked_partial_receipt(self):
        from playwright.sync_api import expect, sync_playwright

        from app.finance_store import FinanceStore

        store = FinanceStore(Path(app.config["DOCUMENT_ROOT"]))
        account = store.create_account({"name": "Konto (Demo)"}, "owner")["account_id"]
        tx, _ = store.import_bank_transaction({
            "account_id": account, "booking_date": "2026-10-25", "amount_cents": -2490,
            "counterparty_name": "Marketplace Synthetic", "purpose": "Sammelabbuchung",
            "bank_transaction_id": "manual-receipt-demo",
        }, "owner")
        query = urlencode({"account_id": account, "booking_from": "2026-10-01", "booking_to": "2026-10-31"})
        chromium = os.environ.get("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH") or None
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=chromium)
            try:
                context = browser.new_context(viewport={"width": 390, "height": 850})
                context.add_cookies([self.cookie])
                page = context.new_page()
                page.goto(self.base + "/documents/business/bookkeeping/finances?" + query)
                row = page.locator("#bank-booking-" + tx["transaction_id"])
                row.get_by_role("link", name="Zuordnen", exact=True).press("Enter")
                assignment = page.url
                page.get_by_role("link", name="Beleg eingeben", exact=True).press("Enter")
                page.locator("#receipt-date").fill("2026-10-05")
                page.locator("#party").fill("Nordlicht Design")
                page.locator("#receipt-number").fill("NLD-124")
                page.locator("#category").fill("Bürobedarf")
                page.locator("#business-purpose").fill("Synthetische Sammelzahlung")
                page.locator("#gross").fill("10,00")
                page.locator("#receipt-file").set_input_files({
                    "name": "Teilbeleg.pdf", "mimeType": "application/pdf", "buffer": sample_pdf(),
                })
                page.get_by_role("button", name="Beleg speichern und prüfen", exact=True).press("Enter")
                expect(page.get_by_text("Beleg gespeichert", exact=False).first).to_be_visible()
                self.assertEqual([], store.transaction_matches(tx["transaction_id"], "owner"))
                page.goto(assignment)
                expect(page.locator("input[name=source_type][value=eur_receipt]")).to_have_count(0)
                page.get_by_role("link", name="Vorhandenen Beleg auswählen", exact=True).press("Enter")
                heading = page.get_by_role("heading", name="Nordlicht Design", exact=True)
                expect(heading).to_be_visible()
                card = page.locator("section").filter(has=heading)
                amount = card.get_by_role("textbox", name="Zuordnungsbetrag (EUR)")
                expect(amount).to_have_value("10.00")
                stale = context.new_page()
                stale.goto(page.url)
                stale_amount = stale.get_by_role("textbox", name="Zuordnungsbetrag (EUR)")
                expect(stale_amount).to_have_value("10.00")
                stale_amount.fill("9.00")
                card.get_by_role("button", name="Zuordnung bestätigen", exact=True).press("Enter")
                summary = "Zahlungsbetrag: 24,90 · bereits zugeordnet: 10,00 · offen: 14,90"
                expect(page.locator("[data-allocation-summary]")).to_have_text(summary)
                confirmed = page.locator("[data-confirmed-match]")
                expect(confirmed).to_have_count(1)
                expect(confirmed.get_by_text("Nordlicht Design", exact=True)).to_be_visible()
                expect(confirmed.get_by_text("NLD-124", exact=True)).to_be_visible()
                expect(confirmed.locator("[data-confirmed-allocation]")).to_have_text("10,00 EUR")
                stale.get_by_role("button", name="Zuordnung bestätigen", exact=True).press("Enter")
                expect(stale.get_by_text("bereits ein anderer Betrag zugeordnet", exact=False)).to_be_visible()
                expect(stale.locator("[data-allocation-summary]")).to_have_text(summary)
                expect(stale.get_by_text("Beleg zugeordnet.", exact=True)).to_have_count(0)
                expect(page.get_by_text("Manuell zugeordnet")).to_be_visible()
                destination, original = urlsplit(page.url), urlsplit(assignment)
                self.assertEqual(original.path, destination.path)
                self.assertEqual(parse_qs(original.query, keep_blank_values=True),
                                 parse_qs(destination.query, keep_blank_values=True))
                self.assertEqual(1490, store.transaction_match_allocation(tx["transaction_id"], "owner")["remaining_cents"])
            finally:
                browser.close()

    def _check_booking_detail_preferences(self, page, bookings, saved_rows, expect):
        details = bookings.locator("details[data-record-level]")
        purposes = bookings.get_by_text("Zweck Händler Eins", exact=True)
        preference = bookings.get_by_role("combobox", name="Buchungsansicht", exact=True)
        key = "simpleoffice.record-table.detail.v1.finance-bookings"
        expect(details).to_have_count(2)
        actions = bookings.get_by_role("link", name="Zuordnen")
        targets = set()
        for i in range(2):
            description = f"Zeile {i + 1} Händler Demo 2026-12-01"
            expect(details.nth(i).locator("summary")).to_have_accessible_description(description)
            row = details.nth(i).locator("xpath=ancestor::tr")
            status = row.locator("[data-booking-allocation-state]")
            expect(status).to_be_visible()
            expect(actions.nth(i)).to_have_accessible_description(description + " " + status.inner_text().strip())
            details.nth(i).locator("summary").focus()
            page.keyboard.press("Tab")
            expect(actions.nth(i)).to_be_focused()
            url = actions.nth(i).get_attribute("href")
            target = re.search(r"/transactions/([^/]+)/matches$", urlsplit(url).path)
            self.assertIsNotNone(target)
            targets.add(target.group(1))
        self.assertEqual(set(saved_rows), targets)
        expect(purposes).to_be_hidden()
        details.first.locator("summary").press("Enter")
        expect(details.first).to_have_attribute("open", "")
        expect(details.last).not_to_have_attribute("open", "")
        details.first.locator("summary").press("Enter")
        preference.select_option("detail")
        bookings.get_by_role("button", name="Anwenden", exact=True).press("Enter")
        expect(purposes).to_be_visible()
        expect(bookings.get_by_text("2026-12-02", exact=True).first).to_be_visible()
        self.assertIsNone(page.evaluate("(key) => localStorage.getItem(key)", key))
        bookings.get_by_role("button", name="Als Standard speichern").press("Enter")
        self.assertEqual("detail", page.evaluate("(key) => localStorage.getItem(key)", key))
        page.reload()
        expect(purposes).to_be_visible()
        expect(bookings.get_by_role("link", name="Zuordnen")).to_have_count(2)
        preference.select_option("simple")
        bookings.get_by_role("button", name="Anwenden", exact=True).press("Enter")
        expect(purposes).to_be_hidden()

    def test_booking_assignment_actions_announce_current_allocation_state(self):
        from playwright.sync_api import expect, sync_playwright
        from app.finance_store import FinanceStore

        store = FinanceStore(Path(app.config["DOCUMENT_ROOT"]))
        own = store.create_account({"name": "Status Demo"}, "owner")["account_id"]
        other = store.create_account({"name": "Foreign Demo"}, "other")["account_id"]

        def booking(account, actor, key):
            row, _ = store.import_bank_transaction({
                "account_id": account, "booking_date": "2026-12-01",
                "amount_cents": -2490, "counterparty_name": "Händler Demo",
                "bank_transaction_id": key,
            }, actor)
            return row["transaction_id"]

        ids = {key: booking(own, "owner", key) for key in ("open", "partial", "full", "review")}
        foreign = booking(other, "other", "foreign")
        for key, amount in (("partial", 1000), ("full", 2490), ("review", 2490)):
            store.confirm_transaction_match(ids[key], "contract", "fixture-" + key, "owner", allocated_cents=amount)
        # Create a deliberately inconsistent legacy record only in this test database.
        with store._db() as database:
            database.execute("UPDATE finance_transaction_match SET allocated_cents=3000 "
                             "WHERE owner=? AND transaction_id=?", ("owner", ids["review"]))
        before = {key: store.transaction_matches(tx, "owner") for key, tx in ids.items()}
        base = self.base + "/documents/business/bookkeeping/finances"
        chromium = os.environ.get("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH") or None
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=chromium)
            try:
                for lang, action, labels in (
                    ("de", "Zuordnen", {"open": "Zuordnung offen", "partial": "Teilweise zugeordnet",
                     "full": "Vollständig zugeordnet", "review": "Zuordnungsbeträge prüfen"}),
                    ("en", "Assign", {"open": "Assignment open", "partial": "Partially assigned",
                     "full": "Fully assigned", "review": "Check assignment amounts"}),
                ):
                    with self.client.session_transaction() as state:
                        state["simpleoffice_language"] = lang
                    name = app.config.get("SESSION_COOKIE_NAME", "session")
                    cookie = self.client.get_cookie(name)
                    self.assertIsNotNone(cookie)
                    for width in (390, 1280):
                        with self.subTest(lang=lang, width=width):
                            context = browser.new_context(viewport={"width": width, "height": 850})
                            try:
                                context.add_cookies([{"name": name, "value": cookie.value, "url": self.base}])
                                page = context.new_page()
                                reply = page.goto(base + "?" + urlencode({"account_id": own}))
                                self.assertIn("no-store", reply.headers["cache-control"])
                                bookings = page.locator("#bank-bookings")
                                expect(bookings.get_by_role("link", name=action, exact=True)).to_have_count(4)
                                for key, tx in ids.items():
                                    row = bookings.locator("#bank-booking-" + tx)
                                    status = row.locator("[data-booking-allocation-state]")
                                    button = row.get_by_role("link", name=action, exact=True)
                                    expect(status).to_be_visible()
                                    expect(status).to_have_text(labels[key])
                                    expect(button).to_have_accessible_description(re.compile(
                                        r"^(?:Row|Zeile) [0-9]+ Händler Demo 2026-12-01 "
                                        + re.escape(labels[key]) + r"$"))
                                    row.locator("summary").focus()
                                    page.keyboard.press("Tab")
                                    expect(button).to_be_focused()
                                expect(bookings.locator("#bank-booking-" + foreign)).to_have_count(0)
                                page.goto(base + "/transactions/" + foreign + "/matches")
                                expect(page.locator("[data-allocation-summary]")).to_have_count(0)
                            finally:
                                context.close()
                self.assertEqual(before, {key: store.transaction_matches(tx, "owner") for key, tx in ids.items()})
            finally:
                browser.close()

    def test_mobile_saved_pdf_selection_and_source_link(self):
        from playwright.sync_api import expect, sync_playwright

        from app.document_store import DocumentStore
        from app.finance_store import FinanceStore
        from tests.test_finance_scan_batch_http import URL, pdf

        with app.app_context():
            actor_id = db.get_db().execute("SELECT id FROM user WHERE username=?", ("owner",)).fetchone()[0]
        owner = f"user:{actor_id}"
        root = Path(app.config["DOCUMENT_ROOT"])
        profiles = FolderScanProfiles(root)
        folder = profiles.create_target(owner, "Musterbank")
        profile = profiles.save(owner, folder.folder_id, folder.folder_id, {
            "version": 2, "statement": {
                "booking_band": [.30, .60],
                "columns": {"date": [.05, .24], "purpose": [.25, .65], "amount": [.67, .91]},
                "folio": [.68, .05, .96, .14],
            },
        }, expected_version=0)
        account = FinanceStore(root).create_account({"name": "Geschäftskonto (Demo)"}, "owner")
        store = DocumentStore(root)
        docs = [
            store.import_upload(pdf(i, total=3, physical_page=physical_page), f"Auszug-{i}.pdf", "owner")
            for i, physical_page in ((1, 1), (2, 3))
        ]
        chromium = os.environ.get("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH") or None
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=chromium)
            try:
                for width in (390, 1280):
                    with self.subTest(width=width):
                        context = browser.new_context(viewport={"width": width, "height": 850})
                        context.add_cookies([self.cookie])
                        page = context.new_page()
                        page.goto(self.base + URL.rsplit("/", 2)[0])
                        entry = page.get_by_role("link", name="Gespeicherte Auszugs-PDFs prüfen")
                        expect(entry).to_be_visible(timeout=10_000)
                        entry.focus()
                        entry.press("Enter")
                        expect(page.get_by_role("heading", name="Gespeicherte Auszugs-PDFs prüfen")).to_be_visible()
                        expect(page.get_by_text("Wähle höchstens vier", exact=False)).to_be_visible()
                        page.locator("#batch-account").select_option(account["account_id"])
                        page.locator("#batch-profile").select_option(f"{folder.folder_id}:{profile.version}:{profile.digest}")
                        page.locator("#batch-number").fill("DEMO-01")
                        page.locator("#batch-month").fill("2026-11")
                        for i, doc in enumerate(reversed(docs)):
                            page.locator(f"#batch-src-{i}").select_option(f"{doc['document_id']}:{doc['sha256']}")
                        page.locator("#batch-pg-0").fill("3")
                        consent = page.locator("#batch-confirmed")
                        consent.focus()
                        consent.press("Space")
                        expect(consent).to_be_checked()
                        action = page.get_by_role("button", name="Vorschau öffnen")
                        action.focus()
                        action.press("Enter")
                        result = page.locator("section[aria-labelledby=batch-review-title]")
                        expect(result).to_be_visible(timeout=20_000)
                        expect(result).to_contain_text("Gedruckte Seiten, die in dieser Auswahl nicht geprüft wurden: 3")
                        expect(result).to_contain_text("PDF-Seite 3 · Gedruckt 2/3")
                        expect(result).to_contain_text("Beträge und Salden sind nicht bestätigt")
                        expect(result).to_have_accessible_description(
                            "Konto, Auszugsnummer und Monat stammen aus deinen Angaben. "
                            "Sie wurden nicht mit den PDFs abgeglichen. Beträge und Salden sind nicht bestätigt."
                        )
                        expect(result.locator("#batch-identity-note")).to_be_visible()
                        expect(result.get_by_role("link", name="Auszug-1.pdf")).to_have_attribute("href", f"/documents/{docs[0]['document_id']}")
                        for label in ("Auszug-1.pdf", "Auszug-2.pdf"):
                            expect(result.get_by_role("link", name=label)).to_be_visible()
                        expect(result.locator("tbody tr")).to_have_count(2)
                        for label, physical_page in (("Auszug-1.pdf", 1), ("Auszug-2.pdf", 3)):
                            table = result.get_by_role(
                                "table", name=f"Erkannte Vorschläge, keine Buchungen · {label} · PDF-Seite {physical_page}",
                            )
                            expect(table).to_be_visible()
                            expect(table.get_by_role("cell", name=re.compile(
                                rf"^PDF-Seite {physical_page} · PDF-Text · Zeile [0-9]+$",
                            ))).to_have_count(1)
                        link = result.get_by_role("link", name="Auszug-1.pdf")
                        link.focus()
                        link.press("Enter")
                        expect(page).to_have_url(self.base + f"/documents/{docs[0]['document_id']}")
                        pinned_source = page.get_by_role("link", name="PDF-Seiten gemeinsam prüfen")
                        expect(pinned_source).to_be_visible(timeout=10_000)
                        pinned_source.focus()
                        pinned_source.press("Enter")
                        expect(page.get_by_role("heading", name="Gespeicherte Auszugs-PDFs prüfen")).to_be_visible()
                        expect(page.locator("#batch-src-0")).to_have_value(f"{docs[0]['document_id']}:{docs[0]['sha256']}")
                        expect(page.locator("#batch-src-0 option:checked")).to_have_text(docs[0]["last_path"])
                        expect(page.locator("section[aria-labelledby=batch-review-title]")).to_have_count(0)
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
        token = f"{folder.folder_id}:{saved.version}:{saved.digest}"
        upload.focus()
        # The global field-help UI deliberately adds a keyboard-accessible
        # help control to the label before each input. Assert those stops
        # as well as both actual fields, rather than bypassing tab order.
        for field in (page.locator("#scan-page"), comparison):
            field_id = field.get_attribute("id")
            help_control = page.locator(f'label[for="{field_id}"] .so-field-help')
            expect(help_control).to_have_attribute("tabindex", "0")
            help_id = help_control.get_attribute("id")
            self.assertIn(help_id, (field.get_attribute("aria-describedby") or "").split())
            page.keyboard.press("Tab")
            expect(help_control).to_be_focused()
            page.keyboard.press("Tab")
            expect(field).to_be_focused()
        comparison.select_option(value=token)
        expect(comparison).to_have_value(token)
        upload.set_input_files({"name": "new.pdf", "mimeType": "application/pdf", "buffer": sample_pdf(shift=36)})
        page.locator("form").filter(has=upload).locator("button[type=submit]").click()
        matches = page.locator("[data-scan-template-comparison]")
        expect(matches).to_contain_text(label + " · v1")
        expect(comparison).to_have_value(token)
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
        # A newer version after the page was loaded is not a silent fallback.
        changed_layout = {**saved.layout, "regions": [
            {"kind": "folio", "bounds": [.02, .02, .2, .15]},
        ]}
        newer = profiles.save(scope, folder.folder_id, folder.folder_id, changed_layout,
                              expected_version=saved.version)
        self.assertEqual(saved.version + 1, newer.version)
        upload.set_input_files({"name": "new.pdf", "mimeType": "application/pdf", "buffer": sample_pdf(shift=36)})
        with page.expect_navigation() as navigation:
            page.locator("form").filter(has=upload).locator("button[type=submit]").click()
        self.assertEqual(409, navigation.value.status)
        expect(page.locator("[role=alert]")).to_contain_text("Ordnervorlage wurde geändert")
        expect(comparison).to_have_value("")
        expect(matches).to_have_count(0)
        expect(page.locator("#scan-page-preview")).to_have_count(0)

    def test_mobile_archived_template_survives_page_switch(self):
        from io import BytesIO

        from playwright.sync_api import expect, sync_playwright

        from app.document_store import DocumentStore
        from app.finance_scan_sample import render_scan_sample

        with app.app_context():
            actor_id = db.get_db().execute("SELECT id FROM user WHERE username=?", ("owner",)).fetchone()[0]
        scope = f"user:{actor_id}"
        root = Path(app.config["DOCUMENT_ROOT"])
        profiles = FolderScanProfiles(root)
        folder = profiles.create_target(scope, "Synthetic archived intake")
        group = next(row for row in render_scan_sample(sample_pdf(), 1, language="de").regions
                     if row.kind == "booking_group")
        template = profiles.save(scope, folder.folder_id, folder.folder_id, {
            "version": 1, "groups": [{"kind": "booking_group", "bounds": list(group.bounds),
                                      "lines": [list(line) for line in group.line_bounds]}],
        }, expected_version=0)
        doc = DocumentStore(root).import_upload(BytesIO(sample_pdf(shift=36, pages=2)),
                                                 "synthetic-archive.pdf", "owner")
        key = f"{folder.folder_id}:{template.version}:{template.digest}"
        path = f"{_SCAN}/from-document/{doc['document_id']}"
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
                            page.goto(self.base + f"/documents/{doc['document_id']}")
                            entry = page.locator(f'a[href="{path}"]')
                            expect(entry).to_be_visible()
                            entry.press("Enter")
                            expect(page.locator("main input[type=file]")).to_have_count(0)
                            profile = page.locator("#scan-archive-profile")
                            profile.select_option(value=key)
                            form = page.locator("form").filter(has=profile)
                            submit = form.locator("button[type=submit]")
                            submit.press("Enter")
                            matches = page.locator("[data-scan-template-comparison]")
                            expect(matches).to_contain_text("Synthetic archived intake · v1")
                            expect(profile).to_have_value(key)
                            excerpts = matches.locator("[data-archive-matched-lines]")
                            expect(excerpts).to_be_hidden()
                            matches.locator("summary").press("Enter")
                            expect(excerpts).to_be_visible()
                            expect(excerpts).to_contain_text("Sensitive-looking synthetic text")
                            expect(excerpts).to_contain_text("Continuation of synthetic entry")
                            expect(excerpts).not_to_contain_text("Inserted transaction")
                            expect(excerpts).to_contain_text("PDF")
                            page_number = page.locator("#scan-page")
                            page_number.fill("2")
                            submit.press("Enter")
                            expect(page_number).to_have_value("2")
                            expect(profile).to_have_value(key)
                            expect(matches).to_contain_text("Synthetic archived intake · v1")
                        finally:
                            context.close()
            finally:
                browser.close()
        self.assertEqual(template, profiles.read(scope, folder.folder_id, folder.folder_id))

    def test_mobile_archived_structured_columns_follow_the_physical_page(self):
        from io import BytesIO

        from playwright.sync_api import expect, sync_playwright

        from app.document_store import DocumentStore

        with app.app_context():
            actor_id = db.get_db().execute("SELECT id FROM user WHERE username=?", ("owner",)).fetchone()[0]
        scope = f"user:{actor_id}"
        root = Path(app.config["DOCUMENT_ROOT"])
        profiles = FolderScanProfiles(root)
        folder = profiles.create_target(scope, "Fiktiver Auszug mit Spalten")
        template = profiles.save(scope, folder.folder_id, folder.folder_id, {
            "version": 2, "statement": {
                "booking_band": [.23, .36],
                "columns": {"date": [.05, .23], "purpose": [.24, .69], "amount": [.75, .93]},
                "folio": [.70, .03, .97, .12],
            },
        }, expected_version=0)
        doc = DocumentStore(root).import_upload(BytesIO(sample_pdf(pages=2)), "fiktiver-auszug.pdf", "owner")
        key = f"{folder.folder_id}:{template.version}:{template.digest}"
        path = f"{_SCAN}/from-document/{doc['document_id']}"
        chromium = os.environ.get("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH") or None
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=chromium)
            try:
                for width in (390, 1250):
                    with self.subTest(width=width), browser.new_context(viewport={"width": width, "height": 850}) as context:
                        context.add_cookies([self.cookie])
                        page = context.new_page()
                        page.goto(self.base + path)
                        profile = page.locator("#scan-archive-profile")
                        profile.select_option(value=key)
                        submit = page.locator("form").filter(has=profile).locator("button[type=submit]")
                        preview = page.locator("[data-archive-structured]")
                        for number in (1, 2):
                            page.locator("#scan-page").fill(str(number))
                            submit.press("Enter")
                            expect(profile).to_have_value(key)
                            expect(preview).to_contain_text("Nur Vorschau")
                            expect(preview).to_contain_text(f"Aufgedruckte Seitenangabe: {number} / 2")
                            rows = preview.locator("tbody tr")
                            expect(rows.first.locator("td").nth(3)).to_have_text("125,00")
                            expect(rows.first).to_contain_text(f"PDF-Text · {number} /")
                            expect(rows.first).to_contain_text("Sensitive-looking synthetic text")
                            expect(rows.last.locator("td").nth(3)).to_have_text("-15,00")
                            expect(page.locator("main input[type=file]")).to_have_count(0)
            finally:
                browser.close()
        self.assertEqual(template, profiles.read(scope, folder.folder_id, folder.folder_id))
