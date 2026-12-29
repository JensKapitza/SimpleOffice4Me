"""PayPal preview: strictly synthetic amounts, identities and report files."""
import csv
import hashlib
from io import BytesIO, StringIO
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
import unittest

from bs4 import BeautifulSoup
from app import app, db
from app.finance_paypal_preview import CSV_LIMIT, MAX_ROWS, PayPalPreviewError, parse_activity_csv
from tests.http_api_fixture import PublicHttpTestCase

LIST = "/documents/business/bookkeeping/finances/source-profiles"
PREVIEW = "/documents/business/bookkeeping/finances/paypal-preview"
HEADER = ("Date", "Time", "TimeZone", "Type", "Status", "Currency", "Gross", "Fee", "Net",
          "Transaction ID", "Reference Txn ID", "Balance Impact", "Balance", "Name")
ROWS = (
    ("01/15/2026", "10:30:00", "PST", "Synthetic payment", "Completed", "EUR", "1,200.00", "-20.10",
     "1179.90", "SYNTH001", "", "Credit", "1179.90", "Synthetic private name"),
    ("01/16/2026", "10:30:00", "PST", "Synthetic refund", "Completed", "EUR", "-40.00", "+0.70",
     "-39.30", "SYNTH002", "SYNTH001", "Debit", "1140.60", "Synthetic private name"),
    ("01/16/2026", "10:30:00", "PST", "Authorization", "Pending", "USD", "17.00", "",
     "", "SYNTH003", "", "Memo", "", "Synthetic private name"),
)


def payload(rows=ROWS, header=HEADER):
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(header)
    writer.writerows(rows)
    return output.getvalue().encode("utf-8")


class PayPalParserTests(unittest.TestCase):
    def test_exact_signed_fields_and_duplicate_ids_are_not_combined(self):
        raw = payload((*ROWS, ROWS[0]))
        preview = parse_activity_csv(raw)
        self.assertEqual(hashlib.sha256(raw).hexdigest(), preview.digest)
        self.assertEqual((2, 3, 4, 5), tuple(row.line for row in preview.rows))
        self.assertEqual(("1200.00", "-20.10", "1179.90", "EUR", "Credit"),
                         (preview.rows[0].gross, preview.rows[0].fee, preview.rows[0].net,
                          preview.rows[0].currency, preview.rows[0].impact))
        self.assertEqual(("-40.00", "+0.70", "-39.30", "SYNTH001"),
                         (preview.rows[1].gross, preview.rows[1].fee, preview.rows[1].net, preview.rows[1].reference))
        self.assertEqual(("17.00", "", "", "USD", "Memo", "Pending"),
                         (preview.rows[2].gross, preview.rows[2].fee, preview.rows[2].net,
                          preview.rows[2].currency, preview.rows[2].impact, preview.rows[2].status))
        self.assertEqual(frozenset({"SYNTH001"}), preview.repeated_ids)
        multi = parse_activity_csv(payload(((*ROWS[0][:-1], "Ignored\nname"), ROWS[1])))
        self.assertEqual((2, 3, 4), (multi.rows[0].line, multi.rows[0].end_line, multi.rows[1].line))
        self.assertEqual("01/15/2026", multi.rows[0].day)  # exported text, not guessed locale

    def test_malformed_and_oversize_reject_whole_report(self):
        for raw, code in (
            (b"A,B\n1,2\n", "format"), (payload(header=(*HEADER[:-1], "Date")), "format"),
            (payload((ROWS[0][:-1],)), "format"), (payload(((*ROWS[0][:6], "1.200,00", *ROWS[0][7:]),)), "numbers"),
            (payload(((*ROWS[0][:6], "NaN", *ROWS[0][7:]),)), "numbers"),
            (payload(((*ROWS[0][:11], "Unknown", *ROWS[0][12:]),)), "format"),
            (payload(((*ROWS[0][:4], "Unknown", *ROWS[0][5:]),)), "format"),
            (payload(((*ROWS[0][:5], "eUr", *ROWS[0][6:]),)), "format"),
            (payload(((*ROWS[0][:5], "ZZZ", *ROWS[0][6:]),)), "format"),
            (payload((ROWS[0],) * (MAX_ROWS + 1)), "rows"), (b"x" * (CSV_LIMIT + 1), "size"),
        ):
            with self.subTest(code=code, length=len(raw)):
                with self.assertRaisesRegex(PayPalPreviewError, "^" + code + "$"):
                    parse_activity_csv(raw)


class PayPalPreviewHttpTests(PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        from app.password_security import hash_password
        with app.app_context():
            connection = db.get_db()
            connection.execute("INSERT INTO user(username,password,is_admin,created_at,updated_at) VALUES(?,?,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                               ("second", hash_password("test-only-api-password")))
            connection.commit()
            self.owner = connection.execute("SELECT id FROM user WHERE username='owner'").fetchone()[0]
            self.foreign = connection.execute("SELECT id FROM user WHERE username='second'").fetchone()[0]
        self.ids = tuple("0" * 25 + str(i) + "bbbbbb" for i in range(1, 5))
        self.foreign_id = "f" + "0" * 24 + "1bbbbbb"
        with app.app_context():
            from app.finance_source_profiles import add_source_profile
            connection = db.get_db()
            for id_, provider, usage, owner in (
                (self.ids[0], "paypal", "private", self.owner),
                (self.ids[1], "paypal", "private", self.owner),
                (self.ids[2], "paypal", "business", self.owner),
                (self.ids[3], "amazon", "private", self.owner),
                (self.foreign_id, "paypal", "private", self.foreign),
            ):
                with patch("app.finance_source_profiles.uuid4", return_value=SimpleNamespace(hex=id_)):
                    add_source_profile(connection, owner, provider, usage, "Haus")
        self.headers = self._csrf_headers(self.client, LIST)
        self.client.get(self.path(self.ids[0]))

    def path(self, key):
        return PREVIEW + "?source=" + key

    def post(self, key, raw, *, headers=None):
        return self.client.post(self.path(key), data={"activity": (BytesIO(raw), "synthetic.csv")},
                                headers=self.headers if headers is None else headers)

    def business_data(self):
        with app.app_context():
            connection = db.get_db()
            names = [row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'finance_%' ORDER BY name")]
            data = {name: [tuple(row) for row in connection.execute(f'SELECT * FROM "{name}"')] for name in names}
        root = Path(app.config["DOCUMENT_ROOT"])
        # Ordinary authenticated HTTP calls advance this existing usage database.
        # Compare actual licence invoices/months and check report data never enters it;
        # other document-root files must remain byte-identical.
        import sqlite3
        license_path = root / ".simpleoffice-meta/licensing.sqlite3"
        files = {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
                 for p in root.rglob("*") if p.is_file() and p != license_path}
        if license_path.exists():
            with sqlite3.connect(license_path.as_uri() + "?mode=ro", uri=True) as connection:
                data["license_invoice"] = connection.execute("SELECT * FROM license_invoice").fetchall()
                data["license_month"] = connection.execute("SELECT * FROM license_month").fetchall()
            for marker in (b"SYNTH001", b"synthetic.csv", b"Synthetic private name"):
                self.assertNotIn(marker, license_path.read_bytes())
        return data, files

    def test_two_private_business_sources_repeated_preview_no_booking_or_files(self):
        before = self.business_data()
        raw = payload((*ROWS, ROWS[0]))
        for language, identity, personal, business in (
            ("de", "Kennung", "Privat", "Geschäftlich"), ("en", "ID", "Personal", "Business"),
        ):
            with self.client.session_transaction() as state:
                state["simpleoffice_language"] = language
            links = BeautifulSoup(self.client.get(LIST).data, "html.parser")
            for key, ref, usage in ((self.ids[0], "1bbbbbb", personal),
                                    (self.ids[1], "2bbbbbb", personal),
                                    (self.ids[2], "", business)):
                with self.subTest(language=language, source=key):
                    path = self.path(key)
                    own = links.select_one(f'a[href="{path}"]')
                    self.assertIsNotNone(own)
                    if ref:
                        self.assertTrue(own["aria-label"].endswith(identity + " " + ref))
                    shown = self.client.get(path)
                    self.assertEqual(200, shown.status_code)
                    self.assertNotIn("SYNTH001", shown.get_data(as_text=True))
                    result = self.post(key, raw)
                    self.assertEqual(200, result.status_code)
                    self.assertIn("no-store", result.headers["Cache-Control"])
                    self.assertEqual("no-referrer", result.headers["Referrer-Policy"])
                    page = BeautifulSoup(result.data, "html.parser")
                    self.assertIn(usage, page.select_one("#paypal-source").get_text(" ", strip=True))
                    self.assertEqual(path, page.select_one("form[enctype]")["action"])
                    if ref:
                        self.assertEqual(ref, page.select_one("#paypal-source [data-source-profile-ref]").get_text(strip=True))
                    else:
                        self.assertIsNone(page.select_one("#paypal-source [data-source-profile-ref]"))
                    rows = page.select("[data-paypal-row]")
                    self.assertEqual(4, len(rows))
                    self.assertEqual("-20.10", rows[0].select_one("[data-paypal-fee]").get_text(strip=True))
                    self.assertEqual("Memo", rows[2].select_one("[data-paypal-impact]").get_text(strip=True))
                    self.assertEqual("—", rows[2].select_one("[data-paypal-net]").get_text(strip=True))
                    self.assertEqual(2, len(page.select(".badge.text-bg-warning")))
                    self.assertIn(hashlib.sha256(raw).hexdigest(), page.get_text())
                    self.assertNotIn("Synthetic private name", page.get_text())
                    self.assertNotIn(self.foreign_id, result.get_data(as_text=True))
        self.assertEqual(before, self.business_data())
        with app.app_context():
            events = " ".join(row[0] for row in db.get_db().execute("SELECT detail FROM security_event"))
            self.assertNotIn("SYNTH001", events)
            self.assertNotIn("synthetic.csv", events)

    def test_invalid_source_and_request_do_not_enter_parser(self):
        with patch("app.finance_paypal_preview.parse_activity_csv") as parse:
            for key in (self.foreign_id, self.ids[3], "0" * 32):
                self.assertEqual(404, self.client.get(self.path(key)).status_code)
                self.assertEqual(404, self.post(key, payload()).status_code)
            self.assertEqual(400, self.client.get(PREVIEW).status_code)
            self.assertEqual(400, self.client.get(self.path(self.ids[0]) + "&source=" + self.ids[1]).status_code)
            oversized = self.post(self.ids[0], b"x" * (CSV_LIMIT + 128 * 1024))
            self.assertEqual(413, oversized.status_code)
            self.assertIn("Ressourcengrenze", oversized.get_data(as_text=True))
            self.assertNotIn("konfigurierte Upload-Limit", oversized.get_data(as_text=True))
            self.assertEqual(403, self.post(self.ids[0], payload(), headers={}).status_code)
            parse.assert_not_called()
        response = self.post(self.ids[0], b"unsupported\n")
        self.assertEqual(400, response.status_code)
        self.assertIsNone(BeautifulSoup(response.data, "html.parser").select_one("[data-paypal-row]"))
        raw = payload(((*ROWS[0][:3], "<script>synthetic</script>", *ROWS[0][4:]),))
        result = self.post(self.ids[0], raw)
        self.assertEqual(200, result.status_code)
        self.assertIn("&lt;script&gt;synthetic&lt;/script&gt;", result.get_data(as_text=True))
        self.assertNotIn("<script>synthetic</script>", result.get_data(as_text=True))

    def test_source_transfer_after_parse_discards_result_and_session_after_render(self):
        from flask import render_template as original_render

        def transfer(raw):
            preview = parse_activity_csv(raw)
            connection = db.get_db()
            connection.execute("UPDATE finance_source_profile SET user_id=? WHERE id=?", (self.foreign, self.ids[0]))
            connection.commit()
            return preview
        with patch("app.finance_paypal_preview.parse_activity_csv", side_effect=transfer):
            response = self.post(self.ids[0], payload())
        self.assertEqual(409, response.status_code)
        self.assertNotIn("SYNTH001", response.get_data(as_text=True))

        def revoke(template, *args, **kwargs):
            result = original_render(template, *args, **kwargs)
            if template == "finance/paypal_preview.html":
                connection = db.get_db()
                connection.execute("UPDATE user SET auth_version=auth_version+1 WHERE id=?", (self.owner,))
                connection.commit()
            return result
        with patch("flask.render_template", side_effect=revoke):
            response = self.post(self.ids[1], payload())
        self.assertEqual(403, response.status_code)
        self.assertNotIn("SYNTH001", response.get_data(as_text=True))
        self.assertIn("no-store", response.headers["Cache-Control"])
