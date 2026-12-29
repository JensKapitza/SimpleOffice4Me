"""Hosted keyboard acceptance of explicit multi-original scan evidence review."""
import importlib.util
import os
import re
import shutil
import unittest

from app import app
from tests import test_finance_scan_multi_review_http as multi_fixture


@unittest.skipUnless(os.environ.get("SIMPLEOFFICE_FINANCE_SCAN_BROWSER") == "1"
                     and importlib.util.find_spec("playwright"), "run on the prepared Chromium runner")
class ScanMultiReviewBrowserTests(unittest.TestCase):
    def test_complete_three_originals_choose_and_confirm_by_keyboard_de_en(self):
        from playwright.sync_api import sync_playwright
        from tests.test_inventory_work_hub_browser import app_origin

        for command in ("pdftotext", "pdftoppm"):
            self.assertIsNotNone(shutil.which(command), f"Missing required PDF tool: {command}")
        executable = os.environ.get("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH") or None
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=executable)
            try:
                for width, language in ((390, "de"), (1280, "en")):
                    with self.subTest(width=width, language=language):
                        fixture = multi_fixture.ScanMultiReviewHTTPTests()
                        try:
                            fixture.setUp()
                            with fixture.client.session_transaction() as state:
                                state["simpleoffice_language"] = language
                            cookie_name = app.config["SESSION_COOKIE_NAME"]
                            cookie = fixture.client.get_cookie(cookie_name)
                            self.assertIsNotNone(cookie)
                            before = fixture.base.money_snapshot(), fixture.original_state()
                            with app_origin(drain_requests=True) as origin:
                                context = browser.new_context(viewport={"width": width, "height": 850})
                                try:
                                    context.add_cookies([{"name": cookie_name, "value": cookie.value, "url": origin}])
                                    page = context.new_page()
                                    self._walk(page, origin, fixture, language)
                                finally:
                                    context.close()
                            self.assertEqual(before, (fixture.base.money_snapshot(), fixture.original_state()))
                            row, = fixture.links()
                            source = fixture.sources[1]
                            self.assertEqual((fixture.tx1 if language == "de" else fixture.tx2,
                                              source["document_id"], source["sha256"], 1),
                                             (row["transaction_id"], row["document_id"],
                                              row["revision_sha256"], row["physical_page"]))
                        finally:
                            fixture.doCleanups()
            finally:
                browser.close()

    def _tab_to(self, page, target, *, intermediate=(), limit=4):
        """Use actual sequential focus, permitting only the expected local help/scroll stop."""
        from playwright.sync_api import expect

        expect(target).to_be_visible()
        trace = []
        for _ in range(limit):
            page.keyboard.press("Tab")
            if target.evaluate("(node) => node === document.activeElement"):
                expect(target).to_be_focused()
                return
            trace.append(page.evaluate("""() => {
                const node = document.activeElement;
                return node ? {tag: node.tagName, id: node.id, role: node.getAttribute('role'),
                    type: node.getAttribute('type'), classes: Array.from(node.classList)} : null;
            }"""))
            if not any(stop.count() == 1 and stop.evaluate("(node) => node === document.activeElement")
                       for stop in intermediate):
                self.fail(f"Unexpected keyboard focus before target: {trace}")
        self.fail(f"Keyboard target not reached in {limit} Tabs: {trace}")

    def _walk(self, page, origin, fixture, language):
        from playwright.sync_api import expect

        en = language == "en"
        heading = "Review saved statement PDFs" if en else "Gespeicherte Auszugs-PDFs prüfen"
        page.goto(origin + fixture.url)
        expect(page.get_by_role("heading", name=heading)).to_be_visible()
        page.locator("#batch-account").select_option(fixture.fields["account_id"])
        page.locator("#batch-profile").select_option(fixture.fields["profile"])
        page.locator("#batch-number").fill(fixture.fields["statement"])
        page.locator("#batch-month").fill(fixture.fields["month"])
        for i in range(3):
            page.locator(f"#batch-src-{i}").select_option(fixture.fields[f"source_{i}"])
            expect(page.locator(f"#batch-pg-{i}")).to_have_value("1")
        declared = page.locator("#batch-confirmed")
        expect(declared).not_to_be_checked()
        page.locator("#batch-pg-3").focus()
        self._tab_to(page, declared)
        page.keyboard.press("Space")
        expect(declared).to_be_checked()
        preview = page.get_by_role("button", name="Open preview" if en else "Vorschau öffnen")
        self._tab_to(page, preview, intermediate=(page.locator("label[for=batch-confirmed] .so-field-help"),))
        page.keyboard.press("Enter")
        result = page.locator("section[aria-labelledby=batch-review-title]")
        expect(result).to_contain_text("All printed pages are in this selection." if en else
                                       "Alle gedruckten Seiten sind in dieser Auswahl.", timeout=30_000)
        expect(result).to_contain_text("Amounts and balances are not confirmed." if en else
                                       "Beträge und Salden sind nicht bestätigt.")
        expect(result.locator("article")).to_have_count(3)
        expect(result.locator("button[name=review_row]")).to_have_count(3)
        self.assertEqual((), fixture.links())
        source = fixture.sources[1]
        original = result.locator(f'a[href="/documents/{source["document_id"]}"]')
        expect(original).to_contain_text("separate-2.pdf")
        action = result.get_by_role("button", name=re.compile(
            r"Compare existing booking.*Printed 2\x2f3.*Lines" if en else
            r"Vorhandene Buchung vergleichen.*Gedruckt 2\x2f3.*Zeilen"))
        expect(action).to_have_attribute("value", "1:0")
        original.focus()
        self._tab_to(page, action, intermediate=(result.locator(
            f'article:has(a[href="/documents/{source["document_id"]}"]) .table-responsive'),))
        page.keyboard.press("Enter")
        complete = page.get_by_role("region", name="Complete selected statement" if en else
                                    "Vollständige Auszugsauswahl")
        expect(complete).to_be_visible(timeout=30_000)
        expect(complete.locator("li")).to_have_count(3)
        for i in range(1, 4):
            expect(complete.locator("li").nth(i - 1)).to_contain_text(f"separate-{i}.pdf")
            expect(complete.locator("li").nth(i - 1)).to_contain_text(f"{i}/3")
        choices = page.get_by_role("radio")
        expect(choices).to_have_count(2)
        self.assertEqual({fixture.tx1, fixture.tx2}, set(choices.evaluate_all("items => items.map(item => item.value)")))
        expect(page.locator("input[name=review_transaction]:checked")).to_have_count(0)
        transaction = fixture.tx2 if en else fixture.tx1
        selected = page.get_by_role("radio", name=re.compile(re.escape(transaction)))
        main = page.locator("#main-content")
        main.focus()
        expect(main).to_be_focused()
        self._tab_to(page, choices.first)
        expect(page.locator("input[name=review_transaction]:checked")).to_have_count(0)
        if not selected.evaluate("(node) => node === document.activeElement"):
            page.keyboard.press("ArrowDown")
            expect(selected).to_be_focused()
        page.keyboard.press("Space")
        expect(selected).to_be_checked()
        review = page.get_by_role("button", name="Review selected booking" if en else "Ausgewählte Buchung prüfen")
        # An unchecked radio is not a sequential focus stop, but its own
        # generated field-help button is. Both local help buttons are reachable.
        choice_help = tuple(page.locator(f'label[for="{choices.nth(index).get_attribute("id")}"] .so-field-help')
                            for index in range(2))
        self._tab_to(page, review, intermediate=choice_help)
        page.keyboard.press("Enter")
        confirm = page.get_by_role("checkbox", name="I explicitly confirm this source row belongs to the selected existing booking." if en else
                                   "Ich bestätige ausdrücklich, dass diese Quellzeile zur ausgewählten vorhandenen Buchung gehört.")
        expect(confirm).to_be_visible(timeout=30_000)
        expect(confirm).not_to_be_checked()
        expect(page.locator("#scan-review-receipt")).to_have_count(1)
        expect(complete).to_be_visible()
        self.assertEqual((), fixture.links())
        main.focus()
        expect(main).to_be_focused()
        self._tab_to(page, confirm)
        page.keyboard.press("Space")
        expect(confirm).to_be_checked()
        save = page.get_by_role("button", name="Save evidence link only" if en else "Nur Belegzuordnung speichern")
        self._tab_to(page, save, intermediate=(page.locator("label[for=scan-confirm-link] .so-field-help"),))
        page.keyboard.press("Enter")
        expect(page.get_by_role("status").filter(has_text="Evidence link saved; booking unchanged" if en else
                                                "Belegzuordnung gespeichert; Buchung unverändert")).to_be_visible(timeout=30_000)
        expect(page.get_by_role("link", name="Original PDF" if en else "Original-PDF")).to_have_attribute(
            "href", f"/documents/{source['document_id']}")
        expect(page.locator("#main-content")).to_contain_text(source["sha256"])
        expect(page.locator("#main-content")).to_contain_text(transaction)
        expect(page.locator("#scan-review-receipt")).to_have_count(0)
