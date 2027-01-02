"""Authenticated invoice UI roundtrip for a stale selection and a stored recipient."""
from pathlib import Path
from unittest.mock import patch

from werkzeug.datastructures import MultiDict

from app import app
from app.business_documents import address_labels, invoice
from app.business_document_generation import _invoice_store_path
from app.contact_extensions import ContactCRMStore
from app.contact_store import ContactStore
from app.invoice_addresses import invoice_address_options
from tests.http_api_fixture import PublicHttpTestCase


class InvoiceAddressHttpTests(PublicHttpTestCase):
    def test_address_reselection_and_snapshot_roundtrip(self):
        root = Path(app.config["DOCUMENT_ROOT"])
        contacts = ContactStore(root)
        crm = ContactCRMStore(root)
        contact = contacts.upsert({"display_name": "Customer"}, "owner")
        cid = contact["contact_id"]
        old = {"type": "billing", "street": "Original Street 1", "postal": "47137",
               "city": "Duisburg", "country": "DE"}
        depot = {**old, "type": "shipping", "street": "Depot Street 2"}
        crm.save(cid, {"addresses": [depot, old]}, "owner")
        cid_url = f"/documents/business/contacts/{cid}/invoice"
        options = invoice_address_options(contact, address_labels(contact, crm.record(cid))[1])
        selected = options[1]["id"]
        settings = {"seller_name": "Seller", "seller_street": "Seller Street 2", "seller_postal": "10117",
                    "seller_city": "Berlin", "currency": "EUR"}
        with patch("app.business_documents.business_settings", return_value=settings), \
             patch("app.business_documents._business_template_choices", return_value=[{"template_id": "test", "name": "Test"}]), \
             patch("app.business_documents._business_template", return_value={"template_id": "test"}):
            first = self.client.get(cid_url)
            self.assertEqual(200, first.status_code)
            self.assertIn(f'value="{selected}" selected'.encode(), first.data)
            headers = self._csrf_headers(self.client, cid_url)
            crm.save(cid, {"addresses": [old, depot]}, "owner")
            form = MultiDict({"address_mode": "existing", "address": selected, "recipient_type": "private",
                              "recipient_contact": "Customer", "line_description": "Consulting",
                              "line_quantity": "1", "line_net_price": "10", "line_vat_rate": "19",
                              "template_id": "test", "action": "save_draft"})
            created = self.client.post(cid_url, data=form, headers=headers)
            self.assertEqual(302, created.status_code)
            invoice_id = created.headers["Location"].rsplit("/", 1)[-1]
            row = invoice(root, invoice_id)
            self.assertEqual("Original Street 1", row["buyer"]["street"])
            crm.save(cid, {"addresses": [{**old, "street": "Changed Street 9"}]}, "owner")
            reopened = self.client.get(f"{cid_url}?invoice_id={invoice_id}")
            self.assertEqual(200, reopened.status_code)
            self.assertIn(b'value="snapshot" selected', reopened.data)
            self.assertIn(b"Original Street 1", reopened.data)
            form["invoice_id"] = invoice_id
            form["draft_updated_at"] = row["updated_at"]
            path = _invoice_store_path(root, invoice_id)
            before = path.read_bytes()
            stale = self.client.post(cid_url, data=form, headers=headers)
            self.assertEqual(200, stale.status_code)
            self.assertIn(b"gespeicherte Rechnungsadresse", stale.data)
            self.assertIn(b'<option value="" selected>', stale.data)
            self.assertEqual(before, path.read_bytes())
            form["address_mode"] = "snapshot"
            form["line_quantity"] = "2"
            result = self.client.post(cid_url, data=form, headers=headers)
            self.assertEqual(302, result.status_code)
            saved = invoice(root, invoice_id)
            self.assertEqual(row["buyer"], saved["buyer"])
            self.assertEqual("23.80", saved["totals"]["gross"])
