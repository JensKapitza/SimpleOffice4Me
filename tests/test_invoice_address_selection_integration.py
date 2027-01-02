"""Store and PDF regressions for revision-bound recipient selection."""
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from werkzeug.datastructures import MultiDict
from pypdf import PdfReader

from app.business_documents import address_labels, invoice, save_invoice_draft
from app.business_document_generation import _invoice_content_pdf, _invoice_store_path
from app.contact_extensions import ContactCRMStore
from app.contact_store import ContactStore
from app.document_store import atomic_json_write
from app.invoice_addresses import invoice_address_options
from app.invoice_draft_exchange import export_draft, preview_exchange

SELLER = {"seller_name": "Seller", "seller_street": "Seller Street 2", "seller_postal": "10117",
          "seller_city": "Berlin", "currency": "EUR"}


def address(role, street):
    return {"type": role, "street": street, "postal": "47137", "city": "Duisburg", "country": "DE"}


class InvoiceAddressStoreTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.contacts = ContactStore(self.root)
        self.crm = ContactCRMStore(self.root)
        self.cid = self.contacts.upsert({"display_name": "Customer"}, "owner")["contact_id"]
        self.old = address("billing", "Original Street 1")
        self.shipping = address("shipping", "Depot Street 2")
        self.crm.save(self.cid, {"addresses": [self.old, self.shipping]}, "owner")
        for mocked in (
            patch("app.business_documents.business_settings", return_value=SELLER),
            patch("app.business_documents._business_template_choices", return_value=[{"template_id": "test"}]),
            patch("app.business_documents._business_template", return_value={"template_id": "test"}),
        ):
            mocked.start()
            self.addCleanup(mocked.stop)

    def options(self):
        contact = self.contacts.get(self.cid, "owner")
        return invoice_address_options(contact, address_labels(contact, self.crm.record(self.cid))[1])

    def form(self, selector):
        return MultiDict({"address_mode": "existing", "address": selector,
                          "recipient_type": "private", "recipient_contact": "Customer",
                          "line_description": "Consulting", "line_quantity": "1",
                          "line_net_price": "10", "line_vat_rate": "19",
                          "issue_date": "2026-12-01", "service_date": "2026-12-01"})

    def test_reorder_stale_selection_and_legacy_snapshot_reopen_pdf(self):
        selector = self.options()[0]["id"]
        self.crm.save(self.cid, {"addresses": [self.shipping, self.old]}, "owner")
        form = self.form(selector)
        row = save_invoice_draft(self.root, self.cid, form, "owner")
        self.assertEqual("Original Street 1", row["buyer"]["street"])
        self.assertEqual(selector, row["buyer"]["address_id"])
        path = _invoice_store_path(self.root, row["invoice_id"])
        row["buyer"]["address_id"] = "crm-0"  # historical format, intentionally ambiguous now
        atomic_json_write(path, row)
        old_buyer = row["buyer"].copy()
        self.crm.save(self.cid, {"addresses": [address("billing", "Changed Street 9")]}, "owner")
        form["draft_updated_at"] = row["updated_at"]
        before = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "gespeicherte Rechnungsadresse"):
            save_invoice_draft(self.root, self.cid, form, "owner", row["invoice_id"])
        self.assertEqual(before, path.read_bytes())
        form["address_mode"] = "snapshot"
        form["recipient_contact"] = "Forged name"
        form["line_quantity"] = "2"
        saved = save_invoice_draft(self.root, self.cid, form, "owner", row["invoice_id"])
        self.assertEqual(old_buyer, saved["buyer"])
        self.assertEqual("23.80", saved["totals"]["gross"])
        persisted = invoice(self.root, saved["invoice_id"])
        text = "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(_invoice_content_pdf(persisted))).pages)
        self.assertIn("Original Street 1", text)
        self.assertNotIn("Changed Street 9", text)
        self.assertNotIn("Forged name", text)
        self.assertEqual(old_buyer, persisted["buyer"])
        payload = export_draft(persisted)
        exchanged_form, exchanged = preview_exchange(self.root, persisted, payload, "owner")
        self.assertEqual("snapshot", exchanged_form["address_mode"])
        self.assertEqual(old_buyer, exchanged["buyer"])
        form["draft_updated_at"] = saved["updated_at"]
        form["address_mode"] = "existing"
        form["address"] = self.options()[0]["id"]
        form["recipient_contact"] = "Customer"
        refreshed = save_invoice_draft(self.root, self.cid, form, "owner", saved["invoice_id"])
        self.assertEqual("Changed Street 9", refreshed["buyer"]["street"])

    def test_reader_cannot_retain_snapshot_or_modify_existing_invoice(self):
        row = save_invoice_draft(self.root, self.cid, self.form(self.options()[0]["id"]), "owner")
        self.contacts.share(self.cid, [], "owner", readers=["reader"])
        form = self.form("")
        form["address_mode"] = "snapshot"; form["draft_updated_at"] = row["updated_at"]
        path = _invoice_store_path(self.root, row["invoice_id"])
        before = path.read_bytes()
        with self.assertRaises(PermissionError):
            save_invoice_draft(self.root, self.cid, form, "reader", row["invoice_id"])
        self.assertEqual(before, path.read_bytes())
        with self.assertRaises(ValueError):
            save_invoice_draft(self.root, self.cid, form, "owner")


if __name__ == "__main__":
    unittest.main()
