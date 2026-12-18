"""Authenticated local incoming invoice, bank-match and export workflows."""
from __future__ import annotations

import hashlib
import io
import re
import shutil
import tempfile
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from html import unescape
from pathlib import Path
from threading import Barrier
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from PIL import Image
from pypdf import PdfReader
from reportlab.pdfgen.canvas import Canvas
from werkzeug.security import generate_password_hash

from app import app, db
from app.document_store import DocumentStore
from app.eur_store import EurReceiptStore
from app.finance_store import FinanceStore
from tests.http_api_fixture import PublicHttpTestCase

RECEIPTS = "/documents/accounting/receipts"
MATCHES = "/documents/business/bookkeeping/finances/transactions"


class BookingPeriodChoiceTests(unittest.TestCase):
    def test_booking_period_choices_handle_leap_month_and_year_change(self):
        from datetime import date
        from app.finance_booking_view import booking_period_choices

        february = booking_period_choices(date(2028, 2, 20))
        self.assertEqual(("2028-02-01", "2028-02-29"), february["month"])
        self.assertEqual(("2028-01-01", "2028-03-31"), february["quarter"])
        january = booking_period_choices(date(2027, 1, 4))
        self.assertEqual(("2026-12-01", "2026-12-31"), january["previous"])


class EurPeriodWorkflowTests(PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        self.root = Path(app.config["DOCUMENT_ROOT"])
        self.receipts = EurReceiptStore(self.root)
        self.csrf = self._csrf_headers(self.client)
        with app.app_context():
            connection = db.get_db()
            connection.execute(
                "INSERT INTO user(username,password,is_admin,created_at,updated_at) "
                "VALUES(?,?,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                ("other", generate_password_hash("test-only-api-password")),
            )
            connection.commit()
        self.other = app.test_client()
        self._login(self.other, "other")
        self.other_csrf = self._csrf_headers(self.other)

    def upload(self, payload, day="2026-03-31", paid="", *, client=None, name="invoice.pdf", gross="119",
               party="Synthetic Office Supplies", number="TEST-42", tax_source="manual"):
        client = client or self.client
        response = client.post(RECEIPTS, data={
            "year": "2026", "direction": "expense", "receipt_date": day,
            "payment_date": paid, "party": party, "receipt_number": number,
            "gross": gross, "category": "Supplies", "business_purpose": "Paper",
            "payment_method": "bank", "vat_rate": "19", "tax_source": tax_source,
            "receipt_file": (io.BytesIO(payload), name),
        }, headers=self.csrf if client is self.client else self.other_csrf)
        self.assertEqual(302, response.status_code)
        return response

    def test_calendar_boundaries_basis_and_owner_isolation_use_same_data_as_list_and_zip(self):
        self.upload(b"february", "2026-02-28", "2026-03-01")
        self.upload(b"march", "2026-03-31")
        self.upload(b"april", "2026-04-01", "2026-04-10")
        self.upload(b"other account document", "2026-03-04", "2026-03-04", client=self.other)

        expected = {
            "period=M3": {b"march", b"other account document"},
            "month=3&basis=payment": {b"february", b"other account document"},
            "quarter=1": {b"february", b"march", b"other account document"},
        }
        for query, files in expected.items():
            with self.subTest(query=query):
                with self.client.get(f"{RECEIPTS}/export.zip?year=2026&{query}") as response:
                    self.assertEqual(200, response.status_code)
                    self.assertEqual("private, no-store", response.headers["Cache-Control"])
                    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
                        originals = {archive.read(name) for name in archive.namelist() if name.startswith("Belege/")}
                        self.assertTrue(all(not name.startswith("/") and ".." not in name.split("/")
                                            for name in archive.namelist()))
                        # The first account has the app's administrator receipt visibility.
                        self.assertEqual(files, originals)

        listing = self.other.get(f"{RECEIPTS}?year=2026&quarter=1")
        self.assertEqual(200, listing.status_code)
        self.assertIn(b"2026-03-04", listing.data)
        self.assertNotIn(b"2026-02-28", listing.data)
        owner_receipt = self.receipts.list("owner")[0]["receipt_id"]
        self.assertEqual(404, self.other.get(f"{RECEIPTS}/{owner_receipt}/document").status_code)
        with self.other.get(f"{RECEIPTS}/export.zip?year=2026&quarter=1") as response:
            with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
                self.assertEqual([b"other account document"],
                                 [archive.read(name) for name in archive.namelist() if name.startswith("Belege/")])

    def test_existing_export_link_rechecks_revoked_document_permissions(self):
        self.upload(b"restricted original", client=self.other)
        target = f"{RECEIPTS}/export.zip?year=2026&month=3"
        with self.other.get(target) as response:
            self.assertEqual(200, response.status_code)
        with app.app_context():
            connection = db.get_db()
            connection.execute(
                "INSERT INTO user_permission(user_id,feature,enabled,updated_at) "
                "SELECT id,'documents',0,CURRENT_TIMESTAMP FROM user WHERE username='other'"
            )
            connection.commit()
        self.assertEqual(403, self.other.get(target).status_code)
        self.assertEqual(403, self.other.get(f"{RECEIPTS}/print.pdf?year=2026&month=3").status_code)

    def test_invalid_export_scopes_fail_closed_and_invalid_upload_stores_no_document(self):
        for query in ("month=4&quarter=2", "month=13", "quarter=0", "basis=unknown",
                      "year=bad", "year=2026&year=2025", "period=Q5"):
            with self.subTest(query=query):
                self.assertEqual(400, self.client.get(f"{RECEIPTS}/export.zip?{query}").status_code)
        self.upload(b"should not be stored", gross="NaN")
        self.assertEqual([], self.receipts.list("owner"))
        self.assertEqual([], DocumentStore(self.root).list_documents())

    def test_archive_rejects_changed_original_instead_of_silently_omitting_it(self):
        self.upload(b"original")
        row = self.receipts.list("owner")[0]
        self.assertEqual(hashlib.sha256(b"original").hexdigest(), row["document_sha256"])
        path = self.root / str(DocumentStore(self.root).get_document(row["document_id"])["last_path"])
        path.write_bytes(b"unexpected content change")
        response = self.client.get(f"{RECEIPTS}/export.zip?year=2026&quarter=1")
        self.assertEqual(409, response.status_code)
        self.assertNotEqual("application/zip", response.mimetype)

    @unittest.skipUnless(shutil.which("pdftoppm"), "requires Poppler for real PDF rendering")
    def test_batch_print_flattens_each_page_keeps_image_and_preserves_originals(self):
        pdf = io.BytesIO()
        document = Canvas(pdf)
        document.drawString(40, 750, "Page 1")
        document.showPage()
        document.drawString(40, 750, "Page 2")
        document.showPage()
        document.save()
        self.upload(pdf.getvalue())
        image = io.BytesIO()
        Image.new("RGB", (240, 300), "white").save(image, format="PNG")
        self.upload(image.getvalue(), "2026-03-30", name="receipt.png")
        self.upload(b"<Invoice/>", "2026-04-01", name="other.xml")
        self.upload(pdf.getvalue() + b"\n% separate synthetic PDF\n", "2026-05-01")
        self.upload(b"%PDF-1.4\nnot a PDF document", "2026-05-02", name="broken.pdf")

        with self.client.get(f"{RECEIPTS}/print.pdf?year=2026&month=3") as printed:
            self.assertEqual(200, printed.status_code)
            self.assertEqual("application/pdf", printed.mimetype)
            self.assertEqual("private, no-store", printed.headers["Cache-Control"])
            reader = PdfReader(io.BytesIO(printed.data))
            self.assertEqual(3, len(reader.pages))
            self.assertTrue(all("/Annots" not in page and len(page.images) == 1 for page in reader.pages))
        unsupported = self.client.get(f"{RECEIPTS}/print.pdf?year=2026&month=4")
        self.assertEqual(422, unsupported.status_code)
        self.assertIn(b"ZIP", unsupported.data)
        broken = self.client.get(f"{RECEIPTS}/print.pdf?year=2026&month=5")
        self.assertEqual(422, broken.status_code)
        self.assertNotEqual("application/pdf", broken.mimetype)
        self.assertNotIn("Content-Disposition", broken.headers)
        self.assertNotIn(b"%PDF-", broken.data)
        with patch("app.eur_period_exports.MAX_PRINT_PAGES", 2):
            # Two originals exist, but together they exceed the selected cap.
            self.assertEqual(422, self.client.get(f"{RECEIPTS}/print.pdf?year=2026&month=3").status_code)
        stored = {item["document_sha256"] for item in self.receipts.list("owner")}
        self.assertIn(hashlib.sha256(pdf.getvalue()).hexdigest(), stored)

    def test_xrechnung_reading_copies_join_image_batch_and_zip_keeps_exact_xml(self):
        fixtures = Path(__file__).parent / "fixtures" / "xrechnung"
        profile = b"urn:cen.eu:en16931:2017#compliant#urn:xeinkauf.de:kosit:xrechnung_3.0"
        originals = {}
        for file in ("ubl001-valid.xml", "cii-01.01a-valid.xml"):
            data = (fixtures / file).read_bytes().replace(b"@xrechnung.spec.id@", profile)
            originals[file] = data
            self.upload(data, name=file)
        image = io.BytesIO()
        Image.new("RGB", (240, 300), "white").save(image, format="PNG")
        self.upload(image.getvalue(), "2026-03-30", name="receipt.png")
        query = "?year=2026&quarter=1"
        with self.client.get(f"{RECEIPTS}/print.pdf{query}") as printed:
            self.assertEqual(200, printed.status_code, printed.get_data(as_text=True) if printed.status_code != 200 else "")
            self.assertEqual("private, no-store", printed.headers["Cache-Control"])
            reader = PdfReader(io.BytesIO(printed.data))
            self.assertTrue(all("/Annots" not in page for page in reader.pages))
            self.assertEqual(1, sum(len(page.images) for page in reader.pages))
            reading_pages = [page.extract_text() for page in reader.pages if not page.images]
            self.assertTrue(reading_pages)
            self.assertTrue(all("Original ist die XML-Datei" in page for page in reading_pages))
            output = "\n".join(reading_pages)
            self.assertIn("Rechnung: 12115118", output)
            self.assertIn("Rechnung: 123456XX", output)
            self.assertIn("Zahlbetrag: 250.33 EUR", output)
            self.assertIn("Zahlbetrag: 336.9 EUR", output)
            self.assertIn("PATAT FRITES 10MM 10KG", output)
            self.assertIn("Zeitschrift", output)

        with self.client.get(f"{RECEIPTS}/export.zip{query}") as archived:
            with zipfile.ZipFile(io.BytesIO(archived.data)) as archive:
                for file, data in originals.items():
                    members = [name for name in archive.namelist() if name.endswith("_" + file)]
                    self.assertEqual(1, len(members))
                    self.assertEqual(data, archive.read(members[0]))

        # A single well-formed invoice exhausts the page limit after rendering starts.
        original = originals["ubl001-valid.xml"]
        long_invoice = original.replace(b"PATAT FRITES 10MM 10KG", b"LANGER ARTIKELTEXT " * 204, 1)
        self.assertNotEqual(original, long_invoice)
        self.upload(long_invoice, "2026-06-01", name="long.xml")
        june = "?year=2026&month=6"
        with self.client.get(f"{RECEIPTS}/print.pdf{june}") as multi:
            self.assertEqual(200, multi.status_code)
            self.assertGreater(len(PdfReader(io.BytesIO(multi.data)).pages), 1)
        with patch("app.eur_period_exports.MAX_PRINT_PAGES", 1):
            with self.client.get(f"{RECEIPTS}/print.pdf{june}") as limited:
                self.assertEqual(422, limited.status_code)
                self.assertNotIn(b"%PDF-", limited.data)

    def test_xrechnung_print_rejects_doctype_and_non_xrechnung_as_complete_batch(self):
        fixtures = Path(__file__).parent / "fixtures" / "xrechnung"
        data = (fixtures / "ubl001-valid.xml").read_bytes()
        profile = b"urn:cen.eu:en16931:2017#compliant#urn:xeinkauf.de:kosit:xrechnung_3.0"
        valid = data.replace(b"@xrechnung.spec.id@", profile)
        self.upload(valid, "2026-04-01", name="valid.xml")
        split = valid.index(b"?>") + 2
        self.upload(valid[:split] + b"\n<!DOCTYPE Invoice>\n" + valid[split:], "2026-04-02", name="doctype.xml")
        self.upload(data, "2026-05-01", name="unsupported.xml")
        self.upload(b'<?xml version="1.0" encoding="unknown-encoding"?><Invoice/>',
                    "2026-06-01", name="encoding.xml")
        for month in (4, 5, 6):
            with self.client.get(f"{RECEIPTS}/print.pdf?year=2026&month={month}") as printed:
                self.assertEqual(422, printed.status_code)
                self.assertNotIn(b"%PDF-", printed.data)
                self.assertNotIn("Content-Disposition", printed.headers)

    @unittest.skipUnless(shutil.which("pdftoppm"), "requires Poppler for real PDF rendering")
    def test_disk_backed_exports_release_stream_when_download_disconnects(self):
        pdf = io.BytesIO()
        document = Canvas(pdf)
        document.drawString(40, 750, "Synthetic receipt")
        document.save()
        self.upload(pdf.getvalue())
        spool = tempfile.SpooledTemporaryFile
        for export in ("export.zip", "print.pdf"):
            opened = []

            def disk_backed_spool(*args, **kwargs):
                handle = spool(max_size=32, mode="w+b")
                opened.append(handle)
                return handle

            with self.subTest(export=export), patch("app.eur.tempfile.SpooledTemporaryFile",
                                                     side_effect=disk_backed_spool):
                url = f"{RECEIPTS}/{export}?year=2026&quarter=1"
                with self.client.get(url, buffered=False) as response:
                    self.assertEqual(200, response.status_code)
                    self.assertGreater(response.content_length, 32)
                    self.assertFalse(opened[0].closed)
                    self.assertTrue(next(iter(response.response)))
                self.assertTrue(opened[0].closed)

    def test_import_find_and_match_a_booking_older_than_first_page(self):
        original = b"synthetic September receipt"
        self.upload(original, day="2026-09-30")
        receipt_id = self.receipts.list("owner")[0]["receipt_id"]
        finance = FinanceStore(self.root)
        iban = "DE89370400440532013000"
        account_id = finance.create_account({"name": "Synthetic giro", "iban": iban}, "owner")["account_id"]
        rows = [f"IBAN: {iban}", "Buchungstag;Betrag;Verwendungszweck;EndToEndId",
                "30.09.2026;-119,00;Older payment TEST-42;SEPT-PAY"]
        rows.extend(f"01.10.2026;-{number},00;Later sample {number};OCT-{number}" for number in range(1, 101))
        contents = ("\n".join(rows) + "\n").encode()
        base = MATCHES.rsplit("/", 1)[0]
        preview = self.client.post(f"{base}/statements/preview", headers=self.csrf,
                                   data={"statement": (io.BytesIO(contents), "monthly.csv")})
        self.assertEqual(200, preview.status_code)
        self.assertIn(f'value="{account_id}" selected'.encode(), preview.data)
        token = re.search(rb'name="stage_token" value="([a-f0-9]{64})"', preview.data)[1].decode()
        form = {"account_id": account_id, "stage_token": token, "filename": "monthly.csv", "statement_index": "0"}
        for _ in range(2):
            imported = self.client.post(f"{base}/statements/commit", data=form, headers=self.csrf)
            self.assertEqual(302, imported.status_code)
            self.assertIn(f"account_id={account_id}", imported.location)
        self.assertEqual(101, len(finance.bank_transactions(account_id, "owner")))
        recent = self.client.get(base, query_string={"account_id": account_id})
        self.assertNotIn(b"Older payment TEST-42", recent.data)
        self.assertIn(b'rel="next"', recent.data)
        second = self.client.get(base, query_string={"account_id": account_id, "booking_page": 2})
        self.assertIn(b"Older payment TEST-42", second.data)
        self.assertNotIn(b"Later sample", second.data)
        self.assertIn(b'rel="prev"', second.data)
        bounds = {"account_id": account_id, "booking_from": "2026-09-30", "booking_to": "2026-09-30"}
        filtered = self.client.get(base, query_string=bounds)
        self.assertIn(b"Older payment TEST-42", filtered.data)
        self.assertNotIn(b"Later sample", filtered.data)
        self.assertNotIn(b"Older payment TEST-42", self.other.get(base, query_string=bounds).data)
        invalid = self.client.get(base, query_string={**bounds, "booking_to": "2026-09-29"})
        self.assertNotIn(b"Older payment TEST-42", invalid.data)
        self.assertNotIn(b"Later sample", invalid.data)
        self.assertRegex(invalid.data, rb"valid booking dates|Buchungsdaten in aufsteigender")
        batch = finance.statement_imports(account_id, "owner")[0]["batch_id"]
        url_context = {"account_id": account_id, "booking_page": "2", "booking_from": "2026-09-01",
                       "booking_to": "2026-10-31", "booking_import": batch}
        grouped = self.client.get(base, query_string=url_context)
        paths = re.findall(rb'href="([^"]+/matches(?:\?[^"]*)?)"', grouped.data)
        self.assertEqual(1, len(paths))
        match_url = unescape(paths[0].decode())
        assignment = self.client.get(match_url)
        self.assertIn(receipt_id.encode(), assignment.data)
        match = self.client.post(match_url, headers=self.csrf,
                                 data={"source_type": "eur_receipt", "source_id": receipt_id, "allocated_amount": "119"})
        self.assertEqual(302, match.status_code)
        after = self.client.get(match.location)
        back = re.search(r'<a[^>]+href="([^"]+)"[^>]*>[^<]+(?:Zurück zu den Buchungen|Back to bank bookings)',
                         after.get_data(as_text=True))
        self.assertIsNotNone(back)
        back_url = urlsplit(unescape(back[1]))
        self.assertEqual(base, back_url.path)
        self.assertEqual({key: [value] for key, value in url_context.items()}, parse_qs(back_url.query))
        self.assertEqual("bank-booking-" + urlsplit(match_url).path.split("/")[-2], back_url.fragment)
        return_page = self.client.get(back_url.geturl())
        self.assertIn(f'id="{back_url.fragment}"'.encode(), return_page.data)
        self.assertNotIn(b"Later sample", return_page.data)
        self.assertEqual(101, len(finance.bank_transactions(account_id, "owner")))
        # An imported selection can become unavailable, but the account is still known.
        direct_url = urlsplit(match_url).path
        foreign = finance.create_account({"name": "Other account"}, "other")["account_id"]
        other_batch, _ = finance.create_import_batch(foreign, {"source_name": "other.csv"}, "other")
        fallback = self.client.get(direct_url, query_string={
            "booking_import": other_batch["batch_id"], "account_id": foreign, "next": "https://example.invalid",
        })
        fallback_link = f'{base}?account_id={account_id}'
        self.assertIn(f'href="{fallback_link}"'.encode(), fallback.data)
        invalid_context_links = re.findall(r'(?:href|action)="([^"]+)"', fallback.get_data(as_text=True))
        self.assertFalse(any(other_batch["batch_id"] in link or "example.invalid" in link
                             for link in invalid_context_links))
        exported = self.client.get(f"{RECEIPTS}/export.zip?year=2026&quarter=3&basis=booking")
        self.assertEqual(200, exported.status_code)
        with zipfile.ZipFile(io.BytesIO(exported.data)) as archive:
            links = archive.read("Kontoabgleich.csv").decode("utf-8-sig")
            self.assertIn(f"{receipt_id};2026-09-30;119.00;", links)
            self.assertEqual([original], [archive.read(f) for f in archive.namelist() if f.startswith("Belege/")])

    def test_confirmed_receipt_match_is_scoped_bounded_and_included_in_selected_zip(self):
        self.upload(b"original invoice")
        self.upload(b"unrelated", client=self.other)
        receipt_id = self.receipts.list("owner")[0]["receipt_id"]
        other_id = self.receipts.list("other")[0]["receipt_id"]
        finance = FinanceStore(self.root)
        account = finance.create_account({"name": "Synthetic giro"}, "owner")

        def transaction(day, amount):
            return finance.import_bank_transaction({
                "account_id": account["account_id"], "booking_date": day,
                "amount_cents": amount, "counterparty_name": "Synthetic Office Supplies",
                "purpose": "Invoice TEST-42",
            }, "owner")[0]

        first = transaction("2026-04-01", -8000)
        second = transaction("2026-04-02", -8000)
        income = transaction("2026-04-03", 11900)
        first_url = f"{MATCHES}/{first['transaction_id']}/matches"
        page_url = f"{RECEIPTS}?year=2026&quarter=1"
        unmatched = self.client.get(page_url)
        self.assertIn(b'data-bank-match-state="unmatched"', unmatched.data)
        self.assertRegex(unmatched.data, rb"(?:Noch nicht zugeordnet:|Unmatched amount:) 119[.]00 EUR")
        self.assertIn(receipt_id.encode(), self.client.get(first_url).data)
        self.assertNotIn(other_id.encode(), self.client.get(first_url).data)
        self.assertNotIn(receipt_id.encode(), self.client.get(f"{MATCHES}/{income['transaction_id']}/matches").data)
        with self.assertRaises(ValueError):
            finance.confirm_transaction_match(income["transaction_id"], "eur_receipt", receipt_id, "owner")
        forged = self.client.post(first_url, data={"source_type": "eur_receipt", "source_id": other_id,
                                                "allocated_amount": "80"}, headers=self.csrf)
        self.assertEqual(302, forged.status_code)
        self.assertEqual([], finance.eur_receipt_matches("owner"))
        direct = self.client.post(first_url, data={"source_type": "eur_receipt", "source_id": receipt_id,
                                                "allocated_amount": "80"}, headers=self.csrf)
        self.assertEqual(302, direct.status_code)
        self.assertEqual(first, finance.bank_transaction(first["transaction_id"], "owner"))
        partial = self.client.get(page_url)
        self.assertIn(b'data-bank-match-state="partial"', partial.data)
        self.assertRegex(partial.data, rb"(?:Noch nicht zugeordnet:|Unmatched amount:) 39[.]00 EUR")
        self.assertNotIn(b'data-bank-match-state="complete"', partial.data)
        with self.assertRaises(ValueError):
            finance.confirm_transaction_match(second["transaction_id"], "eur_receipt", receipt_id, "owner",
                                              allocated_cents=3901)
        finance.confirm_transaction_match(second["transaction_id"], "eur_receipt", receipt_id, "owner",
                                          allocated_cents=3900)
        rows = finance.eur_receipt_matches("owner")
        self.assertEqual([8000, 3900], [row["allocated_cents"] for row in rows])
        self.assertEqual(rows, finance.eur_receipt_matches("owner", receipt_id))
        self.assertEqual([], finance.eur_receipt_matches("owner", other_id))
        self.assertEqual([], finance.eur_receipt_matches("owner", " "))
        self.assertEqual([], finance.eur_receipt_matches("other"))
        self.assertEqual("", self.receipts.get(receipt_id, "owner")["payment_date"])
        page = self.client.get(f"{RECEIPTS}?year=2026&quarter=1")
        self.assertIn(first_url.encode(), page.data)
        self.assertIn(b'data-bank-match-state="complete"', page.data)
        self.assertEqual(1, page.data.count(b'data-bank-match-state='))
        self.assertNotRegex(page.data, rb"(?:Noch nicht zugeordnet:|Unmatched amount:)")
        other_page = self.other.get(page_url)
        self.assertNotIn(first_url.encode(), other_page.data)
        self.assertNotIn(b'data-bank-match-state="complete"', other_page.data)
        with self.client.get(f"{RECEIPTS}/export.zip?year=2026&quarter=1") as response:
            with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
                links = archive.read("Kontoabgleich.csv").decode("utf-8-sig")
                self.assertIn(f"{receipt_id};2026-04-01;80.00;", links)
                self.assertIn(f"{receipt_id};2026-04-02;39.00;", links)

    def test_repeated_original_keeps_one_receipt_and_one_bank_candidate(self):
        fixture = Path(__file__).parent / "fixtures" / "xrechnung" / "cii-01.01a-valid.xml"
        original = fixture.read_bytes()
        self.upload(original, name="invoice.xml", gross="336.90")
        saved = self.receipts.list("owner")[0]
        retry = self.upload(original, day="2026-04-04", name="renamed.xml", gross="99.00")
        self.assertTrue(retry.location.endswith("year=2026&month=3"))
        with self.client.get(retry.location) as found:
            self.assertIn(f'id="receipt-{saved["receipt_id"]}"'.encode(), found.data)
            self.assertIn(f'href="#receipt-{saved["receipt_id"]}"'.encode(), found.data)
            self.assertRegex(found.get_data(as_text=True), r"already recorded|bereits erfasst")
        self.assertEqual([saved], self.receipts.list("owner"))
        self.assertEqual(1, len(DocumentStore(self.root).list_documents()))

        from app.finance_eur_receipts import candidates
        matches = candidates(self.root, "owner", {"amount_cents": -33690, "currency": "EUR"}, {})
        self.assertEqual([saved["receipt_id"]], [match.source_id for match in matches])
        with self.client.get(f"{RECEIPTS}/export.zip?year=2026&quarter=1") as response:
            with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
                files = [name for name in archive.namelist() if name.startswith("Belege/")]
                self.assertEqual(1, len(files))
                self.assertEqual(original, archive.read(files[0]))
        self.upload(original, name="other.xml", gross="336.90", client=self.other)
        self.assertEqual([saved], self.receipts.list("owner"))
        self.assertEqual(1, len(self.receipts.list("other")))
        self.assertNotEqual(saved["receipt_id"], self.receipts.list("other")[0]["receipt_id"])

    def test_two_parallel_uploads_of_same_original_only_archive_once(self):
        original = b"<Invoice>synthetic repeated bytes</Invoice>"
        clients = [app.test_client(), app.test_client()]
        for client in clients:
            self._login(client, "owner")
        contexts = [(client, self._csrf_headers(client)) for client in clients]
        barrier = Barrier(2)

        def upload_original(context):
            client, headers = context
            barrier.wait(timeout=5)
            response = client.post(RECEIPTS, data={
                "year": "2026", "direction": "expense", "receipt_date": "2026-03-31",
                "party": "Synthetic supplier", "gross": "119", "payment_method": "bank",
                "vat_rate": "19", "receipt_file": (io.BytesIO(original), "parallel.xml"),
            }, headers=headers)
            return response.status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual([302, 302], list(pool.map(upload_original, contexts)))
        self.assertEqual(1, len(self.receipts.list("owner")))
        self.assertEqual(1, len(DocumentStore(self.root).list_documents()))

    def _pair_fixture(self):
        pdf = io.BytesIO()
        painter = Canvas(pdf)
        painter.drawString(40, 750, "Synthetic invoice 123456XX")
        painter.save()
        xml = (Path(__file__).parent / "fixtures" / "xrechnung" / "cii-01.01a-valid.xml").read_bytes()
        return pdf.getvalue(), xml

    def _attach(self, row, data, name, *, client=None, revision=None):
        client = client or self.client
        return client.post(f"{RECEIPTS}/{row['receipt_id']}/originals", data={
            "year": "2016", "revision": row["updated_at"] if revision is None else revision,
            "alternate_file": (io.BytesIO(data), name),
        }, headers=self.csrf if client is self.client else self.other_csrf, follow_redirects=True)

    def test_attach_matching_xml_keeps_confirmed_bank_match_and_both_originals(self):
        pdf, xml = self._pair_fixture()
        self.upload(pdf, "2016-04-04", gross="336.90", party="[Seller name]", number="123456XX")
        before = self.receipts.list("owner")[0]
        finance = FinanceStore(self.root)
        account = finance.create_account({"name": "Synthetic giro"}, "owner")
        transaction, _ = finance.import_bank_transaction({
            "account_id": account["account_id"], "booking_date": "2016-04-05", "amount_cents": -33690,
        }, "owner")
        finance.confirm_transaction_match(transaction["transaction_id"], "eur_receipt", before["receipt_id"], "owner")
        allocations = finance.eur_receipt_matches("owner")
        received = self._attach(before, xml, "same.xml")
        self.assertIn("Zweite Originaldatei gespeichert", received.get_data(as_text=True))
        after = self.receipts.list("owner")[0]
        self.assertEqual(before["receipt_id"], after["receipt_id"])
        self.assertEqual(before["document_id"], after["document_id"])
        self.assertEqual(before["gross"], after["gross"])
        self.assertEqual(allocations, finance.eur_receipt_matches("owner"))
        self.assertEqual(hashlib.sha256(xml).hexdigest(), after["alternate_document"]["document_sha256"])
        self.assertEqual(1, len(self.receipts.list("owner")))
        with self.client.get(f"{RECEIPTS}/{before['receipt_id']}/document?original=alternate") as document:
            self.assertEqual(200, document.status_code)
            self.assertEqual(xml, document.data)
        self.assertEqual(404, self.other.get(
            f"{RECEIPTS}/{before['receipt_id']}/document?original=alternate"
        ).status_code)
        with self.client.get(f"{RECEIPTS}/export.zip?year=2016&quarter=2") as response:
            with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
                files = [name for name in archive.namelist() if name.startswith(("Belege/", "Weitere Originale/"))]
                self.assertEqual({pdf, xml}, {archive.read(name) for name in files})
                self.assertEqual(2, len(files))
                self.assertEqual(2, archive.read("EÜR-Belege-2016-Q2.csv").decode("utf-8-sig").count("\n"))
                manifest = archive.read("Belegdateien.csv").decode("utf-8-sig")
                for data in (pdf, xml):
                    self.assertIn(hashlib.sha256(data).hexdigest(), manifest)
        self.upload(xml, "2016-04-04", gross="336.90", party="[Seller name]", number="123456XX")
        self.assertEqual([after], self.receipts.list("owner"))

    @unittest.skipUnless(shutil.which("pdftoppm"), "requires Poppler for real pair printing")
    def test_pdf_alternate_replaces_xml_only_in_printing_not_archive(self):
        pdf, xml = self._pair_fixture()
        self.upload(xml, "2016-04-04", name="original.xml", gross="336.90", party="[Seller name]", number="123456XX")
        row = self.receipts.list("owner")[0]
        self.assertIn("Zweite Originaldatei gespeichert", self._attach(row, pdf, "view.pdf").get_data(as_text=True))
        with self.client.get(f"{RECEIPTS}/print.pdf?year=2016&quarter=2") as output:
            self.assertEqual(200, output.status_code)
            pages = PdfReader(io.BytesIO(output.data)).pages
            self.assertEqual(1, len(pages))
            self.assertEqual(1, len(pages[0].images))

    def test_pairing_refuses_mismatch_stale_revision_and_other_owner_before_archive(self):
        pdf, xml = self._pair_fixture()
        self.upload(pdf, "2016-04-04", gross="336.90", party="[Seller name]", number="123456XX")
        before = self.receipts.list("owner")[0]
        self.assertEqual(404, self._attach(before, xml, "same.xml", client=self.other).status_code)
        self.assertIn("Beleg wurde geändert", self._attach(before, xml, "same.xml", revision="old").get_data(as_text=True))
        different = xml.replace(b"<ram:ID>123456XX</ram:ID>", b"<ram:ID>wrong</ram:ID>", 1)
        self.assertNotEqual(xml, different)
        self.assertIn("weichen ab", self._attach(before, different, "wrong.xml").get_data(as_text=True))
        self.assertEqual([before], self.receipts.list("owner"))
        self.assertEqual(1, len(DocumentStore(self.root).list_documents()))

    def _ubl_mixed_fixture(self):
        file = Path(__file__).parent / "fixtures" / "xrechnung" / "ubl001-valid.xml"
        return file.read_bytes().replace(
            b"@xrechnung.spec.id@", b"urn:cen.eu:en16931:2017#compliant#urn:xeinkauf.de:kosit:xrechnung_3.0"
        )

    def test_preview_and_confirm_archived_mixed_tax_without_changing_bank_match(self):
        pdf, _ = self._pair_fixture()
        xml = self._ubl_mixed_fixture()
        self.upload(pdf, "2015-01-09", gross="250.33", party="De Koksmaat", number="12115118")
        row = self.receipts.list("owner")[0]
        self.assertIn("Zweite Originaldatei gespeichert", self._attach(row, xml, "mixed.xml").get_data(as_text=True))
        finance = FinanceStore(self.root)
        account = finance.create_account({"name": "Synthetic giro"}, "owner")
        transaction, _ = finance.import_bank_transaction({
            "account_id": account["account_id"], "booking_date": "2015-01-10", "amount_cents": -25033,
        }, "owner")
        finance.confirm_transaction_match(transaction["transaction_id"], "eur_receipt", row["receipt_id"], "owner")
        allocations = finance.eur_receipt_matches("owner")
        url = f"{RECEIPTS}/{row['receipt_id']}/xml-tax?year=2015&month=1"
        before = self.receipts.get(row["receipt_id"], "owner")
        self.assertIn(url.replace("&", "&amp;").encode(),
                      self.client.get(f"{RECEIPTS}?year=2015&month=1").data)
        preview = self.client.get(url)
        self.assertEqual(200, preview.status_code)
        self.assertEqual("private, no-store", preview.headers["Cache-Control"])
        for value in (b"210.36", b"39.97", b"229.60", b"20.73"):
            self.assertIn(value, preview.data)
        token = re.search(rb'name="review_token" value="([^"]+)"', preview.data)[1].decode()
        self.assertEqual(before, self.receipts.get(row["receipt_id"], "owner"))
        self.assertEqual(404, self.other.get(url).status_code)
        self.assertEqual(400, self.other.post(url, data={"review_token": token}, headers=self.other_csrf).status_code)
        self.assertEqual(403, self.client.post(url, data={"review_token": token}).status_code)
        self.assertEqual(302, self.client.post(url, data={"review_token": token}, headers=self.csrf).status_code)
        self.assertEqual(409, self.client.post(url, data={"review_token": token}, headers=self.csrf).status_code)
        updated = self.receipts.get(row["receipt_id"], "owner")
        self.assertEqual(("229.60", "20.73", "", "xrechnung"),
                         tuple(updated[key] for key in ("net", "tax", "vat_rate", "tax_source")))
        for key in ("receipt_id", "gross", "document_sha256", "alternate_document", "payment_date"):
            self.assertEqual(before[key], updated[key])
        self.assertEqual(allocations, finance.eur_receipt_matches("owner"))
        with self.client.get(f"{RECEIPTS}/export.zip?year=2015&month=1") as result:
            with zipfile.ZipFile(io.BytesIO(result.data)) as archive:
                files = [n for n in archive.namelist() if n.startswith(("Belege/", "Weitere Originale/"))]
                self.assertEqual({pdf, xml}, {archive.read(n) for n in files})
                self.assertIn(b";250.33;229.60;20.73;;bank;", archive.read("EÜR-Belege-2015-01.csv"))

    def test_xml_tax_confirmation_rechecks_archived_original(self):
        xml = self._ubl_mixed_fixture()
        self.upload(xml, "2015-01-09", name="mixed.xml", gross="250.33",
                    party="De Koksmaat", number="12115118")
        row = self.receipts.list("owner")[0]
        url = f"{RECEIPTS}/{row['receipt_id']}/xml-tax?year=2015"
        page = self.client.get(url)
        self.assertEqual(200, page.status_code)
        token = re.search(rb'name="review_token" value="([^"]+)"', page.data)[1].decode()
        file = Path(DocumentStore(self.root).get_document(row["document_id"])["last_path"])
        if not file.is_absolute():
            file = self.root / file
        changed = xml.replace(b"20.73", b"30.73", 1)
        self.assertNotEqual(xml, changed)
        file.write_bytes(changed)
        self.assertIn(self.client.post(url, data={"review_token": token}, headers=self.csrf).status_code, {409, 422})
        self.assertEqual(row, self.receipts.get(row["receipt_id"], "owner"))

    def test_xml_tax_confirmation_rechecks_state_under_lock(self):
        self.upload(self._ubl_mixed_fixture(), "2015-01-09", name="mixed.xml", gross="250.33",
                    party="De Koksmaat", number="12115118")
        row = self.receipts.list("owner")[0]
        url = f"{RECEIPTS}/{row['receipt_id']}/xml-tax?year=2015"
        page = self.client.get(url)
        self.assertEqual(200, page.status_code)
        token = re.search(rb'name="review_token" value="([^"]+)"', page.data)[1].decode()
        self.receipts.update(row["receipt_id"], {**row, "note": "Changed after review", "payment_date": "2015-01-11"}, "owner")
        current = self.receipts.get(row["receipt_id"], "owner")
        self.assertEqual(409, self.client.post(url, data={"review_token": token}, headers=self.csrf).status_code)
        self.assertEqual(current, self.receipts.get(row["receipt_id"], "owner"))
        self.receipts.set_reviewed(row["receipt_id"], True, "owner")
        self.assertEqual(422, self.client.get(url).status_code)

    def test_adopt_declared_mixed_rate_tax_without_changing_original_or_estimated_rate(self):
        xml = self._ubl_mixed_fixture()
        self.upload(xml, "2015-01-09", name="mixed.xml", gross="250.33",
                    party="De Koksmaat", number="12115118", tax_source="xrechnung")
        row = self.receipts.list("owner")[0]
        self.assertEqual(("229.60", "20.73", "", "xrechnung"),
                         tuple(row.get(key) for key in ("net", "tax", "vat_rate", "tax_source")))
        self.assertEqual("20.73", self.receipts.summary([row])["tax_expense"])
        with self.client.get(f"{RECEIPTS}/export.zip?year=2015&month=1") as exported:
            with zipfile.ZipFile(io.BytesIO(exported.data)) as archive:
                csv_text = archive.read("EÜR-Belege-2015-01.csv").decode("utf-8-sig")
                self.assertIn(";250.33;229.60;20.73;;bank;", csv_text)
                self.assertIn(";XRechnung", csv_text)
                self.assertEqual(xml, archive.read(next(name for name in archive.namelist() if name.startswith("Belege/"))))
        url = f"{RECEIPTS}/{row['receipt_id']}/update"
        data = {"year": "2015", "direction": "expense", "receipt_date": row["receipt_date"],
                "party": row["party"], "receipt_number": row["receipt_number"], "gross": row["gross"],
                "payment_method": "bank", "note": "nützliche Ergänzung", "category": "Supplies"}
        self.client.post(url, data={**data, "vat_rate": "19"}, headers=self.csrf)
        self.assertEqual(row, self.receipts.get(row["receipt_id"], "owner"))
        self.client.post(url, data=data, headers=self.csrf)
        edited = self.receipts.get(row["receipt_id"], "owner")
        self.assertEqual("nützliche Ergänzung", edited["note"])
        self.assertEqual(("229.60", "20.73"), (edited["net"], edited["tax"]))

    def test_adopt_cii_tax_and_reject_bad_declared_totals_before_archive(self):
        _, xml = self._pair_fixture()
        self.upload(xml, "2016-04-04", name="single.xml", gross="336.90",
                    party="[Seller name]", number="123456XX", tax_source="xrechnung")
        row = self.receipts.list("owner")[0]
        self.assertEqual(("314.86", "22.04"), (row["net"], row["tax"]))
        ubl = self._ubl_mixed_fixture()
        broken = ubl.replace(b'>20.73</cbc:TaxAmount>', b'>20.74</cbc:TaxAmount>', 1)
        self.assertNotEqual(broken, ubl)
        wrong_currency = ubl.replace(b'<cbc:TaxExclusiveAmount currencyID="EUR">',
                                     b'<cbc:TaxExclusiveAmount currencyID="USD">', 1)
        self.assertNotEqual(wrong_currency, ubl)
        for data, gross in ((broken, "250.33"), (wrong_currency, "250.33"),
                            (ubl, "251"), (b"%PDF-not-xml", "250.33")):
            self.upload(data, "2015-01-09", name="invalid.xml", gross=gross,
                        party="De Koksmaat", number="12115118", tax_source="xrechnung")
        self.assertEqual([row], self.receipts.list("owner"))
        self.assertEqual(1, len(DocumentStore(self.root).list_documents()))

    def test_single_internal_zip_has_only_the_owned_receipt_and_all_its_confirmed_matches(self):
        pdf, xml = self._pair_fixture()
        self.upload(pdf, "2016-04-04", gross="336.90", party="[Seller name]", number="123456XX")
        row = self.receipts.list("owner")[0]
        self.assertIn("Zweite Originaldatei gespeichert", self._attach(row, xml, "same.xml").get_data(as_text=True))
        self.upload(b"unrelated original", "2016-04-06", number="UNRELATED")
        self.upload(b"admin cannot export this", "2016-04-04", client=self.other)
        foreign = self.receipts.list("other")[0]
        other = self.receipts.list("owner")[0]
        finance = FinanceStore(self.root)
        account = finance.create_account({"name": "Private account label"}, "owner")
        wanted_ids = set()
        for day, cents, selected in (
            ("2016-06-30", 20000, row), ("2016-07-01", 13690, row),
            ("2016-04-25", 11900, other), ("2016-06-02", 123, None),
        ):
            txn, _ = finance.import_bank_transaction({
                "account_id": account["account_id"], "booking_date": day,
                "amount_cents": -cents, "counterparty_name": "Private bank statement text",
            }, "owner")
            if selected:
                finance.confirm_transaction_match(txn["transaction_id"], "eur_receipt", selected["receipt_id"],
                                                  "owner", allocated_cents=cents)
            if selected is row:
                wanted_ids.add(txn["transaction_id"])
        path = f"{RECEIPTS}/{row['receipt_id']}/export.zip"
        listing = self.client.get(f"{RECEIPTS}?year=2016&quarter=2")
        self.assertIn(path.encode(), listing.data)
        self.assertEqual(404, self.other.get(path).status_code)
        self.assertEqual(404, self.client.get(f"{RECEIPTS}/{foreign['receipt_id']}/export.zip").status_code)
        before = self.receipts.get(row["receipt_id"], "owner")
        with self.client.get(path) as output:
            self.assertEqual(200, output.status_code)
            self.assertEqual("private, no-store", output.headers["Cache-Control"])
            self.assertIn("Intern-", output.headers["Content-Disposition"])
            with zipfile.ZipFile(io.BytesIO(output.data)) as archive:
                files = [n for n in archive.namelist() if n.startswith(("Belege/", "Weitere Originale/"))]
                self.assertEqual({pdf, xml}, {archive.read(n) for n in files})
                receipt_csv = archive.read("EÜR-Einzelbeleg.csv").decode("utf-8-sig")
                self.assertEqual(2, len(receipt_csv.splitlines()))
                self.assertIn("123456XX", receipt_csv)
                self.assertNotIn("UNRELATED", receipt_csv)
                matches = archive.read("Kontoabgleich.csv").decode("utf-8-sig").splitlines()[1:]
                self.assertEqual(wanted_ids, {line.split(";")[-1] for line in matches})
                self.assertEqual(["2016-06-30", "2016-07-01"], [line.split(";")[1] for line in matches])
                self.assertNotIn("Private", "\n".join(matches))
                self.assertIn("Nicht zum Kundendownload", archive.read("Hinweise.txt").decode())
        self.assertEqual(before, self.receipts.get(row["receipt_id"], "owner"))

    def test_booking_period_filters_allocations_not_manual_payment_date(self):
        original = b"<Invoice>synthetic receipt archive fixture</Invoice>"
        self.upload(original, day="2026-03-30", name="invoice.xml")
        self.upload(b"no bank match", day="2026-03-31", paid="2026-04-04")
        self.upload(b"other account document", client=self.other)
        owner_receipts = self.receipts.list("owner")
        receipt_id = next(item["receipt_id"] for item in owner_receipts if item["receipt_date"] == "2026-03-30")
        untouched_id = next(item["receipt_id"] for item in owner_receipts if item["receipt_date"] == "2026-03-31")
        finance = FinanceStore(self.root)
        account = finance.create_account({"name": "Synthetic account"}, "owner")
        transactions = []
        for day, cents in (("2026-03-31", 8000), ("2026-04-02", 3900)):
            txn, _ = finance.import_bank_transaction({
                "account_id": account["account_id"], "booking_date": day,
                "amount_cents": -cents, "counterparty_name": "Synthetic Office Supplies",
            }, "owner")
            finance.confirm_transaction_match(txn["transaction_id"], "eur_receipt", receipt_id, "owner",
                                              allocated_cents=cents)
            transactions.append(txn)
        for quarter, wanted, excluded, cents in ((1, "2026-03-31", "2026-04-02", "80.00"),
                                                 (2, "2026-04-02", "2026-03-31", "39.00")):
            query = f"year=2026&quarter={quarter}&basis=booking"
            with self.subTest(quarter=quarter):
                page = self.client.get(f"{RECEIPTS}?{query}")
                self.assertEqual(200, page.status_code)
                self.assertIn(b"Bankbuchungsdatum", page.data)
                self.assertIn(wanted.encode(), page.data)
                self.assertNotIn(excluded.encode(), page.data)
                self.assertNotIn(untouched_id.encode(), page.data)
                self.assertNotIn(b'data-bank-match-state=', page.data)
                with self.client.get(f"{RECEIPTS}/export.zip?{query}") as response:
                    self.assertEqual(200, response.status_code)
                    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
                        originals = [name for name in archive.namelist() if name.startswith("Belege/")]
                        self.assertEqual([original], [archive.read(name) for name in originals])
                        csv = archive.read("Kontoabgleich.csv").decode("utf-8-sig")
                        self.assertEqual(2, len(csv.splitlines()))
                        self.assertIn(f"{receipt_id};{wanted};{cents};", csv)
                        self.assertNotIn(excluded, csv)
                with self.client.get(f"{RECEIPTS}/export.csv?{query}") as matching_csv:
                    self.assertEqual(200, matching_csv.status_code)
                    self.assertEqual(csv, matching_csv.data.decode("utf-8-sig"))
                other_page = self.other.get(f"{RECEIPTS}?{query}")
                self.assertEqual(200, other_page.status_code)
                self.assertNotIn(receipt_id.encode(), other_page.data)
                self.assertNotIn(wanted.encode(), other_page.data)
        self.assertEqual("", self.receipts.get(receipt_id, "owner")["payment_date"])
        for txn in transactions:
            self.assertEqual(txn, finance.bank_transaction(txn["transaction_id"], "owner"))

    def test_two_parallel_transactions_cannot_both_consume_the_same_receipt_amount(self):
        self.upload(b"same source", gross="100")
        receipt_id = self.receipts.list("owner")[0]["receipt_id"]
        finance = FinanceStore(self.root)
        account = finance.create_account({"name": "Synthetic giro"}, "owner")
        transactions = [finance.import_bank_transaction({
            "account_id": account["account_id"], "booking_date": day,
            "amount_cents": -7000, "counterparty_name": "Synthetic counterparty",
        }, "owner")[0]["transaction_id"] for day in ("2026-04-01", "2026-04-02")]
        barrier = Barrier(2)

        def assign(transaction_id):
            barrier.wait(timeout=10)
            try:
                finance.confirm_transaction_match(transaction_id, "eur_receipt", receipt_id, "owner",
                                                  allocated_cents=7000)
            except ValueError:
                return False
            return True

        with ThreadPoolExecutor(max_workers=2) as workers:
            self.assertCountEqual([True, False], workers.map(assign, transactions))
        matches = finance.eur_receipt_matches("owner")
        self.assertEqual(1, len(matches))
        self.assertEqual(7000, matches[0]["allocated_cents"])
        # Exact same confirmed match is idempotent and does not create another allocation.
        finance.confirm_transaction_match(matches[0]["transaction_id"], "eur_receipt", receipt_id, "owner",
                                          allocated_cents=7000)
        self.assertEqual(matches, finance.eur_receipt_matches("owner"))
