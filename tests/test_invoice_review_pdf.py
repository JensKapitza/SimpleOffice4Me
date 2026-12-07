"""Shareable review PDF omits internal metadata and payment instructions."""
import io
import unittest

from pypdf import PdfReader

from app.invoice_review_pdf import invoice_review_pdf


class ReviewPdfTests(unittest.TestCase):
    def draft(self):
        return {
            "status": "draft", "invoice_number": "NEVER-ISSUED-42",
            "issue_date": "2026-12-07", "service_date": "2026-12-06",
            "due_date": "2026-12-21", "payment_terms": "Sofort bezahlen",
            "buyer": {"label": "Kundschaft GmbH\nKundenweg 1", "email": "internal-address@example.test"},
            "seller": {"name": "Büro GmbH", "iban": "DE89370400440532013000", "bank": "Privatkonto"},
            "lines": [{
                "line_id": n, "description": "Beratung & Einrichtung", "quantity": "1", "unit": "C62",
                "net_unit_price": "10.00", "vat_rate": "19", "net_total": "10.00",
                "category": "Interne Kategorie", "source_id": "Projektreferenz-nicht-freigeben",
            } for n in range(1, 101)],
            "totals": {"net": "1000.00", "tax": "190.00", "gross": "1190.00"},
            "settlement": {"customer_credit": "123.00", "bank_due": "1067.00"},
            "template_id": "firma-und-privat",
        }

    def test_every_page_marked_and_contains_only_discussion_fields(self):
        pdf = PdfReader(io.BytesIO(invoice_review_pdf(self.draft())))
        self.assertGreater(len(pdf.pages), 1)
        pages = [page.extract_text() for page in pdf.pages]
        for page in pages:
            self.assertIn("ZUR FREIGABE - KEINE RECHNUNG - NICHT ZAHLEN", page)
        text = "\n".join(pages)
        for expected in ("Kundschaft GmbH", "Büro GmbH", "Beratung & Einrichtung", "1190.00"):
            self.assertIn(expected, text)
        for private in ("NEVER-ISSUED-42", "internal-address", "Privatkonto", "DE893704",
                        "Sofort bezahlen", "Interne Kategorie", "Projektreferenz-nicht-freigeben", "1067.00"):
            self.assertNotIn(private, text)
        self.assertFalse(pdf.attachments)

    def test_finalized_invoice_cannot_be_used_as_editable_review(self):
        with self.assertRaises(ValueError):
            invoice_review_pdf({**self.draft(), "status": "open"})
