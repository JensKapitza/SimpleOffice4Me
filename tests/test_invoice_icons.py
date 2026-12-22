"""Template-level contracts complement the real invoice/browser route tests."""
from pathlib import Path
import unittest


class InvoiceActionTemplateTests(unittest.TestCase):
    def test_invoice_actions_have_localized_text_and_existing_targets(self):
        templates = Path(__file__).resolve().parents[1] / "templates" / "documents"
        actions = {
            "customer_billing.html": ("billing.new_invoice", "billing.download_all", "billing.customer_archive",
                                      ".contact_invoice", ".customer_invoice_archive", ".customer_document_archive_download"),
            "invoice_overview.html": ("invoice.open", "billing.download", ".invoice_detail", ".invoice_download"),
            "invoice_detail.html": ("billing.download", "invoice.pdf", "EÜR", "Related invoices", "Verknüpfen",
                                    ".invoice_download", "documents.detail", "contact_audit.euer.overview"),
            "contact_invoice.html": ("Edit invoice draft", "Rechnungsentwurf bearbeiten",
                                     "Create invoice draft", "Rechnungsentwurf anlegen"),
            "v3_finance_detail.html": ("Successors", "Nachfolger", "Predecessor", "Vorgänger",
                                       "v3_finance.detail", "row.title", "item.predecessor_id"),
        }
        for template, contracts in actions.items():
            content = (templates / template).read_text(encoding="utf-8")
            self.assertNotRegex(content, r'class="fa(?:s|r|b|-solid|-regular|-brands)\b')
            for token in contracts:
                with self.subTest(template=template, token=token):
                    self.assertIn(token, content)
