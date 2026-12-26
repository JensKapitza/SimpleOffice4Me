"""Finance sample-only authorization, bounded upload and actual preview."""
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from werkzeug.security import generate_password_hash

from app import app, db
from app.finance_scan_sample import SCAN_SAMPLE_SLOT


class FinanceScanMatchedExcerptTests(unittest.TestCase):
    def test_only_selected_current_page_rows_with_bounded_excerpts(self):
        from types import SimpleNamespace
        from app.finance_scan_archived_web import _matched_text

        rows = [SimpleNamespace(page=1, text="ignored"), SimpleNamespace(page=2, text="different page")]
        rows.extend(SimpleNamespace(page=1, text="x" * 800) for _ in range(10))
        groups = [(SimpleNamespace(row_numbers=tuple(range(2, 13))), (0,))]
        result = _matched_text(rows, groups, 1)
        self.assertNotIn(1, result)
        self.assertNotIn(2, result)
        self.assertEqual(4_096, sum(len(value) for value, _ in result.values()))
        self.assertEqual(512, len(result[3][0]))
        self.assertTrue(all(shortened for _, shortened in result.values()))
        self.assertEqual(("", True), result[12])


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

    def test_live_camera_header_only_for_authorized_rendered_upload_preview(self):
        from app.document_store import DocumentStore
        from app.finance_scan_sample import ScanSample
        from tests.finance_scan_fixtures import sample_pdf
        from PIL import Image

        def check(response, status, camera):
            self.assertEqual(status, response.status_code)
            policy = response.headers["Permissions-Policy"]
            self.assertTrue(policy.startswith(f"camera={camera},"), policy)
            self.assertIn("microphone=()", policy)
            self.assertIn("display-capture=()", policy)

        check(app.test_client().get(self.url), 302, "()")
        check(self.client.get(self.url), 200, "(self)")
        check(self.submit(b"invalid"), 400, "()")
        with io.BytesIO() as data:
            Image.new("RGB", (20, 20), "white").save(data, format="JPEG")
            photo = data.getvalue()
        with patch("app.finance_scan_sample.render_scan_photo", return_value=ScanSample(1, "", 20, 20, (), ())):
            check(self.client.post(self.url, data={"photo": (io.BytesIO(photo), "synthetic.jpg")},
                                   headers={"X-CSRF-Token": "m" * 40}), 200, "(self)")
        saved = DocumentStore(self.root).import_upload(io.BytesIO(sample_pdf()), "synthetic.pdf", "scan-user")
        archive_url = f"{self.url}/from-document/{saved['document_id']}"
        check(self.client.get(archive_url), 200, "()")
        check(self.client.get("/documents/business/bookkeeping/finances"), 200, "()")
        with app.app_context():
            actor_id = db.get_db().execute("SELECT id FROM user WHERE username='scan-user'").fetchone()[0]
            db.get_db().execute("INSERT INTO user_permission(user_id, feature, enabled, updated_at) VALUES (?, 'contacts', 0, CURRENT_TIMESTAMP)", (actor_id,))
            db.get_db().commit()
        check(self.client.get(self.url), 403, "()")

    def test_camera_policy_remains_denied_when_session_changes_during_render(self):
        from app.finance_scan_upload_web import render_template
        with app.app_context():
            actor_id = db.get_db().execute("SELECT id FROM user WHERE username='scan-user'").fetchone()[0]

        def render_then_revoke(*args, **kwargs):
            result = render_template(*args, **kwargs)
            db.get_db().execute("UPDATE user SET auth_version=auth_version+1 WHERE id=?", (actor_id,))
            db.get_db().commit()
            return result

        with patch("app.finance_scan_upload_web.render_template", side_effect=render_then_revoke):
            response = self.client.get(self.url)
        self.assertEqual(403, response.status_code)
        self.assertIn("camera=()", response.headers["Permissions-Policy"])
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertNotIn(b"scan-camera-photo", response.data)

    def test_error_response_offers_fresh_live_camera_page_without_enabling_camera(self):
        from bs4 import BeautifulSoup

        for language in ("de", "en"):
            with self.subTest(language=language):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = language
                response = self.submit(b"not a PDF")
                self.assertEqual(400, response.status_code)
                self.assertIn("camera=()", response.headers["Permissions-Policy"])
                html = BeautifulSoup(response.data, "html.parser")
                self.assertIsNone(html.select_one("#scan-camera-live"))
                self.assertIsNotNone(html.select_one("#scan-camera-photo"))
                self.assertIsNotNone(html.select_one("#scan-camera-file"))
                retry = html.select_one("#scan-camera-retry")
                self.assertEqual(self.url + "?camera_retry=1#scan-camera-title", retry["href"])
                self.assertEqual("scan-camera-retry-hint", retry["aria-describedby"])
                self.assertEqual("Opens the preview. Start the camera there when ready." if language == "en" else "Öffnet die Vorschau. Die Kamera startest du erst dort.", html.select_one("#scan-camera-retry-hint").get_text(" ", strip=True))
                self.assertEqual("Return to live camera" if language == "en" else "Zur Live-Kamera zurück", retry.get_text(" ", strip=True))
                fresh = self.client.get(retry["href"])
                self.assertEqual(200, fresh.status_code)
                self.assertIn("camera=(self)", fresh.headers["Permissions-Policy"])
                fresh_html = BeautifulSoup(fresh.data, "html.parser")
                self.assertIsNotNone(fresh_html.select_one("#scan-camera-live"))
                self.assertEqual("-1", fresh_html.select_one("#scan-camera-title")["tabindex"])

    def test_repeated_error_retry_always_changes_the_navigation_url(self):
        from bs4 import BeautifulSoup

        for current, expected in (("1", "2"), ("2", "1")):
            with self.subTest(current=current):
                current_url = self.url + "?camera_retry=" + current
                response = self.client.post(current_url, data={"sample": (io.BytesIO(b"not a PDF"), "Muster.pdf"), "page": "1"},
                                            headers={"X-CSRF-Token": "m" * 40})
                self.assertEqual(400, response.status_code)
                self.assertIn("camera=()", response.headers["Permissions-Policy"])
                link = BeautifulSoup(response.data, "html.parser").select_one("#scan-camera-retry")
                self.assertEqual(self.url + "?camera_retry=" + expected + "#scan-camera-title", link["href"])
                self.assertNotEqual(current_url, link["href"].split("#", 1)[0])
                fresh = self.client.get(link["href"])
                self.assertEqual(200, fresh.status_code)
                self.assertIn("camera=(self)", fresh.headers["Permissions-Policy"])

    def test_error_return_remains_read_only_and_respects_revocation(self):
        from app.finance_scan_sample import ScanPreviewError
        from bs4 import BeautifulSoup

        for code, status in (("photo_large", 413), ("unreadable", 422), ("busy", 503)):
            with self.subTest(code=code):
                with patch("app.finance_scan_upload_web.render_uploaded_scan_sample",
                           side_effect=ScanPreviewError(code, status)) as reader:
                    response = self.submit(b"%PDF-1.6")
                    reader.assert_called_once()
                self.assertEqual(status, response.status_code)
                self.assertIn("camera=()", response.headers["Permissions-Policy"])
                html = BeautifulSoup(response.data, "html.parser")
                self.assertIsNone(html.select_one("#scan-camera-live"))
                retry = html.select_one("#scan-camera-retry")
                self.assertEqual(self.url + "?camera_retry=1#scan-camera-title", retry["href"])
                fresh = self.client.get(retry["href"])
                self.assertEqual(200, fresh.status_code)
                self.assertIn("camera=(self)", fresh.headers["Permissions-Policy"])
                self.assertNotIn("public", fresh.headers["Cache-Control"])

        with app.app_context():
            actor_id = db.get_db().execute("SELECT id FROM user WHERE username='scan-user'").fetchone()[0]
            db.get_db().execute("INSERT INTO user_permission(user_id, feature, enabled, updated_at) VALUES (?, 'contacts', 0, CURRENT_TIMESTAMP)", (actor_id,))
            db.get_db().commit()
        revoked = self.client.get(self.url + "?camera_retry=1#scan-camera-title")
        self.assertEqual(403, revoked.status_code)
        self.assertIn("camera=()", revoked.headers["Permissions-Policy"])
        self.assertNotIn(b"scan-camera-live", revoked.data)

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

    def test_single_jpeg_uses_private_photo_preview_without_booking_or_storage(self):
        from PIL import Image
        from app.finance_scan_sample import ScanSample

        stream = io.BytesIO()
        Image.new("RGB", (240, 160), "white").save(stream, format="JPEG")
        contents = stream.getvalue()
        headers = {"X-CSRF-Token": "m" * 40}

        def submit(payload, **extra):
            return self.client.post(self.url, data={"photo": (io.BytesIO(payload), "sample.jpg"), **extra},
                                    headers=headers)

        response = self.client.get(self.url)
        self.assertIn(b'id="scan-camera-open"', response.data)
        self.assertIn(b'capture="environment"', response.data)
        with patch("app.finance_scan_sample.render_scan_photo") as reader:
            reader.return_value = ScanSample(1, "", 240, 160, (), ())
            self.assertEqual(submit(contents, page="2").status_code, 400)
            self.assertEqual(submit(b"%PDF- fake photo").status_code, 400)
            self.assertEqual(submit(contents, sample=(io.BytesIO(b"%PDF- fake"), "file.pdf")).status_code, 400)
            reader.assert_not_called()
            result = submit(contents)
            reader.assert_called_once_with(contents, language="de")
            self.assertEqual(result.status_code, 200)
            cache_directives = {
                field.strip().split("=", 1)[0].lower()
                for field in result.headers["Cache-Control"].split(",")
            }
            self.assertIn("no-store", cache_directives)
            self.assertNotIn("public", cache_directives)
            self.assertIn("Quelle: Foto".encode(), result.data)
        self.assertFalse(any(self.root.rglob("sample.jpg")))
        self.assertFalse(any(self.root.rglob("photo-work.pdf")))
        with patch("app.finance_web._finance_controls", return_value=(32, 60)):
            too_many_bytes = submit(contents)
        with patch("app.finance_scan_sample.SCAN_PHOTO_MAX_PIXELS", 10_000):
            too_many_pixels = submit(contents)
        for response in (too_many_bytes, too_many_pixels):
            self.assertEqual(response.status_code, 413)
            self.assertIn("kleinerer Auflösung".encode(), response.data)
            cache_directives = {
                field.strip().split("=", 1)[0].lower()
                for field in response.headers["Cache-Control"].split(",")
            }
            self.assertIn("no-store", cache_directives)
            self.assertNotIn("public", cache_directives)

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

    def test_owner_can_save_versioned_internal_intake_template(self):
        from app.finance_scan_profiles import FolderScanProfiles

        endpoint = self.url.replace("scan-sample", "scan-profile")
        raw = json.dumps({"version": 1, "regions": [{"kind": "folio", "bounds": [.71, .03, .90, .10]}]})
        client_header = {"X-CSRF-Token": "m" * 40}
        first = self.client.post(endpoint, data={"new_folder": "Kontoauszüge Nord", "layout": raw,
                                                 "expected_version": "0"}, headers=client_header)
        self.assertEqual(first.status_code, 303)
        page = self.client.get(self.url)
        self.assertIn("Kontoauszüge Nord · v1", page.get_data(as_text=True))
        with app.app_context():
            actor_id = db.get_db().execute("SELECT id FROM user WHERE username=?", ("scan-user",)).fetchone()[0]
        scope = f"user:{actor_id}"
        profiles = FolderScanProfiles(self.root)
        folder, = profiles.targets(scope)
        safe_data = {"folder_id": folder.folder_id, "layout": raw, "expected_version": "1"}
        self.assertEqual(self.client.post(endpoint, data=safe_data, headers=client_header).status_code, 303)
        self.assertEqual(profiles.read(scope, folder.folder_id, folder.folder_id).version, 1)
        safe_data["layout"] = raw.replace(".71", ".72")
        self.assertEqual(self.client.post(endpoint, data=safe_data, headers=client_header).status_code, 303)
        self.assertEqual(profiles.read(scope, folder.folder_id, folder.folder_id).version, 2)
        self.assertEqual(profiles.read(scope, folder.folder_id, folder.folder_id, version=1).layout["regions"][0]["bounds"][0], .71)
        self.assertEqual(self.client.post(endpoint, data=safe_data, headers=client_header).status_code, 409)
        self.assertEqual(self.client.post(endpoint, data=safe_data).status_code, 403)

    def test_profile_owner_identity_survives_rename_but_other_user_is_denied(self):
        from app.finance_scan_profiles import FolderScanProfiles

        endpoint = self.url.replace("scan-sample", "scan-profile")
        raw = json.dumps({"version": 1, "regions": [{"kind": "folio", "bounds": [.71, .03, .90, .10]}]})
        headers = {"X-CSRF-Token": "m" * 40}
        self.assertEqual(self.client.post(endpoint, data={"new_folder": "Konto A", "layout": raw},
                                          headers=headers).status_code, 303)
        with app.app_context():
            dbc = db.get_db()
            actor_id = dbc.execute("SELECT id FROM user WHERE username='scan-user'").fetchone()[0]
            dbc.execute("UPDATE user SET username=? WHERE id=?", ("renamed-user", actor_id))
            dbc.execute("INSERT INTO user(username,password,is_admin,created_at,updated_at) VALUES(?,?,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                        ("scan-user", generate_password_hash("other-password")))
            dbc.commit()
        self.assertIn("Konto A", self.client.get(self.url).get_data(as_text=True))
        target, = FolderScanProfiles(self.root).targets(f"user:{actor_id}")
        other = app.test_client()
        app.config["TEST_CSRF_PROTECTION"] = False
        try:
            other.post("/auth/login", data={"username": "scan-user", "password": "other-password"})
            with other.session_transaction() as session:
                session["_csrf_token"] = "m" * 40
        finally:
            app.config["TEST_CSRF_PROTECTION"] = True
        self.assertNotIn("Konto A", other.get(self.url).get_data(as_text=True))
        self.assertEqual(other.post(endpoint, data={"folder_id": target.folder_id, "expected_version": "1",
                                                   "layout": raw}, headers=headers).status_code, 404)

    def test_sample_profile_rejects_unregistered_id_and_disk_path(self):
        endpoint = self.url.replace("scan-sample", "scan-profile")
        raw = json.dumps({"version": 1, "regions": [{"kind": "folio", "bounds": [.71, .03, .90, .10]}]})
        headers = {"X-CSRF-Token": "m" * 40}
        self.assertEqual(self.client.post(endpoint, data={"folder_id": "b" * 32, "layout": raw},
                                          headers=headers).status_code, 404)
        self.assertEqual(self.client.post(endpoint, data={"new_folder": "/private/source", "layout": raw},
                                          headers=headers).status_code, 400)
        self.assertEqual(self.client.post(endpoint, data={"new_folder": "Test", "layout": raw.replace('"folio"', '"raw_value"')},
                                          headers=headers).status_code, 400)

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

    @unittest.skipUnless(shutil.which("pdftotext") and shutil.which("pdftoppm"), "local PDF tools required")
    def test_compare_new_page_only_and_leave_template_unchanged(self):
        from app.finance_scan_profiles import FolderScanProfiles
        from app.finance_scan_sample import render_scan_sample
        from tests.finance_scan_fixtures import sample_pdf

        with app.app_context():
            actor_id = db.get_db().execute("SELECT id FROM user WHERE username=?", ("scan-user",)).fetchone()[0]
        scope = f"user:{actor_id}"
        profiles = FolderScanProfiles(self.root)
        target = profiles.create_target(scope, "Fiktiver Eingang")
        first = next(g for g in render_scan_sample(sample_pdf(), 1, language="de").regions
                     if g.kind == "booking_group")
        layout = {"version": 1, "groups": [{"kind": "booking_group", "bounds": list(first.bounds),
                                            "lines": [list(r) for r in first.line_bounds]}]}
        reference = profiles.save(scope, target.folder_id, target.folder_id, layout, expected_version=0)
        headers = {"X-CSRF-Token": "m" * 40}
        response = self.client.post(self.url, data={"sample": (io.BytesIO(sample_pdf(shift=36)), "new.pdf"),
                                                    "page": "1", "compare_folder": f"{target.folder_id}:{reference.version}:{reference.digest}"}, headers=headers)
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("Fiktiver Eingang · v1", page)
        self.assertRegex(page, r"(?:Erkannte Zeilen|Detected rows) 4, 5")
        self.assertEqual(profiles.read(scope, target.folder_id, target.folder_id), reference)
        other_scope = f"user:{actor_id + 1}"
        foreign = profiles.create_target(other_scope, "Fremder Musterordner")
        foreign_revision = profiles.save(other_scope, foreign.folder_id, foreign.folder_id, layout, expected_version=0)
        with patch("app.finance_scan_sample.render_scan_sample") as reader:
            denied = self.client.post(self.url, data={"sample": (io.BytesIO(b"%PDF-1.6"), "x.pdf"),
                                                      "page": "1", "compare_folder": f"{foreign.folder_id}:{foreign_revision.version}:{foreign_revision.digest}"}, headers=headers)
            self.assertEqual(denied.status_code, 404)
            self.assertNotIn("Fremder Musterordner", denied.get_data(as_text=True))
            reader.assert_not_called()

    @unittest.skipUnless(shutil.which("pdftotext") and shutil.which("pdftoppm"), "local PDF tools required")
    def test_upload_profile_selection_is_bound_and_stale_preview_discarded(self):
        from bs4 import BeautifulSoup
        from app.finance_scan_profiles import FolderScanProfiles
        from app.finance_scan_sample import render_scan_sample
        from tests.finance_scan_fixtures import sample_pdf

        with app.app_context():
            actor_id = db.get_db().execute("SELECT id FROM user WHERE username='scan-user'").fetchone()[0]
        scope = f"user:{actor_id}"
        profiles = FolderScanProfiles(self.root)
        target = profiles.create_target(scope, "Fiktiver Eingang")
        first = next(group for group in render_scan_sample(sample_pdf(), 1, language="de").regions
                     if group.kind == "booking_group")
        layout = {"version": 1, "groups": [{"kind": "booking_group", "bounds": list(first.bounds),
                                            "lines": [list(line) for line in first.line_bounds]}]}
        rev = profiles.save(scope, target.folder_id, target.folder_id, layout, expected_version=0)
        key = f"{target.folder_id}:{rev.version}:{rev.digest}"
        headers = {"X-CSRF-Token": "m" * 40}

        def submit(selection):
            return self.client.post(self.url, data={"sample": (io.BytesIO(sample_pdf()), "fixture.pdf"),
                                                    "page": "1", "compare_folder": selection}, headers=headers)

        response = self.client.get(self.url)
        self.assertIn(key, response.get_data(as_text=True))
        response = submit(key)
        self.assertEqual(200, response.status_code)
        self.assertEqual(key, BeautifulSoup(response.data, "html.parser")
                         .select_one("#scan-compare-folder option[selected]")["value"])
        newer = profiles.save(scope, target.folder_id, target.folder_id, {
            **layout, "regions": [{"kind": "folio", "bounds": [.02, .02, .2, .15]}],
        }, expected_version=1)
        new_key = f"{target.folder_id}:{newer.version}:{newer.digest}"
        with patch("app.finance_scan_sample.render_scan_sample") as reader:
            for selection, status in ((key, 409), (target.folder_id, 400),
                                      (f"{target.folder_id}:2:" + "0" * 64, 409)):
                with self.subTest(selection=selection):
                    stale = submit(selection)
                    self.assertEqual(status, stale.status_code)
                    self.assertNotIn(b"data:image/png", stale.data)
                    self.assertEqual("no-store", stale.headers["Cache-Control"])
            reader.assert_not_called()

        def during_preview(payload, page, *, language):
            sample = render_scan_sample(payload, page, language=language)
            profiles.save(scope, target.folder_id, target.folder_id, layout, expected_version=2)
            return sample

        with patch("app.finance_scan_sample.render_scan_sample", side_effect=during_preview):
            stale = submit(new_key)
        self.assertEqual(409, stale.status_code)
        self.assertNotIn(b"data:image/png", stale.data)
        self.assertIsNone(BeautifulSoup(stale.data, "html.parser")
                          .select_one("#scan-compare-folder option[selected]"))
        self.assertEqual(3, profiles.read(scope, target.folder_id, target.folder_id).version)

    @unittest.skipUnless(shutil.which("pdftotext") and shutil.which("pdftoppm"), "local PDF tools required")
    def test_upload_profile_rechecks_at_render_and_rejects_repeated_token(self):
        from bs4 import BeautifulSoup
        from werkzeug.datastructures import MultiDict
        from app.finance_scan_profiles import FolderScanProfiles
        from app.finance_scan_sample import render_scan_sample
        from tests.finance_scan_fixtures import sample_pdf

        with app.app_context():
            actor_id = db.get_db().execute("SELECT id FROM user WHERE username='scan-user'").fetchone()[0]
        scope = f"user:{actor_id}"
        profiles = FolderScanProfiles(self.root)
        target = profiles.create_target(scope, "Fiktiver Eingang")
        first = next(group for group in render_scan_sample(sample_pdf(), 1, language="de").regions
                     if group.kind == "booking_group")
        layout = {"version": 1, "groups": [{"kind": "booking_group", "bounds": list(first.bounds),
                                            "lines": [list(line) for line in first.line_bounds]}]}
        rev = profiles.save(scope, target.folder_id, target.folder_id, layout, expected_version=0)
        token = f"{target.folder_id}:{rev.version}:{rev.digest}"
        headers = {"X-CSRF-Token": "m" * 40}
        with patch("app.finance_scan_sample.render_scan_sample") as extract:
            response = self.client.post(self.url, data=MultiDict([
                ("sample", (io.BytesIO(sample_pdf()), "fixture.pdf")), ("page", "1"),
                ("compare_folder", token), ("compare_folder", token),
            ]), headers=headers)
            self.assertEqual(400, response.status_code)
            extract.assert_not_called()

        original_read = FolderScanProfiles.read
        reads = 0

        def change_before_render(store, owner, folder_id, profile_id, **kwargs):
            nonlocal reads
            reads += 1
            if reads == 3:
                profiles.save(scope, target.folder_id, target.folder_id, {
                    **layout, "regions": [{"kind": "folio", "bounds": [.02, .02, .2, .15]}],
                }, expected_version=1)
            return original_read(store, owner, folder_id, profile_id, **kwargs)

        with patch.object(FolderScanProfiles, "read", change_before_render):
            with self.client.session_transaction() as state:
                state["simpleoffice_language"] = "en"
            response = self.client.post(self.url, data={"sample": (io.BytesIO(sample_pdf()), "fixture.pdf"),
                                                        "page": "1", "compare_folder": token}, headers=headers)
        self.assertEqual(3, reads)
        self.assertEqual(409, response.status_code)
        self.assertEqual("no-store", response.headers["Cache-Control"])
        self.assertNotIn(b"data:image/png", response.data)
        page = BeautifulSoup(response.data, "html.parser")
        self.assertIsNone(page.select_one("#scan-compare-folder option[selected]"))
        self.assertIn("The folder template changed", page.select_one("[role=alert]").get_text())
        self.assertIn("Fiktiver Eingang · v2", page.select_one("#scan-compare-folder").get_text(" ", strip=True))
        self.assertEqual(2, profiles.read(scope, target.folder_id, target.folder_id).version)
        with self.client.session_transaction() as state:
            state["simpleoffice_language"] = "de"
        response = self.client.post(self.url, data={"sample": (io.BytesIO(sample_pdf()), "fixture.pdf"),
                                                    "page": "1", "compare_folder": token}, headers=headers)
        self.assertEqual(409, response.status_code)
        self.assertIn("Die Ordnervorlage wurde geändert", response.get_data(as_text=True))

    @unittest.skipUnless(shutil.which("pdftotext") and shutil.which("pdftoppm"), "local PDF tools required")
    def test_uploaded_preview_rechecks_finance_access_without_archive_access(self):
        from app.finance_scan_sample import render_scan_sample
        from tests.finance_scan_fixtures import sample_pdf

        with app.app_context():
            actor_id = db.get_db().execute("SELECT id FROM user WHERE username='scan-user'").fetchone()[0]
            db.get_db().execute("INSERT INTO user_permission(user_id, feature, enabled, updated_at) VALUES (?, 'documents', 0, CURRENT_TIMESTAMP)", (actor_id,))
            db.get_db().commit()
        self.assertEqual(200, self.submit(sample_pdf()).status_code)

        def during_preview(payload, page, *, language):
            sample = render_scan_sample(payload, page, language=language)
            db.get_db().execute("INSERT INTO user_permission(user_id, feature, enabled, updated_at) VALUES (?, 'contacts', 0, CURRENT_TIMESTAMP)", (actor_id,))
            db.get_db().commit()
            return sample

        with patch("app.finance_scan_sample.render_scan_sample", side_effect=during_preview):
            response = self.submit(sample_pdf())
        self.assertEqual(403, response.status_code)
        self.assertNotIn(b"data:image/png", response.data)

    @unittest.skipUnless(shutil.which("pdftotext") and shutil.which("pdftoppm"), "local PDF tools required")
    def test_upload_preview_rechecks_session_after_processing_and_on_error(self):
        from app.finance_scan_profiles import FolderScanProfiles
        from app.finance_scan_sample import render_scan_sample, ScanPreviewError
        from tests.finance_scan_fixtures import sample_pdf

        with app.app_context():
            actor_id = db.get_db().execute("SELECT id FROM user WHERE username='scan-user'").fetchone()[0]
        scope = f"user:{actor_id}"
        profiles = FolderScanProfiles(self.root)
        target = profiles.create_target(scope, "Fiktiver Eingang")
        first = next(group for group in render_scan_sample(sample_pdf(), 1, language="de").regions
                     if group.kind == "booking_group")
        layout = {"version": 1, "groups": [{"kind": "booking_group", "bounds": list(first.bounds),
                                            "lines": [list(line) for line in first.line_bounds]}]}
        profiles.save(scope, target.folder_id, target.folder_id, layout, expected_version=0)

        def renew_session():
            with app.app_context():
                version = db.get_db().execute("SELECT auth_version FROM user WHERE id=?", (actor_id,)).fetchone()[0]
            with self.client.session_transaction() as state:
                state["user_id"] = actor_id
                state["auth_version"] = version

        for failure, language in ((False, "de"), (True, "en")):
            with self.subTest(failure=failure, language=language):
                renew_session()
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = language

                def during_preview(payload, page, *, language):
                    db.get_db().execute("UPDATE user SET auth_version=auth_version+1 WHERE id=?", (actor_id,))
                    db.get_db().commit()
                    if failure:
                        raise ScanPreviewError("unreadable", 422)
                    return render_scan_sample(payload, page, language=language)

                with patch("app.finance_scan_sample.render_scan_sample", side_effect=during_preview):
                    response = self.submit(sample_pdf())
                self.assertEqual(403, response.status_code)
                self.assertEqual("no-store", response.headers["Cache-Control"])
                self.assertNotIn(b"data:image/png", response.data)
                self.assertNotIn(b"Fiktiver Eingang", response.data)

        renew_session()
        original_read = FolderScanProfiles.read

        def revoke_while_listing(store, owner, folder_id, profile_id, **kwargs):
            result = original_read(store, owner, folder_id, profile_id, **kwargs)
            db.get_db().execute("UPDATE user SET auth_version=auth_version+1 WHERE id=?", (actor_id,))
            db.get_db().commit()
            return result

        with patch.object(FolderScanProfiles, "read", revoke_while_listing):
            response = self.client.get(self.url)
        self.assertEqual(403, response.status_code)
        self.assertEqual("no-store", response.headers["Cache-Control"])
        self.assertNotIn(b"Fiktiver Eingang", response.data)

    @unittest.skipUnless(shutil.which("pdftotext") and shutil.which("pdftoppm"), "local PDF tools required")
    def test_archived_preview_rechecks_actor_document_and_acl_around_render(self):
        from flask import render_template
        from app.document_store import DocumentStore
        from app.finance_scan_archived_web import _transfer_document, render_archived_statement_sample
        from app.virtual_filesystem import VirtualFileSystem
        from tests.finance_scan_fixtures import sample_pdf

        store = DocumentStore(self.root)
        doc = store.import_upload(io.BytesIO(sample_pdf()), "Archive-private-fixture.pdf", "scan-user")
        url = f"{self.url}/from-document/{doc['document_id']}"
        headers = {"X-CSRF-Token": "m" * 40}
        with app.app_context():
            actor_id, auth_version = db.get_db().execute(
                "SELECT id,auth_version FROM user WHERE username='scan-user'",
            ).fetchone()
        original_allows = VirtualFileSystem.allows
        for phase in ("get-render", "post-sample", "post-render"):
            for change in ("documents", "contacts", "auth_version", "acl", "revision"):
                with self.subTest(phase=phase, change=change):
                    changed = []

                    def mutate():
                        changed.append(True)
                        conn = db.get_db()
                        if change in ("documents", "contacts"):
                            conn.execute(
                                "INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES (?,?,0,CURRENT_TIMESTAMP)",
                                (actor_id, change),
                            )
                        elif change == "auth_version":
                            conn.execute("UPDATE user SET auth_version=auth_version+1 WHERE id=?", (actor_id,))
                        conn.commit()

                    def render_then_change(template, **context):
                        body = render_template(template, **context)
                        if template == "finance/scan_sample.html" and phase.endswith("render"):
                            mutate()
                        return body

                    def sample_then_change(*args, **kwargs):
                        sample = render_archived_statement_sample(*args, **kwargs)
                        if phase == "post-sample":
                            mutate()
                        return sample

                    def transfer_current(document_id):
                        record, stored = _transfer_document(document_id)
                        if changed and change == "revision":
                            return {**record, "sha256": "0" * 64}, stored
                        return record, stored

                    def allows_current(vfs, actor, path, required="read"):
                        if changed and change == "acl" and actor == "scan-user" and required == "read":
                            return False
                        return original_allows(vfs, actor, path, required)

                    try:
                        with patch("app.finance_scan_archived_web.render_template", side_effect=render_then_change), \
                             patch("app.finance_scan_archived_web.render_archived_statement_sample", side_effect=sample_then_change), \
                             patch("app.finance_scan_archived_web._transfer_document", side_effect=transfer_current), \
                             patch.object(VirtualFileSystem, "allows", autospec=True, side_effect=allows_current):
                            response = (self.client.get(url) if phase == "get-render" else
                                        self.client.post(url, data={"page": "1", "source_sha256": doc["sha256"],
                                                                    "_csrf_token": "m" * 40}, headers=headers))
                        self.assertEqual([True], changed)
                        self.assertEqual(404 if change == "acl" else 409 if change == "revision" else 403,
                                         response.status_code)
                        self.assertEqual("no-store", response.headers["Cache-Control"])
                        self.assertEqual("no-referrer", response.headers["Referrer-Policy"])
                        self.assertIn("camera=()", response.headers["Permissions-Policy"])
                        for value in (b"Archive-private-fixture", doc["sha256"].encode(), b"data:image/png", b"scan-camera-live"):
                            self.assertNotIn(value, response.data)
                    finally:
                        with app.app_context():
                            conn = db.get_db()
                            conn.execute("DELETE FROM user_permission WHERE user_id=?", (actor_id,))
                            conn.execute("UPDATE user SET auth_version=? WHERE id=?", (auth_version, actor_id))
                            conn.commit()
                        with self.client.session_transaction() as state:
                            state["user_id"] = actor_id
                            state["auth_version"] = auth_version
        self.assertEqual(doc["sha256"], store.get_document(doc["document_id"])["sha256"])

    def test_existing_pdf_opens_read_only_without_reupload_or_changed_revision(self):
        import shutil
        from app.document_store import DocumentStore
        from reportlab.pdfgen import canvas

        if not (shutil.which("pdftotext") and shutil.which("pdftoppm")):
            self.skipTest("local Poppler is required")
        stream = io.BytesIO()
        pdf = canvas.Canvas(stream, pagesize=(600, 800))
        pdf.drawString(40, 750, "Seite 1 / 1")
        pdf.drawString(40, 550, "02.11.2026")
        pdf.drawString(200, 550, "Synthetic booking")
        pdf.drawString(480, 550, "+125,00")
        pdf.save()
        store = DocumentStore(self.root)
        saved = store.import_upload(io.BytesIO(stream.getvalue()), "synthetic.pdf", "scan-user")
        doc = saved["document_id"]
        url = f"{self.url}/from-document/{doc}"
        headers = {"X-CSRF-Token": "m" * 40}
        linked = self.client.get(f"/documents/{doc}")
        self.assertIn(b"Als Kontoauszug pr", linked.data)
        self.assertIn(url.encode(), linked.data)
        with patch("app.finance_scan_archived_web.render_archived_statement_sample") as render:
            self.assertEqual(302, app.test_client().get(url).status_code)
            self.assertEqual(403, self.client.post(url, data={"page": "1"}).status_code)
            get = self.client.get(url)
            self.assertEqual(200, get.status_code)
            self.assertIn(b"Gespeichertes PDF", get.data)
            self.assertNotIn(b'type="file"', get.data)
            self.assertIn(b"no-store", get.headers["Cache-Control"].encode())
            stale = self.client.post(url, data={"page": "1", "_csrf_token": "m" * 40,
                                                "source_sha256": "0" * 64}, headers=headers)
            self.assertEqual(409, stale.status_code)
            render.assert_not_called()
        result = self.client.post(url, data={"page": "1", "_csrf_token": "m" * 40,
                                             "source_sha256": saved["sha256"]}, headers=headers)
        self.assertEqual(200, result.status_code)
        self.assertIn(b"data:image/png;base64,", result.data)
        self.assertIn(b"Buchungstabelle", result.data)
        self.assertEqual(saved["sha256"], store.get_document(doc)["sha256"])
        with app.app_context():
            con = db.get_db()
            con.execute(
                "INSERT INTO user_permission(user_id,feature,enabled,updated_at) "
                "SELECT id,'documents',0,CURRENT_TIMESTAMP FROM user WHERE username='scan-user'",
            )
            con.commit()
        self.assertEqual(403, self.client.get(url).status_code)

        # A regular administrator can revoke a capability while local OCR is running.
        # The result must never survive that second authorization boundary.
        with app.app_context():
            con = db.get_db()
            con.execute(
                "DELETE FROM user_permission WHERE feature='documents' "
                "AND user_id=(SELECT id FROM user WHERE username='scan-user')",
            )
            con.commit()

        def during_preview(*args, **kwargs):
            con = db.get_db()
            con.execute(
                "INSERT INTO user_permission(user_id,feature,enabled,updated_at) "
                "SELECT id,'contacts',0,CURRENT_TIMESTAMP FROM user WHERE username='scan-user'",
            )
            con.commit()
            return object()

        with patch("app.finance_scan_archived_web.render_archived_statement_sample", side_effect=during_preview):
            revoked = self.client.post(url, data={"page": "1", "_csrf_token": "m" * 40,
                                                  "source_sha256": saved["sha256"]}, headers=headers)
        self.assertEqual(403, revoked.status_code)
        self.assertNotIn(b"synthetic.pdf", revoked.data)
        self.assertNotIn(b"data:image/png", revoked.data)

    @unittest.skipUnless(shutil.which("pdftotext") and shutil.which("pdftoppm"), "local PDF tools required")
    def test_archived_statement_compares_only_the_displayed_owned_template_revision(self):
        from bs4 import BeautifulSoup
        from app.document_store import DocumentStore
        from app.finance_scan_profiles import FolderScanProfiles
        from app.finance_scan_sample import render_scan_sample
        from tests.finance_scan_fixtures import sample_pdf

        with app.app_context():
            actor_id = db.get_db().execute("SELECT id FROM user WHERE username='scan-user'").fetchone()[0]
        scope = f"user:{actor_id}"
        profiles = FolderScanProfiles(self.root)
        target = profiles.create_target(scope, "Fiktiver Eingang")
        first = next(group for group in render_scan_sample(sample_pdf(), 1, language="de").regions
                     if group.kind == "booking_group")
        layout = {"version": 1, "groups": [{"kind": "booking_group", "bounds": list(first.bounds),
                                            "lines": [list(line) for line in first.line_bounds]}]}
        reference = profiles.save(scope, target.folder_id, target.folder_id, layout, expected_version=0)
        key = f"{target.folder_id}:{reference.version}:{reference.digest}"
        store = DocumentStore(self.root)
        saved = store.import_upload(io.BytesIO(sample_pdf(shift=36, pages=2)), "archiv-auszug.pdf", "scan-user")
        url = f"{self.url}/from-document/{saved['document_id']}"
        headers = {"X-CSRF-Token": "m" * 40}
        data = {"page": "1", "_csrf_token": "m" * 40,
                "source_sha256": saved["sha256"], "archive_profile": key}
        self.assertIn(key, self.client.get(url).get_data(as_text=True))
        response = self.client.post(url, data=data, headers=headers)
        self.assertEqual(200, response.status_code)
        self.assertIn("Fiktiver Eingang · v1", response.get_data(as_text=True))
        self.assertIn("Erkannte Zeilen 4, 5", response.get_data(as_text=True))
        first_page = BeautifulSoup(response.data, "html.parser")
        selected = first_page.select_one("#scan-archive-profile option[selected]")
        self.assertIsNotNone(selected)
        self.assertEqual(key, selected["value"])
        self.assertIn("Fiktiver Eingang · v1", first_page.select_one("#scan-template-comparison").get_text())
        row_text = [row.get_text(" ", strip=True)
                    for row in first_page.select("[data-archive-matched-lines] tbody tr")]
        self.assertEqual(2, len(row_text))
        self.assertIn("PDF-Text 1 / 4", row_text[0])
        self.assertIn("Sensitive-looking synthetic text", row_text[0])
        self.assertIn("PDF-Text 1 / 5", row_text[1])
        self.assertIn("Continuation of synthetic entry", row_text[1])
        self.assertNotIn("Inserted transaction", " ".join(row_text))
        self.assertNotIn("Sensitive-looking synthetic text", repr(reference.layout))

        second_fixture = store.import_upload(io.BytesIO(sample_pdf(shift=36, two_groups=True)),
                                             "zwei-gruppen.pdf", "scan-user")
        response = self.client.post(f"{self.url}/from-document/{second_fixture['document_id']}",
                                    data={**data, "source_sha256": second_fixture["sha256"]}, headers=headers)
        self.assertEqual(200, response.status_code)
        page = BeautifulSoup(response.data, "html.parser")
        summaries = [" ".join(part.get_text().split())
                     for part in page.select("[data-scan-template-comparison] details summary")]
        self.assertEqual(["Erkannte Zeilen auf Seite 1: 4, 5", "Erkannte Zeilen auf Seite 1: 6, 7"], summaries)
        tables = [part.get_text(" ", strip=True) for part in page.select("[data-archive-matched-lines]")]
        self.assertEqual(2, len(tables))
        self.assertIn("Continuation of synthetic entry", tables[0])
        self.assertNotIn("Continuation of second synthetic entry", tables[0])
        self.assertIn("Continuation of second synthetic entry", tables[1])

        next_response = self.client.post(url, data={**data, "archive_profile": selected["value"], "page": "2"},
                                        headers=headers)
        self.assertEqual(200, next_response.status_code)
        second_page = BeautifulSoup(next_response.data, "html.parser")
        self.assertEqual(key, second_page.select_one("#scan-archive-profile option[selected]")["value"])
        self.assertEqual("2", second_page.select_one("#scan-page")["value"])
        self.assertIn("Physische Seite 2", second_page.select_one("[data-scan-template-comparison]").get_text())
        self.assertEqual(reference, profiles.read(scope, target.folder_id, target.folder_id))
        other = f"user:{actor_id + 1}"
        foreign = profiles.create_target(other, "Fremder Musterordner")
        foreign_revision = profiles.save(other, foreign.folder_id, foreign.folder_id, layout, expected_version=0)
        foreign_key = f"{foreign.folder_id}:{foreign_revision.version}:{foreign_revision.digest}"
        with patch("app.finance_scan_archived_web.render_archived_statement_sample") as render:
            denied = self.client.post(url, data={**data, "archive_profile": foreign_key}, headers=headers)
            self.assertEqual(404, denied.status_code)
            self.assertNotIn("Fremder Musterordner", denied.get_data(as_text=True))
            revised = profiles.save(scope, target.folder_id, target.folder_id, {
                **layout, "regions": [{"kind": "folio", "bounds": [.02, .02, .2, .15]}],
            }, expected_version=1)
            self.assertEqual(2, revised.version)
            stale = self.client.post(url, data=data, headers=headers)
            self.assertEqual(409, stale.status_code)
            self.assertNotIn("data:image/png", stale.get_data(as_text=True))
            self.assertNotIn(b"Sensitive-looking synthetic text", stale.data)
            self.assertIsNone(BeautifulSoup(stale.data, "html.parser").select_one(
                "#scan-archive-profile option[selected]"))
            render.assert_not_called()
        self.assertEqual(saved["sha256"], store.get_document(saved["document_id"])["sha256"])
