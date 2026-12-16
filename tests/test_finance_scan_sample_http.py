"""Finance sample-only authorization, bounded upload and actual preview."""
import io
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from werkzeug.security import generate_password_hash

from app import app, db
from app.finance_scan_sample import SCAN_SAMPLE_SLOT


class FinanceScanSampleHTTPTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        config = {k: app.config.get(k) for k in (
            "DATABASE", "DOCUMENT_ROOT", "SECRET_KEY", "TESTING", "TEST_CSRF_PROTECTION",
        )}
        self.addCleanup(lambda: app.config.update(config))
        app.config.update(DATABASE=str(self.root / "auth.sqlite3"), DOCUMENT_ROOT=str(self.root),
                          SECRET_KEY="finance-sample-test", TESTING=True, TEST_CSRF_PROTECTION=False)
        with app.app_context():
            db.ensure_auth_database()
            conn = db.get_db()
            conn.execute(
                "INSERT INTO user(username,password,is_admin,created_at,updated_at) "
                "VALUES(?,?,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                ("scan-user", generate_password_hash("scan-password")),
            )
            conn.commit()
        self.client = app.test_client()
        self.client.post("/auth/login", data={"username": "scan-user", "password": "scan-password"})
        with self.client.session_transaction() as session:
            session["_csrf_token"] = "m" * 40
            session["simpleoffice_language"] = "de"
        app.config["TEST_CSRF_PROTECTION"] = True
        self.url = "/documents/business/bookkeeping/finances/statements/scan-sample"

    def submit(self, data, *, page="1", csrf=True):
        return self.client.post(self.url, data={"sample": (io.BytesIO(data), "Muster.pdf"), "page": page},
                                headers={"X-CSRF-Token": "m" * 40} if csrf else {})

    def test_requires_login_and_csrf_protection(self):
        self.assertEqual(app.test_client().get(self.url).status_code, 302)
        with patch("app.finance_scan_sample.render_scan_sample") as sample:
            self.assertEqual(self.submit(b"%PDF-1.6", csrf=False).status_code, 403)
            sample.assert_not_called()

    def test_rejects_bad_type_limits_and_contention_early(self):
        with patch("app.finance_scan_sample.render_scan_sample") as sample:
            self.assertEqual(self.submit(b"scan.txt").status_code, 400)
            self.assertEqual(self.submit(b"%PDF-1.6", page="0").status_code, 400)
            with patch("app.finance_web._finance_controls", return_value=(8, 60)):
                self.assertEqual(self.submit(b"%PDF-content exceeds configured cap").status_code, 413)
            with SCAN_SAMPLE_SLOT:
                self.assertEqual(self.submit(b"%PDF-1.6").status_code, 503)
            sample.assert_not_called()

    def test_entire_multipart_limited_before_pdf_extractor(self):
        with patch("app.finance_scan_sample.SCAN_SAMPLE_LIMIT_BYTES", 128):
            with patch("app.finance_scan_sample.render_scan_sample") as sample:
                result = self.submit(b"%PDF-" + b"a" * (65 * 1024), csrf=False)
                self.assertEqual(result.status_code, 413)
                sample.assert_not_called()
        with patch("app.finance_scan_sample.render_scan_sample") as sample:
            response = self.client.post(self.url, data={
                "_csrf_token": "m" * 40, "sample": (io.BytesIO(b"%PDF-1.6"), "file.pdf"),
                **{f"extra{i}": "x" for i in range(7)},
            })
            self.assertEqual(response.status_code, 413)
            sample.assert_not_called()

    def test_valid_large_pdf_reaches_sample_handler(self):
        from reportlab.pdfgen import canvas

        stream = io.BytesIO()
        pdf = canvas.Canvas(stream, pageCompression=0)
        for page in range(3):
            for line in range(485):
                pdf.drawString(35, 100 + line % 600, "Synthetic bank statement sample " + str(line))
            pdf.showPage()
        pdf.save()
        payload = stream.getvalue()
        self.assertGreater(len(payload), 65_536)
        with patch("app.finance_scan_sample.render_scan_sample") as sample:
            sample.side_effect = ValueError("use real OCR in the dedicated test")
            self.assertEqual(self.submit(payload).status_code, 422)
            sample.assert_called_once_with(payload, 1, language="de")

    @unittest.skipUnless(shutil.which("pdftotext") and shutil.which("pdftoppm"), "local Poppler tools required")
    def test_real_sample_pdf_renders_regions_without_storing_or_booking(self):
        from reportlab.pdfgen import canvas

        stream = io.BytesIO()
        pdf = canvas.Canvas(stream)
        pdf.drawString(440, 780, "Seite 1 / 2")
        pdf.drawString(35, 715, "Konto K-001")
        pdf.drawString(35, 590, "03.11.2026")
        pdf.drawString(180, 590, "Testfirma")
        pdf.drawString(445, 590, "125,00")
        pdf.drawString(180, 575, "Referenz 17")
        pdf.save()
        page = self.client.get(self.url)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.headers["Cache-Control"], "no-store")
        before = sorted(path.relative_to(self.root) for path in self.root.rglob("*"))
        response = self.submit(stream.getvalue())
        body = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
        self.assertIn('data:image/png;base64,', body)
        self.assertIn("Seitenmarke", body)
        self.assertIn("Mehrzeilig", body)
        self.assertIn("data-scan-merge", body)
        self.assertIn("data-scan-line", body)
        self.assertIn("finance_scan_groups.js", body)
        self.assertNotIn("Testfirma", body)  # OCR text is not emitted into HTML.
        self.assertEqual(before, sorted(path.relative_to(self.root) for path in self.root.rglob("*")))
