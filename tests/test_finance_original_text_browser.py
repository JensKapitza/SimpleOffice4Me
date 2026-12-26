"""Check localized finance controls without altering displayed source values."""
from io import BytesIO
import os
from pathlib import Path
import re
import threading
import unittest

from werkzeug.serving import make_server

from app import app
from app.eur_store import EurReceiptStore
from app.finance_store import FinanceStore
from tests.finance_scan_fixtures import sample_pdf
from tests.http_api_fixture import PublicHttpTestCase
from tests.test_finance_statement_segment_http import (
    CSV_PREVIEW_FIXTURES, CSV_PREVIEW_IBANS, CSV_PREVIEW_LOCALES, URL,
)


class FinanceOriginalTextBrowserTests(PublicHttpTestCase):
    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_FINANCE_TEXT_BROWSER") == "1",
                         "run on the prepared Chromium runner")
    def test_bank_and_receipt_values_are_not_translated(self):
        from playwright.sync_api import expect, sync_playwright

        root = Path(app.config["DOCUMENT_ROOT"])
        store = FinanceStore(root)
        receipts = EurReceiptStore(root)
        account = store.create_account({"name": "Konto (Demo)"}, "owner")["account_id"]
        party, purpose, merchant = "Zeit Technik", "Notizen · Beleg ZZ", "Dokumente Handel"
        tx, _ = store.import_bank_transaction({
            "account_id": account, "booking_date": "2026-10-25", "amount_cents": -2490,
            "counterparty_name": party, "purpose": purpose, "bank_transaction_id": "original-text-demo",
        }, "owner")
        receipt, created = receipts.create_from_upload({
            "direction": "expense", "party": merchant, "receipt_number": "Zeit-17",
            "receipt_date": "2026-10-05", "payment_method": "card", "category": "Test",
            "business_purpose": "Synthetische Sammelzahlung", "gross": "10,00", "vat_rate": "0",
        }, BytesIO(sample_pdf()), "Teilbeleg.pdf", "owner", max_bytes=1024 * 1024)
        self.assertTrue(created)
        indistinguishable = "Nordlicht Handel"
        comparable = []
        for gross in ("40.00", "65.00"):
            candidate, created = receipts.create_from_upload({
                "direction": "expense", "party": indistinguishable, "receipt_date": "2026-10-05",
                "payment_method": "card", "category": "Test", "business_purpose": "Synthetic",
                "gross": gross, "vat_rate": "0",
            }, BytesIO(sample_pdf()), f"Beleg-{gross}.pdf", "owner", max_bytes=1024 * 1024)
            self.assertTrue(created)
            comparable.append(candidate)
        tx_id = tx["transaction_id"]
        original = store.bank_transaction(tx_id, "owner")
        cookie_name = app.config.get("SESSION_COOKIE_NAME", "session")
        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            origin = f"http://127.0.0.1:{server.server_port}"
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as pw:
                    chromium = pw.chromium.launch()
                    try:
                        for language, detail, assign, choose, confirm in (
                            ("de", "Buchungsdetails", "Zuordnen", "Vorhandenen Beleg auswählen", "Zuordnung bestätigen"),
                            ("en", "Booking details", "Assign", "Choose an existing receipt", "Confirm assignment"),
                        ):
                            with self.subTest(language=language):
                                with self.client.session_transaction() as state:
                                    state["simpleoffice_language"] = language
                                cookie = self.client.get_cookie(cookie_name)
                                with chromium.new_context(viewport={"width": 390, "height": 850}) as context:
                                    context.add_cookies([{"name": cookie_name, "value": cookie.value, "url": origin}])
                                    page = context.new_page()
                                    page.goto(origin + "/documents/business/bookkeeping/finances?account_id=" + account)
                                    row = page.locator("#bank-booking-" + tx_id)
                                    expect(row.get_by_text(party, exact=True)).to_be_visible()
                                    row.get_by_text(detail, exact=True).press("Enter")
                                    expect(row.get_by_text(purpose, exact=True)).to_be_visible()
                                    link = row.get_by_role("link", name=assign, exact=True)
                                    expect(link).to_have_accessible_description(re.compile(re.escape(party)))
                                    link.press("Enter")
                                    view = page.locator("#main-content")
                                    expect(view.get_by_text(party, exact=True)).to_be_visible()
                                    expect(view.get_by_text(purpose, exact=True)).to_be_visible()
                                    view.get_by_role("link", name=choose, exact=True).press("Enter")
                                    expect(view.get_by_role("heading", name=merchant, exact=True)).to_be_visible()
                                    expect(view.get_by_text("Zeit-17", exact=True)).to_be_visible()
                                    original_card = view.get_by_role("region", name=merchant, exact=True)
                                    expect(original_card).to_have_count(1)
                                    expect(original_card.get_by_role("button", name=confirm, exact=True)
                                           ).to_have_accessible_description(re.compile(re.escape(merchant)))
                                    duplicate_cards = view.get_by_role("region", name=indistinguishable, exact=True)
                                    expect(duplicate_cards).to_have_count(2)
                                    amount_label = ("Amount to assign (EUR)" if language == "en"
                                                    else "Zuordnungsbetrag (EUR)")
                                    for gross in ("40.00", "65.00"):
                                        literal = (gross if language == "en" else gross.replace(".", ",")) + " EUR"
                                        card = duplicate_cards.filter(has_text=literal)
                                        expect(card).to_have_count(1)
                                        amount = card.locator('input[name="allocated_amount"]')
                                        action = card.get_by_role("button", name=confirm, exact=True)
                                        expect(card.locator("label .so-field-help")).to_be_visible()
                                        expect(amount).to_have_accessible_name(amount_label)
                                        expect(amount).to_have_value("24.90")
                                        description = re.compile(re.escape(indistinguishable) + r".*" + re.escape(literal))
                                        expect(amount).to_have_accessible_description(description)
                                        expect(action).to_have_accessible_description(description)
                                        amount.press("Tab")
                                        expect(action).to_be_focused()
                    finally:
                        chromium.close()
            finally:
                server.shutdown()
                thread.join(timeout=5)
        self.assertEqual(original, store.bank_transaction(tx_id, "owner"))
        self.assertEqual(receipt, receipts.get(receipt["receipt_id"], "owner"))
        for candidate in comparable:
            self.assertEqual(candidate, receipts.get(candidate["receipt_id"], "owner"))
        self.assertEqual([], store.transaction_matches(tx_id, "owner"))
        self._assert_csv_counterparty_labels_and_keyboard_preview()

    def _assert_csv_counterparty_labels_and_keyboard_preview(self):
        from playwright.sync_api import sync_playwright

        store = FinanceStore(app.config["DOCUMENT_ROOT"])
        own = store.create_account({"name": "CSV browser fixture"}, "owner")["account_id"]
        foreign = store.create_account({"name": "Foreign CSV fixture"}, "other")["account_id"]
        cookie_name = app.config.get("SESSION_COOKIE_NAME", "session")
        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            origin = f"http://127.0.0.1:{server.server_port}"
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as pw:
                    chromium = pw.chromium.launch()
                    try:
                        for labels in CSV_PREVIEW_LOCALES:
                            lang = labels[0]
                            with self.client.session_transaction() as state:
                                state["simpleoffice_language"] = lang
                            cookie = self.client.get_cookie(cookie_name)
                            for width in (390, 1280):
                                for filename, raw, expected in CSV_PREVIEW_FIXTURES:
                                    with self.subTest(lang=lang, width=width, filename=filename):
                                        with chromium.new_context(viewport={"width": width, "height": 850}) as context:
                                            context.add_cookies([{
                                                "name": cookie_name, "value": cookie.value, "url": origin,
                                            }])
                                            page = context.new_page()
                                            self._check_csv_preview(page, origin, own, foreign,
                                                                    filename, raw, expected, labels)
                    finally:
                        chromium.close()
            finally:
                server.shutdown()
                thread.join(timeout=5)
        for account, actor in ((own, "owner"), (foreign, "other")):
            self.assertEqual([], store.bank_transactions(account, actor))
            self.assertEqual([], store.statement_imports(account, actor))

    def _check_csv_preview(self, page, origin, own, foreign, filename, raw, expected, labels):
        from playwright.sync_api import expect

        _, heading, party, warning, fresh, review, region_name, cancel, check, submit = labels
        page.goto(origin + URL)
        upload = page.locator("form[action$='/statements/preview']")
        upload.locator("#statement").set_input_files({
            "name": filename, "mimeType": "text/csv", "buffer": raw,
        })
        account = upload.locator("#import-account")
        account.select_option(own)
        account.focus()
        page.keyboard.press("Tab")
        expect(upload.get_by_role("button", name=check, exact=True)).to_be_focused()
        page.keyboard.press("Enter")
        view = page.locator("#main-content")
        expect(view.get_by_role("heading", name=heading, exact=True)).to_be_visible()
        region = view.get_by_role("region", name=region_name, exact=True)
        expect(region.get_by_role("columnheader", name=party, exact=True)).to_be_visible()
        rows = region.locator("tbody tr")
        expect(rows).to_have_count(len(expected))
        for index, (marker, masked, unverified, duplicate) in enumerate(expected):
            cells = rows.nth(index).locator("td")
            expect(cells.nth(1)).to_contain_text(marker)
            expect(cells.nth(1).locator("small")).to_have_text((warning + ": " if unverified else "") + masked)
            expect(cells.nth(3)).to_have_text(review if duplicate else fresh)
        for iban in CSV_PREVIEW_IBANS:
            expect(view).not_to_contain_text(iban)
        target = view.locator("#account-0")
        expect(target).to_have_value(own)
        expect(target.locator(f'option[value="{foreign}"]')).to_have_count(0)
        # The global UI adds a keyboard-accessible field-help button before the select.
        expect(target).to_have_attribute("data-so-help-ready", "1")
        target_help = view.locator('label[for="account-0"] .so-field-help[role="button"][tabindex="0"]')
        expect(target_help).to_be_visible()
        cancel_link = view.get_by_role("link", name=cancel, exact=True)
        cancel_link.focus()
        page.keyboard.press("Tab")
        expect(region).to_be_focused()
        if region.evaluate("(element) => element.scrollWidth > element.clientWidth"):
            page.keyboard.press("ArrowRight")
            page.wait_for_function("(element) => element.scrollLeft > 0", arg=region.element_handle())
        page.keyboard.press("Tab")
        expect(target_help).to_be_focused()
        page.keyboard.press("Tab")
        expect(target).to_be_focused()
        page.keyboard.press("Tab")
        expect(view.get_by_role("button", name=submit, exact=True)).to_be_focused()
        cancel_link.press("Enter")
        expect(page.locator("form[action$='/statements/preview'] #statement")).to_be_visible()
