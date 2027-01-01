"""Fakturama E: isolate master data, catalog snapshots and invoice arithmetic."""
from io import BytesIO
import json
from pathlib import Path

from bs4 import BeautifulSoup
from pypdf import PdfWriter
from werkzeug.datastructures import FileStorage, MultiDict

from app import app
from app.business_documents import invoice, invoices, save_business_settings, save_template
from app.contact_extensions import ContactCRMStore
from app.contact_store import ContactStore
from app.object_store import ObjectStore
from tests.http_api_fixture import PublicHttpTestCase


class FakturamaCatalogHttpTests(PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        self.root = Path(app.config["DOCUMENT_ROOT"])
        created = self.post("/documents/contacts", {"display_name": "TEST Person", "company": "TEST GmbH"})
        self.assertEqual(302, created.status_code)
        self.contact, = ContactStore(self.root).contacts("owner")
        self.cid = self.contact["contact_id"]
        self.crm_url = f"/documents/contacts/{self.cid}/crm"
        self.crm = {"roles": "customer", "customer_number": "TEST-K-123", "status": "active",
                    "payment_days": "30", "payment_terms": "TEST netto 30", "notes": "TEST internal customer note",
                    "currency": "EUR", "addresses": "billing|TEST Street 1|00000|TEST City||DE"}
        self.assertEqual(302, self.post(self.crm_url, self.crm).status_code)
        self.path = f"/documents/business/contacts/{self.cid}/invoice"
        output = BytesIO()
        pdf = PdfWriter()
        for _ in range(3):
            pdf.add_blank_page(width=595, height=842)
        pdf.write(output)
        output.seek(0)
        template = save_template(self.root, FileStorage(output, filename="TEST-template.pdf"), "TEST template", "owner")
        iban = "DE" + str(98 - int("0" * 18 + "131400") % 97).zfill(2) + "0" * 18
        settings = save_business_settings(self.root, {
            "seller_name": "TEST Issuer", "seller_street": "TEST Street 1",
            "seller_postal": "00000", "seller_city": "TEST City", "seller_country": "DE", "seller_iban": iban,
        }, "owner")
        self.header = {"action": "save_draft", "address_mode": "existing", "address": "crm-0",
                       "recipient_type": "company", "recipient_company": "TEST GmbH", "recipient_contact": "TEST Person",
                       "template_id": template["template_id"], "bank_account_id": settings["seller_bank_accounts"][0]["account_id"],
                       "issue_date": "2026-12-31", "service_date": "2026-12-31", "currency": "EUR"}
        self.values = {"name": "TEST Support", "type": "Leistung", "identifier": "TEST-ARTICLE-001",
                       "status": "active", "use_in_invoice": "1", "invoice_unit": "HUR",
                       "invoice_description": "TEST activity 31.12.2026\nTEST multiline",
                       "net_price": "60", "vat_rate": "19"}
        self.catalog_url = "/documents/business/objects/invoice-catalog.json"

    def post(self, url, values, page=None):
        return self.client.post(url, data=values, headers=self._csrf_headers(self.client, page or url))

    def candidates(self):
        return self.client.get(self.catalog_url, query_string={"q": self.values["identifier"]}).get_json()["items"]

    def create_product(self):
        created = self.post("/documents/objects", self.values)
        self.assertEqual(302, created.status_code)
        url = created.location
        oid = url.rsplit("/", 1)[1]
        return oid, url

    def form(self, lines, draft=None):
        body = MultiDict(self.header)
        if draft:
            body.update({"invoice_id": draft["invoice_id"], "draft_updated_at": draft["updated_at"]})
        for row in lines:
            for field, default in (("object_id", ""), ("existing_id", ""), ("description", ""),
                                   ("quantity", "1"), ("unit", ""), ("net_price", ""),
                                   ("vat_rate", ""), ("discount_percent", ""), ("category", "")):
                body.add("line_" + field, row.get(field, default))
        return body

    def assert_totals(self, row, expected):
        self.assertEqual(expected, tuple(row["totals"][key] for key in ("net", "tax", "gross")))

    def test_customer_catalog_and_saved_adjustment(self):
        crm = ContactCRMStore(self.root).record(self.cid)
        for key in ("customer_number", "payment_days", "payment_terms", "notes"):
            self.assertEqual(self.crm[key], crm[key])
        self.assertEqual("TEST GmbH", self.contact["fields"]["company"])
        soup = BeautifulSoup(self.client.get(self.crm_url).data, "html.parser")
        self.assertEqual("TEST-K-123", soup.select_one('[name="customer_number"]')["value"])
        self.assertEqual(self.crm["notes"], soup.select_one('[name="notes"]').text)
        chooser = self.client.get("/documents/business/invoices/new?q=TEST-K-123")
        self.assertIn(self.cid, chooser.get_data(as_text=True))
        self.assertIn("TEST-K-123", chooser.get_data(as_text=True))
        self.assertNotIn(self.crm["notes"], chooser.get_data(as_text=True))
        oid, object_url = self.create_product()
        detail = BeautifulSoup(self.client.get(object_url).data, "html.parser")
        self.assertEqual("HUR", detail.select_one('[name="invoice_unit"] option[selected]')["value"])
        self.assertEqual(self.values["invoice_description"], detail.select_one('[name="invoice_description"]').text)
        product, = self.candidates()
        self.assertEqual(("HUR", "60.00", "19.00", "71.40"), tuple(product[k] for k in ("unit", "net_price", "vat_rate", "gross_price")))
        original = {"object_id": oid, "description": product["description"], "unit": product["unit"],
                    "net_price": product["net_price"], "vat_rate": product["vat_rate"]}
        reduction = {"description": "TEST deduction", "unit": "C62", "net_price": "-35", "vat_rate": "19"}
        saved = self.post(self.path, self.form([original, reduction]))
        self.assertEqual(302, saved.status_code)
        draft, = invoices(self.root)
        iid = draft["invoice_id"]
        self.assert_totals(draft, ("25.00", "4.75", "29.75"))
        self.assertEqual("TEST Street 1", draft["buyer"]["street"])
        self.assertEqual("2027-01-30", draft["due_date"])
        self.assertEqual("TEST netto 30", draft["payment_terms"])
        self.assertEqual("-35.00", draft["lines"][1]["net_unit_price"])
        self.assertNotIn(self.crm["notes"], str(draft))
        # Change catalog name, price and unit; already saved positions stay unchanged.
        changed = dict(self.values, name="TEST New Name", net_price="80", invoice_unit="DAY")
        self.assertEqual(302, self.post(object_url, changed).status_code)
        new, = self.candidates()
        self.assertEqual(("DAY", "80.00", "95.20"), tuple(new[k] for k in ("unit", "net_price", "gross_price")))
        for update in (dict(changed, status="inactive"), dict(changed, use_in_invoice="0")):
            self.assertEqual(302, self.post(object_url, update).status_code)
            self.assertEqual([], self.candidates())
            rejected = self.post(self.path, self.form([original]))
            self.assertEqual(200, rejected.status_code)
            self.assertIn("inactive or not enabled", rejected.get_data(as_text=True))
            self.assertEqual(1, len(invoices(self.root)))
        reopened = self.client.get(self.path + "?invoice_id=" + iid)
        soup = BeautifulSoup(reopened.data, "html.parser")
        lines = json.loads(soup.select_one("#invoice-draft-lines").text)
        self.assertTrue(lines[0]["catalog_inactive"])
        self.assertEqual("1", lines[0]["existing_id"])
        self.assertEqual("TEST Support", lines[0]["object_name"])
        self.assertEqual("HUR", lines[0]["unit"])
        self.assertEqual("60.00", lines[0]["net_unit_price"])
        edit = dict(original, existing_id="1")
        duplicate = self.post(self.path, self.form([edit, edit], draft), self.path + "?invoice_id=" + iid)
        self.assertEqual(200, duplicate.status_code)
        self.assertIn("invalid saved catalog position", duplicate.get_data(as_text=True))
        self.assertEqual(2, len(invoice(self.root, iid)["lines"]))
        # Reordering a historical linked row does not change its master snapshot.
        response = self.post(self.path, self.form([reduction, edit], draft), self.path + "?invoice_id=" + iid)
        self.assertEqual(302, response.status_code)
        again = invoice(self.root, iid)
        self.assert_totals(again, ("25.00", "4.75", "29.75"))
        self.assertEqual("TEST Support", again["lines"][1]["object_name"])
        self.assertEqual("HUR", again["lines"][1]["unit"])
        self.assertEqual(2, again["lines"][1]["line_id"])

    def test_zero_rate_and_discount_round_trip(self):
        for line, totals in (
            ({"description": "TEST zero VAT", "unit": "C62", "net_price": "25", "vat_rate": "0"},
             ("25.00", "0.00", "25.00")),
            ({"description": "TEST discount", "unit": "C62", "net_price": "60", "vat_rate": "19", "discount_percent": "10"},
             ("54.00", "10.26", "64.26")),
        ):
            result = self.post(self.path, self.form([line]))
            self.assertEqual(302, result.status_code)
            iid = result.location.rsplit("/", 1)[1]
            row = invoice(self.root, iid)
            self.assert_totals(row, totals)
            page = BeautifulSoup(self.client.get(self.path + "?invoice_id=" + iid).data, "html.parser")
            self.assertEqual(row["lines"], json.loads(page.select_one("#invoice-draft-lines").text))

    def test_catalog_money_and_unit_validation(self):
        for key, value in (("net_price", "NaN"), ("gross_price", "Infinity"), ("net_price", "1e100"),
                           ("vat_rate", "sNaN"), ("invoice_unit", "INVALID")):
            with self.subTest(key=key, value=value):
                response = self.post("/documents/objects", dict(self.values, **{key: value}))
                self.assertEqual(200, response.status_code)
                self.assertEqual([], ObjectStore(self.root).objects())
        oid, _ = self.create_product()
        self.assertEqual("71.40", ObjectStore(self.root).object(oid)["invoice"]["gross_price"])
