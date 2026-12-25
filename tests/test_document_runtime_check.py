"""Real Flask component diagnosis; local synthetic CLI binaries, no installs."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch

from bs4 import BeautifulSoup
from app import app, optional_local_setup, optional_ocr_runtime
from app.db import get_db
from app.password_security import hash_password
from app import document_runtime_check as check
from tests.http_api_fixture import PublicHttpTestCase

SETUP = "/setup/optional"
PROBE = SETUP + "/document-check"


class DocumentRuntimeCheckTests(PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        self.private_root = Path(app.config["DOCUMENT_ROOT"]).parent
        self.commands = {}
        original_which = shutil.which
        self.real_which = original_which
        self.guards = [
            patch.object(check.shutil, "which", side_effect=lambda command, *args, **kw:
                         self.commands.get(command) if command in {"tesseract", "pdftoppm"}
                         else original_which(command, *args, **kw)),
            patch.object(optional_ocr_runtime, "host_available", return_value=True),
            patch.object(optional_ocr_runtime, "ready", return_value=False),
            patch.object(optional_local_setup._WORKERS, "submit", side_effect=AssertionError("no install")),
        ]
        for guard in self.guards:
            guard.start()
            self.addCleanup(guard.stop)

    def set_language(self, language):
        with self.client.session_transaction() as state:
            state["simpleoffice_language"] = language

    def parse(self, response):
        self.assertEqual(200, response.status_code)
        self.assertEqual("private, no-store", response.headers["Cache-Control"])
        return BeautifulSoup(response.data, "html.parser")

    def statuses(self, page):
        return {row["data-document-check"]: row["data-state"]
                for row in page.select("#document-runtime-check [data-document-check]")}

    def command(self, name, text):
        path = self.private_root / name
        path.write_text("#!/bin/sh\n" + text + "\n", encoding="utf-8")
        path.chmod(0o700)
        self.commands[name] = str(path)

    def post(self):
        return self.parse(self.client.post(PROBE, data={
            "_csrf_token": self._csrf_headers(self.client, SETUP)["X-CSRF-Token"],
        }))

    def test_read_only_first_run_link_and_independent_detected_missing_status_de_en(self):
        self.commands["pdftoppm"] = "/synthetic/poppler"
        for language in ("de", "en"):
            with self.subTest(language=language), patch.object(check, "_probe", side_effect=AssertionError("GET must not run a tool")):
                self.set_language(language)
                setup = self.client.get("/documents/setup")
                first = BeautifulSoup(setup.data, "html.parser")
                general = first.select_one('a[href="/setup/optional"]')
                components = first.select_one('a[href="/setup/optional#component-manager"]')
                self.assertIsNotNone(general)
                self.assertIsNotNone(components)
                self.assertEqual("Open optional setup" if language == "en" else "Optionale Einrichtung öffnen",
                                 general.get_text(strip=True))
                self.assertEqual("Check document and OCR components" if language == "en" else "Dokument- und OCR-Komponenten prüfen",
                                 components.get_text(strip=True))
                page = self.parse(self.client.get(SETUP))
                card = page.select_one("#document-runtime-check")
                self.assertIsNotNone(card)
                self.assertIsNotNone(card.select_one('a[href="#ocr-runtime"]'))
                statuses = self.statuses(page)
                self.assertEqual("not_tested", statuses["import"])
                self.assertEqual("missing", statuses["tesseract"])
                self.assertEqual("unavailable", statuses["photo"])
                self.assertEqual("detected", statuses["rapidocr"])
                self.assertEqual("not_tested", statuses["scan_pdf"])
                self.assertEqual("unknown", statuses["deu"])
                self.assertIn("Funktion nicht getestet" if language == "de" else "Function not tested", card.get_text())
                self.assertIn("Texterkennung nicht getestet" if language == "de" else "not recognition-tested",
                              page.select_one("#ocr-runtime").get_text())
        self.commands["pdftoppm"] = None
        self.assertEqual("unavailable", self.statuses(self.parse(self.client.get(SETUP)))["scan_pdf"])

    def test_frozen_backend_uses_package_specific_ocr_help_not_source_starter(self):
        original_find = optional_local_setup.importlib.util.find_spec
        def missing_ocr(name, *args, **kwargs):
            return None if name in {"rapidocr", "onnxruntime"} else original_find(name, *args, **kwargs)

        with patch.object(optional_ocr_runtime, "host_available", return_value=False), patch.object(
            optional_ocr_runtime, "install_supported", return_value=False,
        ), patch.object(optional_local_setup.importlib.util, "find_spec", side_effect=missing_ocr), patch.object(
            optional_local_setup, "resolve_command", return_value=None,
        ), patch.object(optional_local_setup.optional_piper_runtime, "install_supported", return_value=False):
            for language in ("de", "en"):
                self.set_language(language)
                with patch.object(optional_local_setup.sys, "frozen", False, create=True):
                    source = self.parse(self.client.get(SETUP))
                    for selector in ("#ocr-runtime", "#piper-engine"):
                        self.assertIn("./start.sh setup", source.select_one(selector).get_text(" ", strip=True))
                with patch.object(optional_local_setup.sys, "frozen", True, create=True):
                    frozen = self.parse(self.client.get(SETUP))
                    for selector in ("#ocr-runtime", "#piper-engine"):
                        text = frozen.select_one(selector).get_text(" ", strip=True)
                        self.assertNotIn("./start.sh setup", text)
                        self.assertNotIn("start.bat", text)
                        self.assertIn("Paketversion" if language == "de" else "packaged version", text)
                    self.assertIsNone(frozen.select_one('#ocr-runtime button[value="ocr-runtime"]'))

    @unittest.skipUnless(os.name == "posix", "synthetic POSIX CLI executable")
    def test_explicit_real_cli_exit_error_partial_languages_and_renderer_status(self):
        self.command("tesseract", 'printf "Tesseract 5.3 private-path\n"\nexit 1')
        self.command("pdftoppm", 'printf "poppler-version\n" >&2\nexit 0')
        failed = self.post()
        status = self.statuses(failed)
        self.assertEqual("failed", status["tesseract"])
        self.assertEqual("unavailable", status["photo"])
        self.assertEqual("unknown", status["deu"])
        self.assertEqual("checked", status["pdftoppm"])
        self.assertEqual("not_tested", status["scan_pdf"])
        self.assertNotIn("private-path", failed.get_text())
        self.assertNotIn(str(self.private_root), failed.select_one("#document-runtime-check").get_text())
        # CLI lists English only, not proof of actual recognition.
        self.command("tesseract", 'test "$1" = "--list-langs" || exit 2\nprintf "List of available languages (1):\neng\n"')
        for language in ("de", "en"):
            self.set_language(language)
            status = self.statuses(self.post())
            self.assertEqual("checked", status["tesseract"])
            self.assertEqual("missing", status["deu"])
            self.assertEqual("present", status["eng"])
            self.assertEqual("partial", status["photo"])
            self.assertEqual("not_tested", status["scan_pdf"])
            self.assertEqual("not_tested", status["import"])
        self.command("pdftoppm", 'printf "broken renderer\n"\nexit 9')
        self.assertEqual("unavailable", self.statuses(self.post())["scan_pdf"])
        # Successful exit with the wrong output does not silently assert languages.
        self.command("tesseract", 'printf "a version banner only\n"')
        self.assertEqual("failed", self.statuses(self.post())["tesseract"])
        # No stale result cached after an explicit probe.
        self.assertEqual("unknown", self.statuses(self.parse(self.client.get(SETUP)))["eng"])

    def test_rights_csrf_and_android_scope(self):
        self.assertEqual(403, self.client.post(PROBE, data={"missing": "csrf"}).status_code)
        self.assertEqual(415, self.client.post(PROBE, json={"command": "tesseract"}).status_code)
        self.assertEqual(413, self.client.post(PROBE, data={"body": "x"*1025}).status_code)
        headers = self._csrf_headers(self.client, SETUP)
        with patch.object(check, "_probe", side_effect=AssertionError("denied action started process")):
            self.assertEqual(400, self.client.post(PROBE, headers=headers,
                                                   data={"_csrf_token": headers["X-CSRF-Token"], "command": "other"}).status_code)
            self.assertEqual(400, self.client.post(PROBE + "?host=example", headers=headers,
                                                   data={"_csrf_token": headers["X-CSRF-Token"]}).status_code)
            with app.app_context():
                db = get_db()
                result = db.execute(
                    "INSERT INTO user(username,password,is_admin,created_at,updated_at) VALUES(?,?,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                    ("ordinary", hash_password("test-only-api-password")),
                )
                ordinary_id = result.lastrowid
                db.commit()
            ordinary = app.test_client()
            self._login(ordinary, "ordinary")
            page = self.parse(ordinary.get(SETUP))
            self.assertIsNotNone(page.select_one("#document-runtime-check"))
            self.assertIsNone(page.select_one("#document-runtime-check form"))
            self.assertEqual(403, ordinary.post(PROBE, headers=self._csrf_headers(ordinary, SETUP),
                                                data={"_csrf_token": self._csrf_headers(ordinary, SETUP)["X-CSRF-Token"]}).status_code)
            with app.app_context():
                db = get_db()
                db.execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES(?,'documents',0,CURRENT_TIMESTAMP)", (ordinary_id,))
                db.commit()
            self.assertIsNone(self.parse(ordinary.get(SETUP)).select_one("#document-runtime-check"))
            with patch.dict(os.environ, {"SIMPLEOFFICE_ANDROID": "1"}):
                page = self.parse(self.client.get(SETUP))
                self.assertIsNone(page.select_one("#document-runtime-check"))
                self.assertEqual(404, self.client.post(PROBE, data={"_csrf_token": headers["X-CSRF-Token"]}).status_code)

    def test_busy_slot_does_not_probe_and_reports_status(self):
        self.commands["tesseract"] = "/synthetic/tesseract"
        with patch.object(check, "_probe", side_effect=AssertionError("busy probe must not run")):
            self.assertTrue(check._CHECK_SLOT.acquire(blocking=False))
            try:
                page = self.post()
                self.assertTrue(page.select_one("#document-runtime-check [role=status]"))
                self.assertEqual("detected", self.statuses(page)["tesseract"])
            finally:
                check._CHECK_SLOT.release()


class DocumentImportAndScanSourceTests(PublicHttpTestCase):
    """Actual source-mode HTTP import/scan distinct from the prerequisite card."""

    def upload(self, name, data):
        import io
        from hashlib import sha256
        from app.document_store import DocumentStore

        response = self.client.post("/documents/upload", data={
            "files": (io.BytesIO(data), name), "batch_upload": "1",
        }, headers=self._csrf_headers(self.client, "/documents/"))
        self.assertEqual(200, response.status_code)
        self.assertEqual(1, response.get_json()["stored"])
        store = DocumentStore(Path(app.config["DOCUMENT_ROOT"]))
        matches = [path for path in store.root.rglob(name) if path.is_file()]
        self.assertEqual(1, len(matches))
        self.assertEqual(data, matches[0].read_bytes())
        document = store.get_document(matches[0])
        self.assertEqual(sha256(data).hexdigest(), document["sha256"])
        return document, matches[0]

    def found(self, marker, document_id):
        result = self.client.get("/documents/search", query_string={"q": "text:"+marker})
        self.assertEqual(200, result.status_code)
        page = BeautifulSoup(result.data, "html.parser")
        return page.select_one(f'.list-group a[href="/documents/{document_id}"]') is not None

    def test_source_import_plain_original_is_independent_of_ocr(self):
        with patch.object(check, "_probe", side_effect=AssertionError("import must not run a diagnostic")):
            document, path = self.upload("synthetic-import.txt", b"ORIGINALCHECK QUARTZ")
            self.assertTrue(self.found("ORIGINALCHECK", document["document_id"]))
            self.assertEqual(b"ORIGINALCHECK QUARTZ", path.read_bytes())

    @unittest.skipUnless(shutil.which("tesseract") and shutil.which("pdftoppm"),
                         "requires actual local renderer and OCR")
    def test_source_raster_pdf_preserves_original_and_indexes_actual_recognition(self):
        import io
        from PIL import Image, ImageDraw, ImageFont
        from reportlab.lib.utils import ImageReader
        from reportlab.pdfgen.canvas import Canvas
        from pypdf import PdfReader

        try:
            font = ImageFont.truetype("DejaVuSans.ttf", 75)
        except OSError:
            self.skipTest("local synthetic fixture needs DejaVu Sans")
        picture = Image.new("RGB", (1100, 500), "white")
        ImageDraw.Draw(picture).text((90, 200), "SCANNED QUARTZ", fill="black", font=font)
        target = io.BytesIO()
        pdf = Canvas(target, pagesize=(550, 250))
        pdf.drawImage(ImageReader(picture), 0, 0, width=550, height=250)
        pdf.save()
        payload = target.getvalue()
        self.assertFalse(PdfReader(io.BytesIO(payload)).pages[0].extract_text().strip())
        # No model downloads: the host has Tesseract; this test deliberately
        # exercises the existing Tesseract fallback without a RapidOCR setup.
        with patch.object(optional_ocr_runtime, "host_available", return_value=False), patch.object(
            optional_ocr_runtime, "managed_python", return_value=None,
        ), patch("app.object_vision._rapidocr_engine", side_effect=ImportError("synthetic force Tesseract path")):
            document, source = self.upload("synthetic-scan.pdf", payload)
            if not self.found("QUARTZ", document["document_id"]):
                refreshed = self.client.post("/documents/search/index", data={"q":"text:QUARTZ"},
                                             headers=self._csrf_headers(self.client, "/documents/search"))
                self.assertIn(refreshed.status_code, (302, 303))
            self.assertTrue(self.found("QUARTZ", document["document_id"]))
        self.assertEqual(payload, source.read_bytes())

    @unittest.skipUnless(all(shutil.which(tool) for tool in ("tesseract", "pdftoppm", "pdftotext")),
                         "requires actual local OCR and renderer for fixture preparation")
    def test_missing_pdf_renderer_keeps_photo_ocr_and_original_import_usable(self):
        import importlib.util
        import io
        import tempfile
        from app.document_store import DocumentStore

        path = Path(__file__).resolve().parents[1] / "desktop/ci/linux_ocr_fixture.py"
        spec = importlib.util.spec_from_file_location("linux_ocr_fixture", path)
        fixture = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fixture)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pdf = fixture.raster_fixture(root)
            photo = fixture.photo_fixture(root)
        original_which = shutil.which
        with patch.object(shutil, "which", side_effect=lambda command, *args, **kwargs:
                          None if command == "pdftoppm" else original_which(command, *args, **kwargs)):
            photo_result = self.client.post(
                "/documents/photos/upload",
                headers=self._csrf_headers(self.client, "/documents/images"),
                data={"file": (io.BytesIO(photo), fixture.PHOTO_NAME), "run_ocr": "1"},
            )
            self.assertEqual(200, photo_result.status_code)
            photo_id = photo_result.get_json()["document_id"]
            self.assertTrue(self.found(fixture.PHOTO_WORD, photo_id))
            store = DocumentStore(Path(app.config["DOCUMENT_ROOT"]))
            stored = [p for p in store.root.rglob(fixture.PHOTO_NAME) if p.is_file()]
            self.assertEqual(1, len(stored))
            self.assertEqual(photo, stored[0].read_bytes())
            document, original = self.upload(fixture.OCR_NAME, pdf)
            self.assertFalse(self.found(fixture.OCR_WORD, document["document_id"]))
            self.assertEqual(pdf, original.read_bytes())
            for language in ("de", "en"):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = language
                card = BeautifulSoup(self.client.get("/setup/optional").data, "html.parser")
                self.assertEqual("not_tested", card.select_one('[data-document-check="photo"]')["data-state"])
                self.assertEqual("unavailable", card.select_one('[data-document-check="scan_pdf"]')["data-state"])
                self.assertIn("PDF-Seitenrenderer fehlt" if language == "de" else "PDF page renderer missing",
                              card.select_one("#document-runtime-check").get_text(" ", strip=True))

    @unittest.skipUnless(all(shutil.which(tool) for tool in ("tesseract", "pdftoppm", "pdftotext")),
                         "requires actual local renderer and OCR")
    def test_exact_packaged_smoke_fixtures_are_distinct_content_hits_in_source_mode(self):
        import importlib.util
        import io
        import tempfile
        from app.document_store import DocumentStore

        path = Path(__file__).resolve().parents[1] / "desktop/ci/linux_ocr_fixture.py"
        spec = importlib.util.spec_from_file_location("linux_ocr_fixture", path)
        fixture = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fixture)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pdf, photo = fixture.raster_fixture(root), fixture.photo_fixture(root)
        photo_result = self.client.post(
            "/documents/photos/upload",
            headers=self._csrf_headers(self.client, "/documents/images"),
            data={"file": (io.BytesIO(photo), fixture.PHOTO_NAME), "run_ocr": "1"},
        )
        self.assertEqual(200, photo_result.status_code)
        photo_id = photo_result.get_json()["document_id"]
        document, original = self.upload(fixture.OCR_NAME, pdf)
        self.assertEqual(pdf, original.read_bytes())
        store = DocumentStore(Path(app.config["DOCUMENT_ROOT"]))
        saved_photos = [p for p in store.root.rglob(fixture.PHOTO_NAME) if p.is_file()]
        self.assertEqual(1, len(saved_photos))
        self.assertEqual(photo, saved_photos[0].read_bytes())
        for word, name, document_id in (
            (fixture.PHOTO_WORD, fixture.PHOTO_NAME, photo_id),
            (fixture.OCR_WORD, fixture.OCR_NAME, document["document_id"]),
        ):
            response = self.client.get("/documents/quick-search/api",
                                       query_string={"q": word, "type": "document"})
            self.assertEqual(200, response.status_code)
            hits = response.get_json()["matches"]
            self.assertEqual([(document_id, name)], [(hit["ref"], Path(hit["label"]).name) for hit in hits])
