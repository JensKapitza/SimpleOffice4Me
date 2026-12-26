"""Template regression for the full, escaped purpose in batch review."""
from collections import namedtuple
import os
from pathlib import Path
import unittest

from bs4 import BeautifulSoup
from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader, select_autoescape


class StatementBatchPurposeTests(unittest.TestCase):
    def render(self, language):
        root = Path(__file__).resolve().parents[1]
        env = Environment(
            loader=ChoiceLoader([
                DictLoader({"layout.html": '<html lang="{{ g.language }}"><body><p>Oberflächenprobe</p>'
                            '{% block body %}{% endblock %}</body></html>'}),
                FileSystemLoader(root / "templates"),
            ]),
            autoescape=select_autoescape(),
        )
        prefix = "Gemeinsamer langer Buchungszweck " * 8

        def row(purpose, index, warnings):
            return {
                "booking_date": None, "cells": {"purpose": purpose, "counterparty": "Lokale Gegenpartei"},
                "amount_cents": 2490, "balance_cents": None,
                "warnings": warnings, "evidence": [{"row_number": index, "source": "pdf_text"}],
            }

        source = namedtuple("Source", "document_id physical_page")("test-document", 1)
        return env.get_template("finance/scan_batch.html").render(
            g={"language": language}, url_for=lambda endpoint, **_: "/" + endpoint,
            profiles=[], accounts=[], error=None, labels={source: "Synthetischer Auszug"},
            result={"scan": {"page_status": "complete", "missing_pages": []}, "pages": [{
                "source": source, "scan": {"folio": None}, "balances": [], "rows": [
                    row(prefix + "TEST-0041 <Referenz>", 11, ["missing_year"]),
                    row(prefix + "TEST-0042", 12, ["missing_year"]),
                    row("Kurzer Zweck", 13, []),
                ],
            }]},
        )

    def test_long_purposes_keep_distinct_escaped_suffixes(self):
        for language, label, warning, evidence, page_label, line_label in (
            ("de", "Vollständigen Zweck anzeigen", "Zeile prüfen", "PDF-Text", "PDF-Seite", "Zeile"),
            ("en", "Show full purpose", "Check row", "PDF text", "PDF page", "line"),
        ):
            with self.subTest(language=language):
                html = self.render(language)
                self.assertEqual(html.count("<details>"), 2)
                self.assertEqual(html.count(label), 2)
                self.assertIn("TEST-0041 &lt;Referenz&gt;</div>", html)
                self.assertIn("TEST-0042</div>", html)
                self.assertNotIn("<Referenz>", html)
                self.assertEqual(html.count(warning), 2)
                rows = BeautifulSoup(html, "html.parser").select("tbody tr")
                expected_purposes = ("TEST-0041 <Referenz>", "TEST-0042", "Kurzer Zweck")
                self.assertEqual(len(expected_purposes), len(rows))
                for line, (row, purpose) in enumerate(zip(rows, expected_purposes, strict=True), start=11):
                    cells = row.find_all("td", recursive=False)
                    purpose_cell = cells[1].select_one("details div") if line < 13 else cells[1]
                    self.assertTrue(purpose_cell.get_text(" ", strip=True).endswith(purpose))
                    source = " ".join(cells[-1].get_text(" ", strip=True).split())
                    self.assertEqual(f"{page_label} 1 · {evidence} · {line_label} {line}", source)
                self.assertEqual(html.count('<summary><span translate="no">'), 2)
                self.assertIn('<span translate="no">Kurzer Zweck</span>', html)
                self.assertEqual(html.count('<span translate="no">Lokale Gegenpartei</span>'), 3)
                self.assertNotIn("<form", html)

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_FINANCE_SCAN_BROWSER") == "1",
                         "run on the prepared Chromium runner")
    def test_long_purposes_open_by_keyboard_without_navigation(self):
        from playwright.sync_api import expect, sync_playwright

        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.getenv("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH") or None)
            try:
                for width, language in ((390, "de"), (1280, "en")):
                    with self.subTest(width=width, language=language):
                        page = browser.new_page(viewport={"width": width, "height": 850})
                        try:
                            requests = []
                            page.on("request", lambda request: requests.append(request.url))
                            page.set_content(self.render(language))
                            before = page.url
                            details = page.locator("tbody details")
                            expect(details).to_have_count(2)
                            if language == "en":
                                page.evaluate("""() => { window.SimpleOfficeTranslations = {
                                    'Oberflächenprobe': 'UI probe',
                                    'Buchungszweck': 'Payment purpose',
                                    'Kurzer Zweck': 'Short purpose',
                                    'Lokale Gegenpartei': 'Local counterparty'
                                }; }""")
                                script = Path(__file__).resolve().parents[1] / "static" / "js" / "i18n.js"
                                page.add_script_tag(path=str(script))
                                expect(page.get_by_text("UI probe", exact=True)).to_be_visible()
                            expect(details.nth(0).locator("summary")).to_contain_text("Buchungszweck")
                            expect(page.get_by_text("Lokale Gegenpartei", exact=True)).to_have_count(3)
                            first = details.nth(0)
                            second = details.nth(1)
                            expect(first.get_by_text("TEST-0041", exact=False)).to_be_hidden()
                            expect(second.get_by_text("TEST-0042", exact=False)).to_be_hidden()
                            page.keyboard.press("Tab")  # Source document link
                            page.keyboard.press("Tab")
                            expect(first.locator("summary")).to_be_focused()
                            page.keyboard.press("Enter")
                            expect(first.get_by_text("TEST-0041", exact=False)).to_be_visible()
                            expect(first.locator("div")).to_contain_text("Buchungszweck")
                            expect(second.get_by_text("TEST-0042", exact=False)).to_be_hidden()
                            page.keyboard.press("Tab")
                            expect(second.locator("summary")).to_be_focused()
                            page.keyboard.press("Space")
                            expect(second.get_by_text("TEST-0042", exact=False)).to_be_visible()
                            page.keyboard.press("Space")
                            expect(second.get_by_text("TEST-0042", exact=False)).to_be_hidden()
                            expect(page.get_by_text("Kurzer Zweck")).to_be_visible()
                            self.assertEqual(before, page.url)
                            self.assertEqual([], requests)
                        finally:
                            page.close()
            finally:
                browser.close()
