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
from app.finance_store import FinanceStore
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
        journal_link = soup.find("a", href=f"{RECEIPTS}/journal-export?year=2026&basis=booking")
        self.assertIsNotNone(journal_link)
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

    def test_confirmed_journal_allocation_can_include_original_without_second_match(self):
        original = b"synthetic, unchanged original for a journal-linked receipt"
        document = self.documents.create_document_at("Synthetic bank-linked original.txt", original, "owner")
        booking = self.book(document["document_id"], "Synthetic exact journal bank linkage")

        finance = FinanceStore(self.root)
        account = finance.create_account({"name": "Synthetic giro"}, "owner")
        transaction, _ = finance.import_bank_transaction({
            "account_id": account["account_id"], "booking_date": "2027-01-03",
            "amount_cents": -11900, "counterparty_name": "Synthetic vendor",
            "purpose": "Invoice SYN-123",
        }, "owner")
        txn_id = transaction["transaction_id"]
        match_url = f"{LEDGER}/finances/transactions/{txn_id}/matches"
        self.assertIn(booking["booking_id"].encode(), self.client.get(match_url).data)
        confirmed = self.client.post(match_url, headers=self.csrf, data={
            "source_type": "receipt", "source_id": booking["booking_id"], "allocated_amount": "119.00",
        })
        self.assertEqual(302, confirmed.status_code)
        allocations = finance.transaction_matches(txn_id, "owner")
        match, = allocations
        self.assertEqual(("receipt", booking["booking_id"], 11900, "confirmed"),
                         (match["source_type"], match["source_id"], match["allocated_cents"], match["state"]))
        balance = finance.transaction_match_allocation(txn_id, "owner")
        self.assertEqual(0, balance["remaining_cents"])
        selected, = finance.journal_receipt_matches("owner", "2027-01-01", "2027-01-31")
        self.assertEqual((match["match_id"], booking["booking_id"], 11900, "2027-01-03"),
                         (selected["match_id"], selected["source_id"], selected["allocated_cents"], selected["booking_date"]))
        self.assertEqual([], finance.journal_receipt_matches("owner", "2026-10-01", "2026-12-31"))
        self.assertEqual([], finance.journal_receipt_matches("unrelated-fixture", "2027-01-01", "2027-01-31"))
        self.assertEqual([], finance.eur_receipt_matches("owner"))

        self.assertIn(b"Synthetic exact journal bank linkage", self.client.get(
            f"{RECEIPTS}?year=2026&quarter=4&basis=receipt"
        ).data)
        query = "year=2027&month=1&basis=booking"
        with self.client.get(f"{RECEIPTS}/export.zip?{query}") as response:
            with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
                self.assertNotIn("Journal-Kontoabgleich.csv", archive.namelist())
                self.assertFalse(any(name.startswith("Belege/") for name in archive.namelist()))
        url = f"{RECEIPTS}/journal-export?{query}"
        preview = self.client.get(url)
        self.assertEqual(200, preview.status_code)
        self.assertIn(b"Synthetic_bank-linked_original.txt", preview.data)
        self.assertIn(b"2027-01-03", preview.data)
        self.assertIn(b"119.00", preview.data)
        token = BeautifulSoup(preview.data, "html.parser").select_one('input[name="review_token"]')["value"]
        self.assertEqual(409, self.client.post(url, headers=self.csrf, data={"review_token": "invalid"}).status_code)
        with self.client.post(url, headers=self.csrf, data={"review_token": token}) as response:
            self.assertEqual(200, response.status_code)
            with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
                included = [archive.read(name) for name in archive.namelist() if name.startswith("Journalbelege/")]
                allocation_csv = archive.read("Journal-Kontoabgleich.csv").decode("utf-8-sig")
        self.assertIn(match["match_id"], allocation_csv)
        self.assertIn(booking["booking_id"], allocation_csv)
        self.assertEqual([booking], self.ledger.bookings(actor="owner"))
        self.assertEqual(allocations, finance.transaction_matches(txn_id, "owner"))
        self.assertEqual(balance, finance.transaction_match_allocation(txn_id, "owner"))
        self.assertEqual([], EurReceiptStore(self.root).list("owner"))
        self.assertEqual([original], included, "Mismatch: a confirmed journal allocation has no adviser ZIP original")
        self.assertIn("2027-01-03;119.00;", allocation_csv)

        # The preview cannot be used by another account or after the file changes.
        credentials = {"username": "zip-observer", "password": "test-only-api-password"}
        with app.app_context():
            connection = db.get_db()
            connection.execute(
                "INSERT INTO user(username,password,is_admin,created_at,updated_at) "
                "VALUES(?,?,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                (credentials["username"], generate_password_hash(credentials["password"])),
            )
            connection.commit()
        observer = app.test_client()
        self._login(observer, credentials["username"])
        self.assertNotIn(document["document_id"].encode(), observer.get(url).data)
        self.assertNotIn(b"Synthetic_bank-linked_original.txt", observer.get(url).data)
        self.assertEqual(409, observer.post(
            url, headers=self._csrf_headers(observer), data={"review_token": token},
        ).status_code)

        path = self.root / str(document["last_path"])
        path.write_bytes(b"synthetic replacement")
        self.assertEqual(409, self.client.post(url, headers=self.csrf, data={"review_token": token}).status_code)
        path.write_bytes(original)
        self.ledger.reverse(booking["booking_id"], "Synthetic correction", "owner")
        self.assertEqual(409, self.client.post(url, headers=self.csrf, data={"review_token": token}).status_code)
        self.assertNotIn(b"Synthetic_bank-linked_original.txt", self.client.get(url).data)
        self.assertEqual(allocations, finance.transaction_matches(txn_id, "owner"))

    def test_journal_package_groups_partial_allocations_without_duplicating_file(self):
        original = b"synthetic partial payment original"
        document = self.documents.create_document_at("Partial journal receipt.txt", original, "owner")
        booking = self.book(document["document_id"], "Synthetic partial payment")
        finance = FinanceStore(self.root)
        account = finance.create_account({"name": "Synthetic giro"}, "owner")
        for day, cents in (("2027-01-03", 8000), ("2027-02-02", 3900)):
            txn, _ = finance.import_bank_transaction({
                "account_id": account["account_id"], "booking_date": day,
                "amount_cents": -cents, "purpose": "Synthetic partial",
            }, "owner")
            finance.confirm_transaction_match(
                txn["transaction_id"], "receipt", booking["booking_id"], "owner", allocated_cents=cents,
            )
        for period, expected in (("month=1", [("2027-01-03", "80.00")]),
                                 ("quarter=1", [("2027-01-03", "80.00"), ("2027-02-02", "39.00")])):
            with self.subTest(period=period):
                url = f"{RECEIPTS}/journal-export?year=2027&{period}&basis=booking"
                preview = self.client.get(url)
                token = BeautifulSoup(preview.data, "html.parser").select_one('input[name="review_token"]')["value"]
                with self.client.post(url, headers=self.csrf, data={"review_token": token}) as response:
                    self.assertEqual(200, response.status_code)
                    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
                        self.assertEqual([original], [archive.read(name) for name in archive.namelist()
                                                      if name.startswith("Journalbelege/")])
                        data = archive.read("Journal-Kontoabgleich.csv").decode("utf-8-sig").splitlines()[1:]
                        self.assertEqual(expected, [tuple(row.split(";")[1:3]) for row in data])

    def test_regular_receipt_and_journal_share_the_verified_file_in_one_package(self):
        original = b"synthetic shared collection and journal receipt"
        self.assertEqual(302, self.client.post(RECEIPTS, headers=self.csrf, data={
            "year": "2026", "direction": "expense", "receipt_date": "2026-12-28",
            "party": "Synthetic seller", "receipt_number": "R-2", "gross": "119",
            "category": "Supplies", "business_purpose": "Paper", "payment_method": "bank", "vat_rate": "19",
            "receipt_file": (io.BytesIO(original), "shared.pdf"),
        }).status_code)
        receipt = EurReceiptStore(self.root).list("owner")[0]
        booking = self.book(receipt["document_id"], "Synthetic shared original")
        finance = FinanceStore(self.root)
        account = finance.create_account({"name": "Synthetic giro"}, "owner")
        for day, cents, kind, source_id in (
            ("2027-01-03", 8000, "receipt", booking["booking_id"]),
            ("2027-01-04", 3900, "eur_receipt", receipt["receipt_id"]),
        ):
            txn, _ = finance.import_bank_transaction({
                "account_id": account["account_id"], "booking_date": day,
                "amount_cents": -cents, "purpose": "Synthetic shared payment",
            }, "owner")
            finance.confirm_transaction_match(txn["transaction_id"], kind, source_id, "owner", allocated_cents=cents)
        url = f"{RECEIPTS}/journal-export?year=2027&month=1&basis=booking"
        preview = self.client.get(url)
        self.assertIn(b"File already in the regular section", preview.data)
        token = BeautifulSoup(preview.data, "html.parser").select_one('input[name="review_token"]')["value"]
        with self.client.post(url, headers=self.csrf, data={"review_token": token}) as response:
            self.assertEqual(200, response.status_code)
            with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
                files = [name for name in archive.namelist() if name.startswith(("Belege/", "Journalbelege/"))]
                filename, = files
                self.assertTrue(filename.startswith("Belege/"))
                self.assertEqual(original, archive.read(filename))
                self.assertIn(filename, archive.read("Journal-Belegdateien.csv").decode("utf-8-sig"))
                self.assertIn("2027-01-03;80.00;", archive.read("Journal-Kontoabgleich.csv").decode("utf-8-sig"))
                self.assertIn("2027-01-04;39.00;", archive.read("Kontoabgleich.csv").decode("utf-8-sig"))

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
