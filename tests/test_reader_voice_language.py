"""Integration coverage for independently selecting an offline Reader voice."""

import io
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from bs4 import BeautifulSoup
from reportlab.pdfgen import canvas

from app import app
from app import db as database
from app.document_store import DocumentStore
from app.reader_routes import reader_version
from app.settings_store import SettingsStore


class ReaderVoiceLanguageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        self.root = base / "documents"
        self.root.mkdir()
        self.german = base / "german.onnx"
        self.english = base / "english.onnx"
        self.german.touch()
        self.english.touch()
        settings = patch.dict(app.config, DATABASE=str(base / "auth.sqlite"), DOCUMENT_ROOT=str(self.root),
                              TESTING=True, TEST_CSRF_PROTECTION=True, ANDROID_PRIVATE_SPEECH=None)
        settings.start()
        self.addCleanup(settings.stop)
        with app.app_context():
            database.ensure_auth_database()
            db = database.get_db()
            user = db.execute("INSERT INTO user(username,password,is_admin) VALUES ('admin','unused',1)").lastrowid
            db.commit()
        self.client = app.test_client()
        with self.client.session_transaction() as browser:
            browser.update(user_id=user, simpleoffice_language="de")

        sample = io.BytesIO()
        pdf = canvas.Canvas(sample)
        pdf.drawString(40, 700, "An English example.")
        pdf.save()
        self.document = DocumentStore(self.root).import_upload(io.BytesIO(sample.getvalue()), "english.pdf", "admin")
        self.page = f"/documents/reader/{self.document['document_id']}"
        self.payload = {"page": 1, "document_version": reader_version(self.document), "voice_language": "en"}

    def post(self, extra=None, *, ocr=False):
        suffix = "/read-aloud/ocr" if ocr else "/read-aloud"
        return self.client.post(self.page + suffix, json={**self.payload, **(extra or {})},
                                headers={"X-CSRF-Token": self.csrf})

    @staticmethod
    def render(_text, _voice, directory, *, model, document_root=None):
        path = Path(directory) / "fixture.wav"
        with wave.open(str(path), "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(16000)
            audio.writeframes(b"\0\0" * 200)
        return path

    def test_selected_english_voice_in_german_ui_and_missing_model(self):
        reader = self.client.get(self.page)
        page = BeautifulSoup(reader.data, "html.parser")
        self.csrf = page.select_one('meta[name="csrf-token"]')["content"]
        select = page.select_one("[data-speech-language]")
        self.assertIsNotNone(select)
        self.assertEqual(["", "de", "en"], [opt["value"] for opt in select.select("option")])
        self.assertIn("App-Standard", select.get_text())
        model_config = SettingsStore(self.root)
        model_config.save({"media": {"piper_model": str(self.german), "piper_model_en": str(self.english)}}, "admin")
        with patch("app.private_read_aloud.render_tts", side_effect=self.render) as render, patch(
            "app.reader_routes._speech_pdf_page", return_value="English recognized page"
        ) as page_text:
            for ocr in (False, True):
                reply = self.post(ocr=ocr)
                self.assertEqual(200, reply.status_code)
                self.assertEqual("audio/wav", reply.mimetype)
                self.assertEqual("private, no-store", reply.headers["Cache-Control"])
                self.assertEqual(str(self.english.resolve()), render.call_args.kwargs["model"])
                self.assertEqual("de", page_text.call_args.args[2], "Voice choice must not change OCR")
            for invalid in ("", None, "en-US", ["en"], "x"):
                response = self.post({"voice_language": invalid})
                self.assertEqual(400, response.status_code)
                self.assertEqual("private, no-store", response.headers["Cache-Control"])

            model_config.save({"media": {"piper_model": str(self.german), "piper_model_en": ""}}, "admin")
            render.reset_mock()
            rejected = self.post()
            self.assertEqual(503, rejected.status_code)
            self.assertEqual("piper_unavailable", rejected.get_json()["error"])
            render.assert_not_called()
            self.assertEqual(200, self.post({"voice_language": "de"}).status_code)
            self.assertEqual(str(self.german.resolve()), render.call_args.kwargs["model"])
