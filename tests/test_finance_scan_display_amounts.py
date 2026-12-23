"""Both read-only statement previews display the same integer amounts."""
from collections import namedtuple
from pathlib import Path
import re
import unittest

from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader, select_autoescape


class StatementPreviewAmountTests(unittest.TestCase):
    def setUp(self):
        templates = Path(__file__).resolve().parents[1] / "templates"
        self.env = Environment(loader=ChoiceLoader([
            DictLoader({"layout.html": "{% block body %}{% endblock %}"}),
            FileSystemLoader(templates),
        ]), autoescape=select_autoescape())

    def render(self, language):
        common = dict(
            g={"language": language}, url_for=lambda endpoint, **_: "/" + endpoint,
            csrf_token=lambda: "fixture", get_flashed_messages=lambda: [],
        )
        source = namedtuple("Source", "document_id physical_page")("demo", 2)
        amounts = (12500, -1500, 0, None)
        printed = {"number": 1, "total": 3}
        batch = self.env.get_template("finance/scan_batch.html").render(
            **common, profiles=[], accounts=[], labels={source: "Demo"},
            result={"scan": {"page_status": "missing", "missing_pages": [2, 3]}, "pages": [{
                "source": source, "scan": {"folio": printed},
                "balances": [{"kind": "opening", "cents": 12500, "row_number": 5},
                             {"kind": "closing", "cents": -1500, "row_number": 16}],
                "rows": [{
                    "cells": {"purpose": "Demo"}, "amount_cents": value, "balance_cents": amounts[-i-1],
                    "evidence": [{"row_number": i + 10, "source": "pdf_text"}],
                } for i, value in enumerate(amounts)],
            }]},
        )
        sample = self.env.get_template("finance/scan_sample.html").render(
            **common, archive={"document_id": "demo", "name": "Demo", "sha256": "fixture"},
            archive_structured={"total_rows": 4, "shows_balance": True, "folio": printed, "rows": [{
                "cells": {"purpose": "Demo"}, "amount": value, "balance": amounts[-i-1],
                "source": "pdf_text", "page": 2, "lines": [i + 10],
            } for i, value in enumerate(amounts)]},
        )
        return batch, sample

    def test_batch_and_sample_show_exact_signed_amounts_and_preserve_sources(self):
        for language, separator, unconfirmed, source_label, page_label, line_label in (
            ("de", ",", "Unbestätigt", "PDF-Text", "PDF-Seite", "Zeile"),
            ("en", ".", "Unconfirmed", "PDF text", "PDF page", "line"),
        ):
            with self.subTest(language=language):
                batch, sample = self.render(language)
                expected = [f"125{separator}00", f"-15{separator}00", f"0{separator}00", "–"]
                batch_sources = [f"{page_label} 2 · {source_label} · {line_label} {n}" for n in range(10, 14)]
                sample_sources = [f"{source_label} · 2 / {n}" for n in range(10, 14)]
                for html, first, sources in ((batch, 2, batch_sources), (sample, 3, sample_sources)):
                    grid = re.search(r"<tbody>(.*?)</tbody>", html, re.S).group(1)
                    rows = re.findall(r"<tr>(.*?)</tr>", grid, re.S)
                    cells = [re.findall(r"<td(?:\s[^>]*)?>(.*?)</td>", row, re.S) for row in rows]
                    self.assertEqual(expected, [row[first].strip() for row in cells])
                    self.assertEqual(expected[::-1], [row[first + 1].strip() for row in cells])
                    self.assertEqual(sources, [" ".join(row[-1].split()) for row in cells])
                self.assertIn(f"{expected[0]} · {unconfirmed}", batch)
                self.assertIn(f"{expected[1]} · {unconfirmed}", batch)
                self.assertIn("PDF-Seite 2" if language == "de" else "PDF page 2", batch)
                self.assertIn("keine Buchungen" if language == "de" else "not bookings", batch)
                self.assertNotIn("<form", batch)
                self.assertNotIn(" EUR", batch)
