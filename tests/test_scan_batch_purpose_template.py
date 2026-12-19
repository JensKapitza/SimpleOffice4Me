"""Template regression for the full, escaped purpose in batch review."""
from collections import namedtuple
from pathlib import Path
import unittest

from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader, select_autoescape


class StatementBatchPurposeTests(unittest.TestCase):
    def render(self, language):
        root = Path(__file__).resolve().parents[1]
        env = Environment(
            loader=ChoiceLoader([
                DictLoader({"layout.html": "{% block body %}{% endblock %}"}),
                FileSystemLoader(root / "templates"),
            ]),
            autoescape=select_autoescape(),
        )
        prefix = "Gemeinsamer langer Buchungszweck " * 8

        def row(purpose, index, warnings):
            return {
                "booking_date": None, "cells": {"purpose": purpose},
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
        for language, label, warning, evidence in (
            ("de", "Vollständigen Zweck anzeigen", "Zeile prüfen", "PDF-Text"),
            ("en", "Show full purpose", "Check row", "PDF text"),
        ):
            with self.subTest(language=language):
                html = self.render(language)
                self.assertEqual(html.count("<details>"), 2)
                self.assertEqual(html.count(label), 2)
                self.assertIn("TEST-0041 &lt;Referenz&gt;</div>", html)
                self.assertIn("TEST-0042</div>", html)
                self.assertNotIn("<Referenz>", html)
                self.assertEqual(html.count(warning), 2)
                self.assertIn(f"{evidence} · 11", html)
                self.assertIn(f"{evidence} · 12", html)
                self.assertIn("Kurzer Zweck", html)
                self.assertNotIn("<form", html)
