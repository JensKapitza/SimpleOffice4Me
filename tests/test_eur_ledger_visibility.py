"""Existing EÜR bookings are visible in receipt collection without reposting."""
from __future__ import annotations

import io
import json
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from bs4 import BeautifulSoup
from werkzeug.security import generate_password_hash

from app import app, db
from app.document_store import DocumentStore
from app.eur import _receipt_ledger_view
from app.eur_period_exports import ReceiptPeriod
from app.eur_store import EurReceiptStore
from app.euer_store import EuerStore
from tests.http_api_fixture import PublicHttpTestCase


RECEIPTS = "/documents/accounting/receipts"
LEDGER = "/documents/business/bookkeeping"


class EurLedgerVisibilityTests(PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        self.root = Path(app.config["DOCUMENT_ROOT"])
        self.documents = DocumentStore(self.root)
        self.ledger = EuerStore(self.root)
        self.csrf = self._csrf_headers(self.client)

    def book(self, doc_id, description):
        response = self.client.post(f"{LEDGER}/bookings", headers=self.csrf, data={
            "document_id": doc_id, "direction": "expense", "category": "it_costs",
            "description": description, "gross": "119", "booking_date": "2027-01-03",
            "document_date": "2026-12-28", "tax_mode": "standard", "tax_rate": "19",
            "business_share": "100", "reference": "SYN-123",
        })
        self.assertEqual(302, response.status_code)
        self.assertIn("year=2027", response.location)
        return self.ledger.bookings(actor="owner")[0]

    def test_existing_booked_document_appears_at_exact_receipt_url(self):
        document = self.documents.create_document_at("Synthetic.txt", b"receipt", "owner")
        booking = self.book(document["document_id"], "Synthetic office supplies")
        response = self.client.get(f"{RECEIPTS}?year=2026&period=&basis=receipt")
        self.assertEqual(200, response.status_code)
        soup = BeautifulSoup(response.data, "html.parser")
        heading = soup.select_one("#receipt-ledger-heading")
        self.assertIsNotNone(heading, "The receipt overview must show posted document bookings")
        section = heading.parent.parent
        self.assertIn("Synthetic office supplies", section.get_text())
        self.assertIn("SYN-123", section.get_text())
        route = f"{LEDGER}?year=2027#euer-booking-{booking['booking_id']}"
        self.assertIsNotNone(section.find("a", href=route))
        self.assertIsNotNone(BeautifulSoup(self.client.get(route.split("#")[0]).data, "html.parser").find(
            id=f"euer-booking-{booking['booking_id']}"))
        self.assertNotIn(b"Synthetic office supplies", self.client.get(
            f"{RECEIPTS}?year=2026&basis=payment").data)
        self.assertIn(b"Synthetic office supplies", self.client.get(
            f"{RECEIPTS}?year=2027&basis=payment").data)
        self.assertNotIn(b"Synthetic office supplies", self.client.get(
            f"{RECEIPTS}?year=2027&basis=booking").data)
        self.assertNotIn(b"119.00", self.client.get(f"{RECEIPTS}/export.csv?year=2026").data)
        self.assertEqual(1, len(self.ledger.bookings(actor="owner")))

    def test_already_collected_original_shows_link_once_and_reversal_is_visible(self):
        created = self.client.post(RECEIPTS, headers=self.csrf, data={
            "year": "2026", "direction": "expense", "receipt_date": "2026-12-28",
            "payment_date": "2026-12-29", "party": "Synthetic seller", "receipt_number": "R-1",
            "gross": "119", "category": "Supplies", "business_purpose": "Paper",
            "payment_method": "bank", "vat_rate": "19",
            "receipt_file": (io.BytesIO(b"fake-pdf"), "synthetic.pdf"),
        })
        self.assertEqual(302, created.status_code)
        row = EurReceiptStore(self.root).list("owner")[0]
        booking = self.book(row["document_id"], "Synthetic double visibility")
        link = f"#euer-booking-{booking['booking_id']}"
        response = self.client.get(f"{RECEIPTS}?year=2026&basis=receipt")
        self.assertEqual(1, response.get_data(as_text=True).count(link))
        self.assertNotIn(b"Synthetic double visibility", response.data)
        self.assertIn(b"Synthetic seller", response.data)
        self.assertIn(b"Booking date outside this period", response.data)
        december = self.client.get(f"{RECEIPTS}?year=2026&month=12&basis=payment").data
        self.assertIn(b"Booking date outside this period", december)
        self.assertIn(b"Synthetic seller", december)
        january = self.client.get(f"{RECEIPTS}?year=2027&month=1&basis=payment").data
        self.assertNotIn(b"Booking date outside this period", january)
        self.assertIn(b"Synthetic double visibility", january)
        self.assertNotIn(b"Synthetic seller", january)
        for year, month, expected in ((2026, 12, [b"fake-pdf"]), (2027, 1, [])):
            with self.subTest(export=(year, month)), self.client.get(
                f"{RECEIPTS}/export.zip?year={year}&month={month}&basis=payment"
            ) as export, zipfile.ZipFile(io.BytesIO(export.data)) as archive:
                self.assertEqual(expected, [archive.read(name) for name in archive.namelist()
                                            if name.startswith("Belege/")])
        self.ledger.reverse(booking["booking_id"], "Synthetic correction", "owner")
        result = self.client.get(f"{RECEIPTS}?year=2026&basis=receipt").data
        self.assertIn(b"Reversed in E", result)
        self.assertEqual([], self.ledger.bookings(actor="owner"))

    def test_foreign_booking_not_visible_to_another_non_admin(self):
        document = self.documents.create_document_at("Synthetic.txt", b"receipt", "owner")
        booking = self.book(document["document_id"], "Private EÜR description")
        with app.app_context():
            connection = db.get_db()
            connection.execute(
                "INSERT INTO user(username,password,is_admin,created_at,updated_at) "
                "VALUES(?,?,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                ("observer", generate_password_hash("test-only-api-password")),
            )
            connection.commit()
        observer = app.test_client()
        self._login(observer, "observer")
        response = observer.get(f"{RECEIPTS}?year=2026")
        self.assertEqual(200, response.status_code)
        self.assertNotIn(booking["booking_id"].encode(), response.data)
        self.assertNotIn(b"SYN-123", response.data)


class ReceiptLedgerIncompleteOriginalTests(unittest.TestCase):
    def test_incomplete_receipts_do_not_link_unrelated_manual_bookings(self):
        with (
            TemporaryDirectory() as directory,
            patch("app.eur._actor", return_value="owner"),
            patch("app.eur._is_admin", return_value=False),
        ):
            root = Path(directory)
            ledger = EuerStore(root)
            ledger.path.parent.mkdir(parents=True, exist_ok=True)
            common = {"created_by": "owner", "document_date": "2026-12-28",
                      "booking_date": "2027-01-03", "status": "posted"}
            bookings = [
                {**common, "booking_id": "empty", "document_id": ""},
                {**common, "booking_id": "null", "document_id": None},
                {**common, "booking_id": "missing"},
                {**common, "booking_id": "primary", "document_id": "primary"},
                {**common, "booking_id": "alternate", "document_id": "alternate"},
                {**common, "booking_id": "standalone", "document_id": "other"},
                {**common, "booking_id": "foreign", "document_id": "primary", "created_by": "observer"},
            ]
            ledger.path.write_text(json.dumps({"bookings": bookings}), encoding="utf-8")
            before = ledger.path.read_bytes()
            rows = [{"document_id": ""}, {"document_id": None},
                    {"document_id": "primary", "alternate_document": {"document_id": "alternate"}}]
            period = ReceiptPeriod(2026, None, None, "receipt")
            for incomplete in ([], [{}], [{"document_id": "", "alternate_document": {"document_name": "legacy.xml"}}]):
                with self.subTest(incomplete=incomplete):
                    linked, standalone = _receipt_ledger_view(root, period, rows + incomplete)
                    self.assertEqual({"primary": ["primary"], "alternate": ["alternate"]},
                                     {key: [item["booking_id"] for item in value] for key, value in linked.items()})
                    self.assertEqual(["standalone"], [item["booking_id"] for item in standalone])
                    self.assertEqual(before, ledger.path.read_bytes())


if __name__ == "__main__":
    unittest.main()
