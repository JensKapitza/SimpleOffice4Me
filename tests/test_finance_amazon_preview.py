"""Synthetic Amazon private order and invoice preview acceptance."""

import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.finance_amazon_preview import CSV_LIMIT, AmazonPreviewError, match_pdf_text, parse_orders, parse_physical_orders


FIRST = "305-1234567-1234567"
SECOND = "305-1234567-1234568"
FIXTURE = (
    "Order ID,Order Date,Total Owed,Shipping Address\n"
    f"{FIRST},2026-12-01T10:00:00Z,24.90,private-address\n"
    f"{FIRST},2026-12-01T10:00:00Z,24.90,private-address\n"
    f"{SECOND},2026-12-02T10:00:00Z,24.90,private-address\n"
    "wrong,2026-12-01,24.90,private-address\n"
).encode()


class AmazonPreviewCoreTests(unittest.TestCase):
    def test_orders_group_line_rows_but_not_different_orders_with_same_amount(self):
        preview = parse_orders(FIXTURE)
        self.assertEqual([(FIRST, "2026-12-01", 2), (SECOND, "2026-12-02", 1)],
                         [(o.id, o.day, o.rows) for o in preview.orders])
        self.assertEqual(1, preview.unknown_rows)
        self.assertNotIn("private-address", repr(preview))

    def test_semicolon_dd_and_conflicting_days(self):
        preview = parse_orders(
            (f"Bestellnummer;Bestelldatum\n{FIRST};2026-12-21\n{FIRST};2026-12-23\n").encode()
        )
        self.assertEqual("", preview.orders[0].day)
        self.assertEqual(2, preview.orders[0].rows)

    def test_invalid_or_unbounded_csv(self):
        for data in (b"", b"x" * (CSV_LIMIT + 1), b"wrong,header\nbogus,other", b"Order ID\n\xff"):
            with self.subTest(length=len(data)), self.assertRaises(AmazonPreviewError):
                parse_orders(data)

    def test_physical_orders_json_keeps_missing_ids_unmatched_and_never_uses_event_date(self):
        day = {"marketplace": "DE", "orderDate": "2026-12-01T10:00:00Z",
               "eventDate": "2026-12-03T10:00:00Z"}
        records = [{**day, "orderId": FIRST, "productName": "not exported"},
                   {**day, "orderId": FIRST}, day,
                   {**day, "marketplace": "FR", "orderId": SECOND}]
        result = parse_physical_orders(json.dumps(records).encode())
        self.assertEqual([(FIRST, "2026-12-01", 2)], [(o.id, o.day, o.rows) for o in result.orders])
        self.assertEqual(2, result.unknown_rows)
        self.assertNotIn("not exported", repr(result))
        with self.assertRaises(AmazonPreviewError):
            parse_physical_orders(b'[{"marketplace":"DE","marketplace":"FR"}]')

    def test_pdf_only_explicit_unique_reference_creates_a_proposal(self):
        ids = {FIRST, SECOND}
        self.assertEqual(("suggested", FIRST, "invoice"),
                         match_pdf_text(f"Rechnung\nBestellnummer: {FIRST}\n24,90 EUR", ids))
        self.assertEqual(("suggested", FIRST, "credit"),
                         match_pdf_text(f"Gutschrift\nOrder ID:\n{FIRST}", ids))
        self.assertEqual(("ambiguous", "", "invoice"),
                         match_pdf_text(f"Invoice\nOrder Number: {FIRST}\nOrder ID: {SECOND}", ids))
        self.assertEqual(("unverified", "", "invoice"),
                         match_pdf_text(f"Rechnung\nUnbeschriftet {FIRST}\n24,90 EUR", ids))
        self.assertEqual(("unverified", FIRST, "unknown"),
                         match_pdf_text(f"Versandbestätigung\nOrder ID: {FIRST}", ids))


class AmazonPreviewHttpTests(unittest.TestCase):
    def setUp(self):
        from app import app, db
        from werkzeug.security import generate_password_hash

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        config = {k: app.config.get(k) for k in (
            "DATABASE", "DOCUMENT_ROOT", "SECRET_KEY", "TESTING", "TEST_CSRF_PROTECTION",
        )}
        self.addCleanup(lambda: app.config.update(config))
        app.config.update(DATABASE=str(self.root / "auth.sqlite3"), DOCUMENT_ROOT=str(self.root),
                          SECRET_KEY="amazon-preview-test", TESTING=True, TEST_CSRF_PROTECTION=False)
        with app.app_context():
            db.ensure_auth_database()
            conn = db.get_db()
            conn.execute(
                "INSERT INTO user(username,password,is_admin,created_at,updated_at) "
                "VALUES(?,?,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                ("amazon-test", generate_password_hash("test-only-password")),
            )
            conn.commit()
        self.app = app
        self.client = app.test_client()
        self.client.post("/auth/login", data={"username": "amazon-test", "password": "test-only-password"})
        with self.client.session_transaction() as session:
            session["_csrf_token"] = "m" * 40
            session["simpleoffice_language"] = "de"
        app.config["TEST_CSRF_PROTECTION"] = True
        self.url = "/documents/business/bookkeeping/finances/amazon-preview"

    def submit(self, csrf=True):
        return self.client.post(self.url, data={
            "orders": (io.BytesIO(FIXTURE), "synthetic.csv"),
            "pdfs": [(io.BytesIO(b"%PDF-1.6 fake"), "sensitive-private-title.pdf"),
                     (io.BytesIO(b"%PDF-1.6 fake"), "same-bytes.pdf")],
        }, headers={"X-CSRF-Token": "m" * 40} if csrf else {})

    def test_preview_requires_login_and_csrf(self):
        self.assertEqual(302, self.app.test_client().get(self.url).status_code)
        with patch("app.finance_amazon_preview._pdf_text") as reader:
            self.assertEqual(403, self.submit(csrf=False).status_code)
            reader.assert_not_called()

    def test_preview_shows_only_proposal_and_deduplicates_content(self):
        with patch("app.finance_amazon_preview._pdf_text",
                   return_value=f"Rechnung\nBestellnummer: {FIRST}") as reader:
            response = self.submit()
        self.assertEqual(200, response.status_code)
        self.assertIn("no-store", response.headers["Cache-Control"])
        body = response.get_data(as_text=True)
        self.assertIn("Passende beschriftete Bestellreferenz", body)
        self.assertIn("Doppelt in dieser Auswahl", body)
        self.assertNotIn("private-address", body)
        self.assertNotIn("sensitive-private-title", body)
        self.assertFalse(any(self.root.rglob("*.pdf")))
        reader.assert_called_once()

    def test_preview_accepts_extracted_physical_orders_json(self):
        day = {"marketplace": "DE", "orderDate": "2026-12-01T10:00:00Z",
               "eventDate": "2026-12-03T10:00:00Z"}
        payload = json.dumps([{**day, "orderId": FIRST}, day]).encode()
        response = self.client.post(self.url, data={"orders": (io.BytesIO(payload), "physical-orders.json")},
                                    headers={"X-CSRF-Token": "m" * 40})
        self.assertEqual(200, response.status_code)
        body = response.get_data(as_text=True)
        self.assertIn(FIRST, body)
        self.assertIn("Nicht zugeordnete Datensätze: 1", body)
        self.assertNotIn("2026-12-03", body)
