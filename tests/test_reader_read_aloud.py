"""Private speech through actual PDF and text Reader pages."""
from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from bs4 import BeautifulSoup
from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader, PdfWriter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from app import app
from app import db as database
from app.android_speech_settings import DEFAULTS as ANDROID_SPEECH_DEFAULTS
from app.audio_output_engine import render_tts
from app.document_store import DocumentStore
from app.reader_speech_text import (
    MAX_READ_ALOUD_PDF_BYTES, MAX_READ_ALOUD_TEXT_SECTION_CHARS, ReadAloudError,
    bounded_tool_output, pdf_page_text,
)
from app.reading_store import reader_version
from app.settings_store import SettingsStore
from app.v2.contracts import ErrorCode, LogicalObjectId, OperationResult, StorageLocation, StoredObject
from app.v2.cutover import activate_v2, prepare_shadow
from app.v2.migration import create_migration_backup, transfer_legacy_documents
from app.v2.storage_runtime import storage_for


from tests.reader_ocr_text_cases import ReaderOcrTextCases


class ReaderReadAloudTests(ReaderOcrTextCases, unittest.TestCase):
    csrf = "read-aloud-fixture-token-over-32-characters"
    speech_patch = "app.private_read_aloud.render_tts"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "documents"
        self.root.mkdir()
        model = Path(temporary.name) / "fixture.onnx"
        model.write_bytes(b"not used by the stub")
        saved = {key: app.config.get(key) for key in (
            "DATABASE", "DOCUMENT_ROOT", "TESTING", "TEST_CSRF_PROTECTION",
        )}
        self.addCleanup(app.config.update, saved)
        app.config.update(DATABASE=str(Path(temporary.name) / "auth.sqlite"), DOCUMENT_ROOT=str(self.root),
                          TESTING=True, TEST_CSRF_PROTECTION=True)
        with app.app_context():
            database.ensure_auth_database()
            db = database.get_db()
            db.executemany("INSERT INTO user (username,password,is_admin) VALUES (?,'unused',?)",
                           [("admin", 1), ("member", 0), ("limited", 0)])
            db.execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) "
                       "SELECT id,'documents',0,CURRENT_TIMESTAMP FROM user WHERE username='limited'")
            db.commit()
            self.users = {row["username"]: row["id"] for row in db.execute("SELECT id,username FROM user")}
        self.store = DocumentStore(self.root)
        self.client = app.test_client()
        self.login("admin")
        self.temp_dirs = []
        self.spoken = []
        self.model_patch = patch("app.private_read_aloud.configured_piper_model", return_value=str(model))
        self.model_patch.start()
        self.addCleanup(self.model_patch.stop)

    def login(self, user):
        with self.client.session_transaction() as session:
            session["user_id"] = self.users[user]
            session["_csrf_token"] = self.csrf
            session["simpleoffice_language"] = "de"

    def render_wave(self, text, voice, directory, *, model, document_root=None):
        self.spoken.append(text)
        directory = Path(directory)
        self.temp_dirs.append(directory)
        path = directory / "fixture.wav"
        with wave.open(str(path), "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(16000)
            audio.writeframes(b"\0\0" * 200)
        return path

    def document(self, name, data):
        return self.store.import_upload(io.BytesIO(data), name, "admin")

    def pdf(self, include_text=True):
        output = io.BytesIO()
        writer = canvas.Canvas(output)
        if include_text:
            writer.drawString(40, 700, "First unique page")
        else:
            writer.rect(40, 50, 60, 30)
        writer.showPage()
        if include_text:
            writer.drawString(40, 700, "Second unique page")
            writer.showPage()
        writer.save()
        return output.getvalue()

    def route(self, document):
        return f"/documents/reader/{document['document_id']}/read-aloud"

    def post(self, document, page=1, version=None, *, csrf=True):
        return self.client.post(self.route(document), json={
            "page": page, "document_version": version or reader_version(document),
        }, headers={"X-CSRF-Token": self.csrf} if csrf else {})

    def assert_private_audio(self, response):
        self.assertEqual(200, response.status_code, response.get_data(as_text=False)[:150])
        self.assertEqual("audio/wav", response.content_type)
        self.assertEqual("private, no-store", response.headers.get("Cache-Control"))
        self.assertEqual("no-referrer", response.headers.get("Referrer-Policy"))
        self.assertNotIn("ETag", response.headers)
        self.assertEqual(b"RIFF", response.data[:4])
        self.assertTrue(self.temp_dirs)
        self.assertTrue(all(not path.exists() for path in self.temp_dirs))

    def test_android_device_speech_explicit_opt_in_and_private_response(self):
        doc = self.document("offline.txt", b"Private local example.")
        options = "/setup/optional/android-speech"
        rendered = []

        def device(text, language, path, voice, rate, pitch):
            self.assertEqual("Private local example.", text)
            self.assertEqual(("de", None, 1.0, 1.0), (language, voice, rate, pitch))
            rendered.append(path)
            self.render_wave(text, "android", path.parent, model=None).rename(path)
            return True

        with patch.dict(app.config, ANDROID_PRIVATE_SPEECH=device), patch(self.speech_patch, side_effect=self.render_wave):
            self.assert_private_audio(self.post(doc))
            self.assertEqual([], rendered)
            self.login("member")
            self.assertEqual(403, self.client.post(options, data={"_csrf_token": self.csrf, "action": "enable"}).status_code)
            self.login("admin")
            self.assertEqual(403, self.client.post(options, data={"_csrf_token": self.csrf, "action": "enable"},
                                                  environ_overrides={"REMOTE_ADDR": "192.0.2.4"}).status_code)
            self.assertEqual(303, self.client.post(options, data={"_csrf_token": self.csrf, "action": "enable"}).status_code)
            self.assertTrue(SettingsStore(self.root).settings()["media"]["android_private_speech"])
            self.assertEqual([], rendered)
            self.assert_private_audio(self.post(doc))
            self.assertEqual(1, len(rendered))
            self.assertFalse(rendered[0].parent.exists())
            self.assertEqual(303, self.client.post(options, data={"_csrf_token": self.csrf, "action": "disable"}).status_code)
            self.assertFalse(SettingsStore(self.root).settings()["media"]["android_private_speech"])

    def test_android_device_speech_failure_never_falls_back_or_leaks_engine_error(self):
        doc = self.document("offline.txt", b"Private local example.")
        SettingsStore(self.root).save({"media": {"android_private_speech": True}}, "admin")
        device = Mock(side_effect=RuntimeError("private engine detail"))
        with patch.dict(app.config, ANDROID_PRIVATE_SPEECH=device), patch(self.speech_patch) as piper:
            response = self.post(doc)
        self.assertEqual(503, response.status_code)
        self.assertEqual({"error": "android_speech_unavailable"}, response.get_json())
        self.assertEqual("private, no-store", response.headers["Cache-Control"])
        device.assert_called_once()
        piper.assert_not_called()

    def test_android_automatic_fallback_uses_managed_piper_runtime(self):
        from app.private_read_aloud import _speech_choice

        voice = self.root.parent / "fixture.onnx"
        Path(str(voice) + ".json").write_text("{}", encoding="utf-8")
        android = {
            "reader": "automatic", "kids": "automatic", "reader_fallback": True,
            "kids_fallback": False, "voice_de": "", "voice_en": "", "rate": 1.0, "pitch": 1.0,
        }
        SettingsStore(self.root).save({"media": {"android_speech": android}}, "admin")
        def device_engine(*_args):
            return True

        with patch.dict(app.config, ANDROID_PRIVATE_SPEECH=device_engine), patch(
            "app.private_read_aloud.resolve_command", return_value="/private/components/bin/piper",
        ), app.test_request_context("/"):
            selected_model, selected_device = _speech_choice("reader", "de", lambda _language: str(voice))
        self.assertEqual(str(voice), selected_model)
        self.assertIsNone(selected_device)

    def test_kids_android_shared_engine_checks_scope_locale_permission_and_opt_in(self):
        url = "/kids/lernen/sprache"
        headers = {"X-CSRF-Token": self.csrf}
        request_json = {"text": "What is four plus two?", "lang": "en-US", "purpose": "instructions"}
        received = []

        def device(text, locale, path, voice, rate, pitch):
            received.append((text, locale, voice, rate, pitch))
            self.render_wave(text, "android", path.parent, model=None).rename(path)
            return True

        settings = {**ANDROID_SPEECH_DEFAULTS, "reader": "disabled", "kids": "automatic",
                    "kids_fallback": True, "voice_en": "en-installed", "rate": 1.25, "pitch": .9}
        SettingsStore(self.root).save({"media": {"android_speech": settings}}, "admin")
        doc = self.document("private.txt", b"Private boundary.")
        with patch.dict(app.config, ANDROID_PRIVATE_SPEECH=device), patch("app.private_read_aloud.resolve_command", return_value=None):
            self.assertEqual(403, self.client.post(url, json=request_json).status_code)
            self.assertEqual(405, self.client.get(url, query_string=request_json).status_code)
            self.assertEqual(503, self.post(doc).status_code)
            unsupported = self.client.post(url, json={**request_json, "lang": "fr-FR"}, headers=headers)
            self.assertEqual(400, unsupported.status_code)
            self.assertEqual([], received)
            response = self.client.post(url, json=request_json, headers=headers)
            self.assert_private_audio(response)
            self.assertEqual([("What is four plus two?", "en-US", "en-installed", 1.25, .9)], received)
            SettingsStore(self.root).save({"media": {"android_speech": {**settings, "kids_fallback": False}}}, "admin")
            self.assertEqual(503, self.client.post(url, json=request_json, headers=headers).status_code)
            self.assertEqual(1, len(received))

    def test_kids_speech_envelope_preflight_is_bounded_and_native_selection_requires_direct_loopback(self):
        self.login("admin")
        device = Mock()
        url = "/kids/lernen/sprache"
        setup = "/setup/optional/android-speech"
        data = {"_csrf_token": self.csrf, "action": "enable"}
        with patch.dict(app.config, ANDROID_PRIVATE_SPEECH=device), patch.dict(app.config, TESTING=False):
            self.assertEqual(400, self.client.post(url, data={"text": "Form is not JSON"}).status_code)
            too_large = self.client.post(url, content_type="application/json", data=" " * 4097)
            self.assertEqual(413, too_large.status_code)
            self.assertEqual(403, self.client.post(setup, data=data, base_url="http://office.example").status_code)
            direct = self.client.post(setup, data=data, base_url="http://localhost:8765")
            self.assertEqual(303, direct.status_code)
        device.assert_not_called()

    def test_android_setup_validates_voice_locale_and_test_audio_is_a_fixed_sample(self):
        url = "/setup/optional/android-speech"
        voices = lambda: [{"id": "de-installed", "language": "de-DE", "label": "Deutsch"},
                          {"id": "en-installed", "language": "en-US", "label": "English"}]
        received = []

        def device(text, locale, path, voice, rate, pitch):
            received.append((text, locale, voice, rate, pitch))
            self.render_wave(text, "android", path.parent, model=None).rename(path)
            return True

        form = {"_csrf_token": self.csrf, "action": "save", "reader": "android", "kids": "piper",
                "voice_de": "de-installed", "voice_en": "en-installed", "rate": "1.40", "pitch": "0.55"}
        with patch.dict(app.config, ANDROID_PRIVATE_SPEECH=device, ANDROID_PRIVATE_SPEECH_VOICES=voices):
            self.assertEqual(400, self.client.post(url, data={**form, "voice_de": "en-installed"}).status_code)
            self.assertEqual(400, self.client.post(url, data={**form, "pitch": "nan"}).status_code)
            self.assertEqual(303, self.client.post(url, data=form).status_code)
            self.assertEqual([], received)
            token = {"_csrf_token": self.csrf, "scope": "reader", "language": "en"}
            self.assertEqual(400, self.client.post(url + "/test", data={**token, "text": "No egress."}).status_code)
            self.assert_private_audio(self.client.post(url + "/test", data=token))
            self.assertEqual([("This is SimpleOffice local speech.", "en-US", "en-installed", 1.4, .55)], received)

    def test_epub_reads_one_bounded_body_segment_without_scripts_or_front_matter(self):
        from tests.test_document_reader import epub_bytes

        source = epub_bytes(toc_format="epub3", sparse_toc=True, chapter_xml=(
            '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>HEAD_SENTINEL</title>'
            '<template><body>NESTED_BODY_SENTINEL</body></template></head>'
            '<body><p>' + ('erste Wörter ' * 99) + '</p><script>SCRIPT_SENTINEL</script>'
            '<style>STYLE_SENTINEL</style><template>TEMPLATE_SENTINEL</template>'
            '<p>Zweiter Abschnitt mit Schlüssel<strong>wort</strong>.</p></body></html>'
        ))
        document = self.document("voice.epub", source)
        url = f"/documents/reader/{document['document_id']}"
        view = self.client.get(url)
        page = BeautifulSoup(view.get_data(as_text=True), "html.parser")
        self.assertIsNotNone(page.select_one("[data-speech-next-segment]"))
        self.assertIsNone(page.select_one("[data-speech-ocr]"))
        self.assertIn("media-src 'self' blob:", view.headers["Content-Security-Policy"])
        self.assertEqual(self.client.get(url + "/epub/0").get_json()["speech_segments"], 2)
        locator = {"page": 1, "segment": 2, "document_version": reader_version(document)}
        headers = {"X-CSRF-Token": self.csrf}

        def send(values=locator):
            return self.client.post(self.route(document), json=values, headers=headers)

        with patch(self.speech_patch, side_effect=self.render_wave) as renderer:
            success = send()
            self.assert_private_audio(success)
            self.assertEqual(404, send({**locator, "page": 9}).status_code)
            self.assertEqual(404, send({**locator, "segment": 3}).status_code)
            self.assertEqual(400, send({**locator, "segment": True}).status_code)
            self.assertEqual(400, send({**locator, "text": "untrusted text"}).status_code)
            self.assertEqual(409, send({**locator, "document_version": "old"}).status_code)
            self.assertEqual(404, self.client.post(self.route(document) + "/ocr",
                                                  json=locator, headers=headers).status_code)
            self.login("limited")
            self.assertEqual(403, send().status_code)
            renderer.assert_called_once()
        self.assertIn("Zweiter Abschnitt mit Schlüsselwort.", self.spoken[0])
        self.assertNotIn("SENTINEL", self.spoken[0])
        self.assertLessEqual(len(self.spoken[0]), 1200)

    def test_epub_speech_source_guard_and_empty_body_do_not_invoke_renderer(self):
        from tests.test_document_reader import epub_bytes

        source = epub_bytes(chapter_xml=(
            '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Metadata</title></head>'
            '<body><script>Do not speak me</script></body></html>'
        ))
        document = self.document("empty.epub", source)
        locator = {"page": 1, "segment": 1, "document_version": reader_version(document)}
        headers = {"X-CSRF-Token": self.csrf}
        with patch(self.speech_patch, side_effect=self.render_wave) as renderer:
            self.assertEqual("no_text", self.client.post(
                self.route(document), json=locator, headers=headers,
            ).get_json()["error"])
            with patch("app.reader_routes.MAX_READ_ALOUD_EPUB_BYTES", len(source) - 1):
                limited = self.client.post(self.route(document), json=locator, headers=headers)
            self.assertEqual(413, limited.status_code)
            self.assertEqual("document_too_large", limited.get_json()["error"])
            renderer.assert_not_called()

    def test_text_reader_uses_actual_selected_section_and_deleted_temporary_audio(self):
        document = self.document("notes.txt", b"a" * MAX_READ_ALOUD_TEXT_SECTION_CHARS + b"\nSecond section <em>literal</em>")
        detail = self.client.get(f"/documents/{document['document_id']}")
        text_url = f"/documents/reader/{document['document_id']}/text"
        self.assertIn(text_url, detail.get_data(as_text=True))
        self.assertNotIn("media-src", detail.headers["Content-Security-Policy"])
        reader = self.client.get(f"{text_url}?section=2")
        self.assertEqual(200, reader.status_code)
        body = BeautifulSoup(reader.get_data(as_text=True), "html.parser")
        self.assertEqual("2", body.select_one("[data-reader-position]")["value"])
        self.assertIn("<em>literal</em>", body.select_one("main pre").get_text())
        self.assertIsNone(body.select_one("main pre em"))
        self.assertEqual("private, no-store", reader.headers["Cache-Control"])
        self.assertIn("media-src 'self' blob:", reader.headers["Content-Security-Policy"])
        controls = body.select_one("[data-reader-read-aloud]")
        self.assertEqual(self.route(document), controls["data-speech-url"])
        self.assertIsNone(controls.select_one("[data-speech-continuous], [data-speech-jump]"))
        version = body.select_one("[data-document-reader]")["data-document-version"]
        with patch(self.speech_patch, side_effect=self.render_wave):
            result = self.post(document, page=2, version=version)
        self.assert_private_audio(result)
        self.assertEqual(["Second section <em>literal</em>"], self.spoken)

    def test_reader_voice_choices_use_localized_names_but_keep_the_original_codes(self):
        pdf = self.document("voice-choice.pdf", self.pdf())
        text = self.document("voice-choice.txt", b"Local test text")
        paths = (f"/documents/reader/{pdf['document_id']}", f"/documents/reader/{text['document_id']}/text")
        for language, labels in (
            ("de", ("App-Standard", "🇩🇪 Deutsch · Deutsch", "🇬🇧 English · Englisch")),
            ("en", ("App default", "🇩🇪 Deutsch · German", "🇬🇧 English · English")),
        ):
            with self.client.session_transaction() as state:
                state["simpleoffice_language"] = language
            for path in paths:
                with self.subTest(path=path, language=language):
                    response = self.client.get(path)
                    self.assertEqual(200, response.status_code)
                    page = BeautifulSoup(response.data, "html.parser")
                    self.assertEqual(language, page.html["lang"])
                    select = page.select_one("[data-speech-language]")
                    self.assertEqual("true", select["data-no-help"])
                    self.assertEqual("reader-voice-language-note", select["aria-describedby"])
                    self.assertIn("not the interface language" if language == "en" else "nicht die Sprache der Oberfläche",
                                  page.select_one("#reader-voice-language-note").get_text(strip=True))
                    options = select.select("option")
                    self.assertEqual(["", "de", "en"], [opt["value"] for opt in options])
                    self.assertEqual(list(labels), [opt.get_text(strip=True) for opt in options])
                    self.assertFalse(any(opt.has_attr("selected") for opt in options))
                    self.assertTrue(all(opt["translate"] == "no" for opt in options[1:]))
        self.assertEqual([], self.spoken)

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_READER_VOICE_BROWSER") == "1", "requires Chromium")
    def test_voice_language_select_is_keyboard_accessible_without_changing_ui_language(self):
        from threading import Thread

        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        documents = [
            (self.document("voice-demo.txt", b"Local test text"), "/text"),
            (self.document("voice-demo.pdf", self.pdf()), ""),
        ]
        cookie_name = app.config.get("SESSION_COOKIE_NAME", "session")
        with make_server("127.0.0.1", 0, app, threaded=True) as server, sync_playwright() as pw:
            origin = f"http://127.0.0.1:{server.server_port}"
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with pw.chromium.launch() as browser:
                    for language, label, action, expected, voice_label, message in (
                        ("de", "Vorlesesprache", "Vorlesen", "en", "🇬🇧 English · Englisch", "Die gewählte Stimme"),
                        ("en", "Voice language", "Read aloud", "de", "🇩🇪 Deutsch · German", "The selected voice"),
                    ):
                        with self.client.session_transaction() as state:
                            state["simpleoffice_language"] = language
                        session_cookie = self.client.get_cookie(cookie_name)
                        for width in (390, 1280):
                            with self.subTest(width=width, language=language), browser.new_context(
                                viewport={"width": width, "height": 900}, service_workers="block",
                            ) as context:
                                context.add_cookies([{"name": cookie_name, "value": session_cookie.value, "url": origin}])
                                context.route("**/*", lambda route: route.continue_()
                                              if route.request.url.startswith(origin + "/") else route.abort())
                                page = context.new_page()
                                calls = []
                                for doc, suffix in documents:
                                    def mock_speech(route):
                                        calls.append(route.request.post_data_json)
                                        route.fulfill(status=503, json={"error": "piper_unavailable"})

                                    speech_url = origin + self.route(doc)
                                    page.route(speech_url, mock_speech)
                                    try:
                                        url = origin + f"/documents/reader/{doc['document_id']}{suffix}"
                                        self.assertEqual(200, page.goto(url).status)
                                        panel = page.locator("[data-reader-read-aloud]")
                                        select = panel.locator("select[data-speech-language]")
                                        expect(select).to_have_accessible_name(re.compile(re.escape(label)))
                                        expect(select).to_have_value("")
                                        start = panel.get_by_role("button", name=action, exact=True)
                                        expect(start).to_be_enabled()
                                        self.assertTrue(select.evaluate(
                                            "node => node.getBoundingClientRect().right <= document.documentElement.clientWidth"
                                        ))
                                        before = len(calls)
                                        select.focus()
                                        select.press("ArrowDown")
                                        if expected == "en":
                                            select.press("ArrowDown")
                                        expect(select).to_have_value(expected)
                                        expect(select.locator("option:checked")).to_have_text(voice_label)
                                        self.assertEqual(before, len(calls))
                                        select.press("Tab")
                                        expect(start).to_be_focused()
                                        start.press("Enter")
                                        expect(panel.locator("[data-speech-status]")).to_contain_text(message)
                                        self.assertEqual(before + 1, len(calls))
                                        self.assertEqual(expected, calls[-1]["voice_language"])
                                        expect(page).to_have_url(url)
                                        expect(page.locator("html")).to_have_attribute("lang", language)
                                    finally:
                                        page.unroute(speech_url, mock_speech)
            finally:
                server.shutdown()
                thread.join(timeout=5)

    def test_pdf_renders_explicit_bounded_continue_control_with_same_native_endpoint(self):
        document = self.document("two-pages.pdf", self.pdf())
        for language, title in (
            ("de", "Bis zu fünf Seiten vorlesen"), ("en", "Read up to five pages"),
        ):
            with self.subTest(language=language):
                with self.client.session_transaction() as session:
                    session["simpleoffice_language"] = language
                response = self.client.get(f"/documents/reader/{document['document_id']}")
                self.assertEqual(200, response.status_code)
                reader = BeautifulSoup(response.data, "html.parser").select_one("[data-document-reader]")
                self.assertEqual("2", reader["data-page-count"])
                player = reader.select_one("[data-reader-read-aloud]")
                self.assertEqual(self.route(document), player["data-speech-url"])
                self.assertEqual(self.ocr_route(document), player["data-speech-ocr-url"])
                option = player.select_one("button[data-speech-continuous]")
                self.assertEqual(title, option.get_text(strip=True))
                self.assertTrue(option.has_attr("disabled"), "inactive until the player boots")
                self.assertTrue(player.select_one("button[data-speech-jump]").has_attr("hidden"))

    @unittest.skipUnless(shutil.which("pdftotext"), "Poppler pdftotext is needed for local PDF text")
    def test_pdf_uses_only_selected_page_and_a_scan_does_not_start_ocr_or_piper(self):
        document = self.document("two-pages.pdf", self.pdf())
        scan = self.document("scan.pdf", self.pdf(include_text=False))
        reader = self.client.get(f"/documents/reader/{document['document_id']}")
        self.assertEqual(200, reader.status_code)
        self.assertIn("media-src 'self' blob:", reader.headers["Content-Security-Policy"])
        body = BeautifulSoup(reader.get_data(as_text=True), "html.parser")
        self.assertEqual(self.route(document), body.select_one("[data-reader-read-aloud]")["data-speech-url"])
        with patch(self.speech_patch, side_effect=self.render_wave) as renderer:
            result = self.post(document, page=2)
            missing = self.post(scan)
        self.assert_private_audio(result)
        self.assertEqual(["Second unique page"], self.spoken)
        self.assertEqual(422, missing.status_code)
        self.assertEqual("no_text", missing.get_json()["error"])
        self.assertEqual("private, no-store", missing.headers["Cache-Control"])
        renderer.assert_called_once()

    def scan_pdf(self, *pages):
        output = io.BytesIO()
        writer = canvas.Canvas(output)
        for kind, line in pages:
            if kind in {"scan", "mixed"}:
                if kind == "mixed":
                    writer.drawString(45, 730, "Native heading")
                image = Image.new("RGB", (1600, 1100), "white")
                try:
                    font = ImageFont.truetype("DejaVuSans.ttf", 72)
                except OSError:
                    self.skipTest("DejaVu Sans font is required for the synthetic OCR fixture")
                if line:
                    ImageDraw.Draw(image).text((120, 450), line, font=font, fill="black")
                writer.drawImage(ImageReader(image), 40, 250, 510, 350)
            else:
                writer.drawString(45, 640, line)
            writer.showPage()
        writer.save()
        return output.getvalue()

    def ocr_route(self, document):
        return self.route(document) + "/ocr"

    def post_ocr(self, document, *, page=1, version=None, csrf=True):
        return self.client.post(self.ocr_route(document), json={
            "page": page, "document_version": version or reader_version(document),
        }, headers={"X-CSRF-Token": self.csrf} if csrf else {})

    @unittest.skipUnless(all(shutil.which(t) for t in ("pdftotext", "pdftoppm", "pdfimages", "tesseract")),
                         "Poppler and Tesseract are required for actual OCR")
    def test_ocr_reads_only_the_selected_scan_page_in_a_mixed_pdf_without_writes(self):
        pdf = self.scan_pdf(("scan", "FIRST SCANNED PAGE ONLY"), ("native", "Native page text"),
                            ("scan", "THIRD SCANNED PAGE ONLY"), ("scan", ""))
        document = self.document("mixed-fixture.pdf", pdf)
        source = self.root / document["last_path"]
        reader = self.client.get(f"/documents/reader/{document['document_id']}")
        self.assertEqual(200, reader.status_code)
        body = BeautifulSoup(reader.get_data(as_text=True), "html.parser")
        controls = body.select_one("[data-reader-read-aloud]")
        self.assertEqual(self.ocr_route(document), controls["data-speech-ocr-url"])
        with patch(self.speech_patch, side_effect=self.render_wave):
            usual = self.post(document, page=3)
            self.assertEqual(422, usual.status_code)
            scanned = self.post_ocr(document, page=3)
            self.assert_private_audio(scanned)
            self.assertEqual(["THIRD SCANNED PAGE ONLY"], self.spoken)
            with patch("app.reader_routes.recognize_pdf_page") as ocr:
                self.assert_private_audio(self.post_ocr(document, page=2))
                self.assertEqual(422, self.post_ocr(document, page=8).status_code)
                ocr.assert_not_called()
            blank = self.post_ocr(document, page=4)
            self.assertEqual(422, blank.status_code)
            self.assertEqual("ocr_no_text", blank.get_json()["error"])
        self.assertEqual(["THIRD SCANNED PAGE ONLY", "Native page text"], self.spoken)
        self.assertEqual(pdf, source.read_bytes())
        self.assertEqual([source], list(source.parent.glob("*.pdf")))

    @unittest.skipUnless(all(shutil.which(t) for t in ("pdftotext", "pdftoppm", "pdfimages", "tesseract")),
                         "Poppler and Tesseract are required for actual OCR")
    def test_image_only_pdf_reaches_piper_from_http(self):
        real_model = os.environ.get("SIMPLEOFFICE_TEST_PIPER_MODEL")
        if not real_model or not shutil.which("piper") or not Path(real_model).is_file():
            self.skipTest("Opt-in real Piper runtime/CC0 test voice not configured")
        languages = subprocess.run(["tesseract", "--list-langs"], capture_output=True, text=True, timeout=4, check=True)
        line = "Überprüfung für Köln." if "deu" in languages.stdout.splitlines() else "SYNTHETIC OCR STARTS HERE"
        document = self.document("scan-only.pdf", self.scan_pdf(("scan", line)))
        with patch("app.private_read_aloud.configured_piper_model", return_value=real_model), \
                patch(self.speech_patch, wraps=render_tts) as actual:
            response = self.post_ocr(document)
        self.assertEqual(line, actual.call_args.args[0])
        self.assertEqual(200, response.status_code, response.get_data(as_text=True) if response.status_code != 200 else "")
        self.assertEqual("private, no-store", response.headers["Cache-Control"])
        with wave.open(io.BytesIO(response.data), "rb") as result:
            self.assertGreater(result.getnframes(), 500)
            self.assertGreater(result.getframerate(), 8000)

    @unittest.skipUnless(all(shutil.which(t) for t in ("pdftotext", "pdftoppm", "pdfimages", "tesseract")),
                         "Poppler and Tesseract are required for actual OCR")
    def test_german_diacritics_in_the_selected_page_of_a_mixed_pdf(self):
        languages = subprocess.run(["tesseract", "--list-langs"], capture_output=True,
                                   text=True, timeout=4, check=True)
        if "deu" not in languages.stdout.splitlines():
            self.skipTest("German Tesseract language file is not installed")
        pdf = self.scan_pdf(("native", "Not the selected page"), ("scan", "Überprüfung für Köln."),
                            ("scan", ""))
        document = self.document("gemischt.pdf", pdf)
        with patch(self.speech_patch, side_effect=self.render_wave):
            result = self.post_ocr(document, page=2)
        self.assert_private_audio(result)
        self.assertEqual(["Überprüfung für Köln."], self.spoken)
        self.assertEqual(pdf, (self.root / document["last_path"]).read_bytes())

    def test_pypdf_fallback_extracts_in_a_bounded_subprocess(self):
        source = self.root / "embedded-text.pdf"
        source.write_bytes(self.pdf())
        with patch("app.reader_speech_text.shutil.which", return_value=None):
            self.assertEqual("Second unique page\n", pdf_page_text(source, 2))

    def test_bounded_pdf_parser_process_is_killed_after_timeout(self):
        with self.assertRaises(ReadAloudError) as caught:
            bounded_tool_output(
                [sys.executable, "-c", "import time; time.sleep(10)"],
                max_output=32, timeout=0.1, unavailable_code="unavailable",
                failure_code="failed", timeout_code="read_aloud_timeout",
            )
        self.assertEqual(("read_aloud_timeout", 503), (caught.exception.code, caught.exception.status))

    @unittest.skipUnless(all(shutil.which(t) for t in ("gs", "pdftotext", "pdftoppm", "tesseract")),
                         "Ghostscript, Poppler and Tesseract are required for a genuine export")
    def test_searchable_copy_download_feeds_ordinary_read_aloud_without_re_ocr(self):
        pdf = self.scan_pdf(("native", "Native text stays"), ("scan", "SCAN BECOMES SEARCHABLE"),
                            ("scan", ""))
        document = self.document("export-source.pdf", pdf)
        reader = self.client.get(f"/documents/reader/{document['document_id']}")
        action = f"/documents/reader/{document['document_id']}/pdf/grayscale"
        page = BeautifulSoup(reader.get_data(as_text=True), "html.parser")
        export = page.find("form", action=action)
        self.assertIsNotNone(export)
        token = export.find("input", attrs={"name": "_csrf_token"})["value"]
        response = self.client.post(action, data={"_csrf_token": token})
        self.assertEqual(200, response.status_code)
        self.assertIn("attachment", response.headers["Content-Disposition"])
        self.assertEqual("private, no-store", response.headers["Cache-Control"])
        exported = PdfReader(io.BytesIO(response.data))
        self.assertEqual(3, len(exported.pages))
        self.assertIn("Native text stays", exported.pages[0].extract_text())
        self.assertIn("SCAN BECOMES SEARCHABLE", exported.pages[1].extract_text())
        self.assertFalse(exported.pages[2].extract_text().strip())
        source = self.root / document["last_path"]
        self.assertEqual(pdf, source.read_bytes())
        self.assertEqual([source], list(source.parent.glob("*.pdf")))

        # Reopen only the exported copy, as an explicit user would after saving it.
        reopened = self.document("exported-searchable.pdf", response.data)
        with patch(self.speech_patch, side_effect=self.render_wave), \
                patch("app.reader_routes.recognize_pdf_page") as ocr:
            self.assert_private_audio(self.post(reopened, page=2))
            ocr.assert_not_called()
        self.assertEqual(["SCAN BECOMES SEARCHABLE"], self.spoken)

    @unittest.skipUnless(all(shutil.which(t) for t in ("pdftotext", "pdftoppm", "pdfimages", "tesseract")),
                         "Poppler and Tesseract are required for mixed-page OCR")
    def test_explicit_ocr_supplements_raster_body_on_a_page_with_native_heading(self):
        pdf = self.scan_pdf(("mixed", "Image text also belongs here"))
        document = self.document("one-mixed-page.pdf", pdf)
        with patch(self.speech_patch, side_effect=self.render_wave):
            self.assert_private_audio(self.post(document))
            self.assert_private_audio(self.post_ocr(document))
        self.assertEqual("Native heading", self.spoken[0])
        self.assertEqual("Native heading Image text also belongs here", self.spoken[1])
        self.assertEqual(pdf, (self.root / document["last_path"]).read_bytes())

    def pdf_with_attachment(self, source, size):
        writer = PdfWriter()
        for page in PdfReader(io.BytesIO(source)).pages:
            writer.add_page(page)
        # Keep the PDF valid while increasing its physical size; OCR still uses its real raster.
        writer.add_attachment("fixture-padding.bin", b" " * size)
        fixture = io.BytesIO()
        writer.write(fixture)
        return fixture.getvalue()

    @unittest.skipUnless(all(shutil.which(t) for t in ("pdftotext", "pdftoppm", "pdfimages", "tesseract")),
                         "Poppler and Tesseract are required for actual large scan OCR")
    def test_real_large_scan_uses_reader_control_and_removes_verified_stage_before_audio(self):
        pdf = self.pdf_with_attachment(
            self.scan_pdf(("native", "Different page"), ("mixed", "SCAN ON SELECTED PAGE")), 17 * 1024 * 1024,
        )
        self.assertGreater(len(pdf), 16 * 1024 * 1024)
        self.assertLess(len(pdf), MAX_READ_ALOUD_PDF_BYTES)
        document = self.document("large-scan.pdf", pdf)
        with patch("app.reader_routes._verified_bytes", side_effect=AssertionError("must not re-materialize scans")):
            reader = self.client.get(f"/documents/reader/{document['document_id']}")
        self.assertEqual(200, reader.status_code)
        body = BeautifulSoup(reader.data, "html.parser")
        controls = body.select_one("[data-reader-read-aloud]")
        version = body.select_one("[data-document-reader]")["data-document-version"]
        self.assertIn("64 MiB", controls["data-speech-pdf-too-large"])
        stage_paths = []
        from app.reader_routes import pdf_page_has_images, pdf_page_text, recognize_pdf_page

        def track(function):
            def observed(path, *args):
                self.assertEqual(len(pdf), path.stat().st_size)
                if os.name != "nt":
                    self.assertEqual(0o600, path.stat().st_mode & 0o777)
                    self.assertEqual(0o700, path.parent.stat().st_mode & 0o777)
                stage_paths.append(path)
                return function(path, *args)
            return observed

        piper_model = os.environ.get("SIMPLEOFFICE_TEST_PIPER_MODEL")
        real_piper = piper_model and shutil.which("piper") and Path(piper_model).is_file()

        def after_stage(text, voice, directory, *, model, document_root=None):
            self.assertEqual(1, len(set(stage_paths)))
            self.assertFalse(stage_paths[0].parent.exists())
            if real_piper:
                self.spoken.append(text)
                self.temp_dirs.append(Path(directory))
                return render_tts(text, voice, directory, model=piper_model)
            return self.render_wave(text, voice, directory, model=model)

        with patch("app.reader_routes.pdf_page_text", side_effect=track(pdf_page_text)), \
                patch("app.reader_routes.pdf_page_has_images", side_effect=track(pdf_page_has_images)), \
                patch("app.reader_routes.recognize_pdf_page", side_effect=track(recognize_pdf_page)), \
                patch(self.speech_patch, side_effect=after_stage):
            result = self.client.post(controls["data-speech-ocr-url"], json={
                "page": 2, "document_version": version,
            }, headers={"X-CSRF-Token": self.csrf})
        self.assert_private_audio(result)
        with wave.open(io.BytesIO(result.data), "rb") as audio:
            self.assertGreater(audio.getnframes(), 500 if real_piper else 100)
        self.assertEqual(3, len(stage_paths))
        self.assertEqual(["Native heading SCAN ON SELECTED PAGE"], self.spoken)
        self.assertEqual(pdf, (self.root / document["last_path"]).read_bytes())

    def test_actual_pdf_above_64_mib_rejected_before_storage_copy_or_tools(self):
        fixture = self.pdf_with_attachment(self.pdf(False), MAX_READ_ALOUD_PDF_BYTES)
        self.assertGreater(len(fixture), MAX_READ_ALOUD_PDF_BYTES)
        document = self.document("above-limit.pdf", fixture)
        del fixture
        storage = storage_for(self.root, "admin")
        with patch("app.reader_routes.storage_for", return_value=storage), \
                patch.object(storage, "copy_verified_to") as copy, \
                patch("app.reader_routes.pdf_page_text") as extract, patch(self.speech_patch) as piper:
            for result in (self.post_ocr(document), self.post(document)):
                self.assertEqual(413, result.status_code)
                self.assertEqual("document_too_large", result.get_json()["error"])
                self.assertEqual("private, no-store", result.headers["Cache-Control"])
        copy.assert_not_called()
        extract.assert_not_called()
        piper.assert_not_called()

    def test_invalid_or_incomplete_storage_never_reaches_poppler_or_leaves_stage(self):
        pdf = self.pdf()
        document = self.document("ordinary.pdf", pdf)
        metadata = StoredObject(
            object_id=LogicalObjectId(document["document_id"]), location=StorageLocation(document["last_path"]),
            version="version", size=len(pdf),
        )
        provisional = OperationResult.failure(ErrorCode.INTEGRITY_ERROR, "fixture")
        success = OperationResult.success(metadata)
        cases = (
            (pdf + b"unexpected", success, len(pdf) + 5, "document_too_large", 413),
            (pdf + b"x", success, len(pdf) + 5, "document_changed", 409),
            (b"x" + pdf[1:], success, len(pdf), "document_changed", 409),
            (pdf, provisional, len(pdf), "document_unavailable", 404),
        )
        for data, copy_result, cap, code, status in cases:
            paths = []
            def copy(_object, target):
                with patch.object(target.stream, "write", wraps=target.stream.write) as written:
                    paths.append(Path(target.stream.name))
                    try:
                        target.write(data)
                    except ValueError:
                        written.assert_not_called()
                        return OperationResult.failure(ErrorCode.INVALID_INPUT, "fixture writer rejected data")
                return copy_result

            fake = SimpleNamespace(stat=Mock(return_value=success), copy_verified_to=Mock(side_effect=copy))
            with self.subTest(code=code), patch("app.reader_routes.storage_for", return_value=fake), \
                    patch("app.reader_routes.MAX_READ_ALOUD_PDF_BYTES", cap), \
                    patch("app.reader_routes.pdf_page_text") as extract, patch(self.speech_patch) as piper:
                result = self.post_ocr(document)
                self.assertEqual(status, result.status_code)
                self.assertEqual(code, result.get_json()["error"])
                self.assertEqual("private, no-store", result.headers["Cache-Control"])
                extract.assert_not_called()
                piper.assert_not_called()
                self.assertEqual(1, len(paths))
                self.assertFalse(paths[0].parent.exists())

    @unittest.skipUnless(shutil.which("pdftotext"), "Poppler is required for actual PDF extraction")
    def test_reader_and_speech_stage_use_v2_authority_without_plaintext_projection(self):
        document = self.document("v2-native.pdf", self.pdf())
        backup = self.root.parent / "backup"
        create_migration_backup(self.root, backup)
        transfer_legacy_documents(self.root, backup)
        prepare_shadow(self.root, apply=True, acknowledge_local_plaintext=True)
        activate_v2(self.root, apply=True, acknowledge_local_plaintext=True)
        (self.root / document["last_path"]).unlink()
        reader = self.client.get(f"/documents/reader/{document['document_id']}")
        self.assertEqual(200, reader.status_code)
        body = BeautifulSoup(reader.data, "html.parser")
        controls = body.select_one("[data-reader-read-aloud]")
        with patch(self.speech_patch, side_effect=self.render_wave):
            result = self.client.post(controls["data-speech-url"], json={
                "page": 2, "document_version": body.select_one("[data-document-reader]")["data-document-version"],
            }, headers={"X-CSRF-Token": self.csrf})
        self.assert_private_audio(result)
        self.assertEqual(["Second unique page"], self.spoken)

    @unittest.skipUnless(shutil.which("pdftoppm") and shutil.which("tesseract"), "Local OCR tools needed")
    def test_selected_ocr_turn_recovers_sideways_pixels_without_rewriting_pdf(self):
        try:
            font = ImageFont.truetype("DejaVuSans.ttf", 64)
        except OSError:
            self.skipTest("Fixture font not installed")
        with Image.new("RGB", (1150, 280), "white") as raster:
            ImageDraw.Draw(raster).text((70, 50), "CAMERA INVOICE", font=font, fill="black")
            with raster.transpose(Image.Transpose.ROTATE_90) as sideways:
                output = io.BytesIO()
                writer = canvas.Canvas(output, pagesize=(140, 575))
                writer.drawImage(ImageReader(sideways), 0, 0, 140, 575)
                writer.save()
        source = output.getvalue()
        self.assertEqual(0, PdfReader(io.BytesIO(source)).pages[0].rotation)
        document = self.document("synthetic-sideways-scan.pdf", source)
        html = self.client.get(f'/documents/reader/{document["document_id"]}')
        dom = BeautifulSoup(html.data, "html.parser")
        self.assertEqual(["0", "90", "270"], [
            option["value"] for option in dom.select("[data-speech-rotation] option")
        ])
        controls = dom.select_one("[data-reader-read-aloud]")
        ocr = controls["data-speech-ocr-url"]
        args = {"page": 1, "document_version": reader_version(document), "ocr_clockwise": 90}
        headers = {"X-CSRF-Token": self.csrf}
        with patch(self.speech_patch, side_effect=self.render_wave):
            self.assertEqual(403, self.client.post(ocr, json=args).status_code)
            native = self.client.post(controls["data-speech-url"], json=args, headers=headers)
            self.assertEqual(400, native.status_code)
            self.assertEqual("invalid_request", native.get_json()["error"])
            for angle in (True, 45, 180, "90"):
                with self.subTest(angle=angle):
                    invalid = self.client.post(ocr, json=dict(args, ocr_clockwise=angle), headers=headers)
                    self.assertEqual(400, invalid.status_code)
                    self.assertEqual("invalid_rotation", invalid.get_json()["error"])
                    self.assertEqual("private, no-store", invalid.headers["Cache-Control"])
            self.assertFalse(self.spoken)
            result = self.client.post(ocr, json=args, headers=headers)
        self.assert_private_audio(result)
        self.assertIn("CAMERA INVOICE", self.spoken[0])
        self.assertEqual(source, (self.root / document["last_path"]).read_bytes())

    def test_pdf_preparation_timeout_and_unavailable_space_are_distinct_private_errors(self):
        document = self.document("ordinary.pdf", self.pdf())
        with patch("app.reader_routes.pdf_page_text") as extract, patch(self.speech_patch) as piper:
            with patch("app.reader_speech_text._PDF_STAGE_SECONDS", 0):
                timeout = self.post_ocr(document)
            with patch("app.reader_speech_text.tempfile.TemporaryDirectory", side_effect=OSError("fixture")):
                unavailable = self.post_ocr(document)
        for result, code in ((timeout, "pdf_source_timeout"), (unavailable, "pdf_stage_unavailable")):
            self.assertEqual(503, result.status_code)
            self.assertEqual(code, result.get_json()["error"])
            self.assertEqual("private, no-store", result.headers["Cache-Control"])
        extract.assert_not_called()
        piper.assert_not_called()

    def test_ocr_access_version_source_size_and_pdf_type_fail_before_extraction(self):
        document = self.document("ordinary.pdf", self.pdf(False))
        private = self.document("private.pdf", self.pdf() + b"\n% other")
        text = self.document("not-a-pdf.txt", b"Cannot OCR this")
        self.store.update_metadata(private["document_id"], author="admin", attributes={
            "chat_attachment": {"visibility": "chat", "allowed_local_users": ["another-member"]},
        })
        with patch("app.reader_routes.pdf_page_text") as extract, patch("app.reader_routes.recognize_pdf_page") as ocr:
            self.assertEqual(403, self.post_ocr(document, csrf=False).status_code)
            self.assertEqual(409, self.post_ocr(document, version="sha256:stale:v1").status_code)
            self.assertEqual(404, self.post_ocr(text).status_code)
            with patch("app.reader_routes.MAX_READ_ALOUD_PDF_BYTES", 5):
                self.assertEqual(413, self.post_ocr(document).status_code)
            self.login("limited")
            self.assertEqual(403, self.post_ocr(document).status_code)
            self.login("member")
            self.assertEqual(404, self.post_ocr(private).status_code)
        extract.assert_not_called()
        ocr.assert_not_called()

    def test_android_reader_recognizes_an_explicit_mixed_page_without_poppler(self):
        pdf = self.scan_pdf(("native", "Other page title"), ("mixed", "SCANNED BODY"),
                            ("scan", "AFTER THE SELECTED PAGE"), ("scan", ""))
        doc = self.document("reader-android-offline.pdf", pdf)
        calls = []

        def on_device(fd, page, clockwise):
            # The callback receives only the staged descriptor and selected page.
            with os.fdopen(os.dup(fd), "rb") as staging:
                self.assertEqual(pdf, staging.read())
            calls.append((page, clockwise))
            if page == 4:
                return ("ok", "")
            return ("ok", "Native heading\nSCANNED BODY")

        with patch("app.reader_speech_text.shutil.which", return_value=None), \
                patch("app.android_pdf_ocr._recognizer", on_device), \
                patch("app.reader_routes.recognize_pdf_page") as desktop, \
                patch("app.reader_routes.pdf_page_has_images") as images, \
                patch(self.speech_patch, side_effect=self.render_wave):
            self.assert_private_audio(self.post(doc, page=2))
            self.assertEqual(["Native heading"], self.spoken)
            self.assertEqual([], calls)
            self.assertEqual(409, self.post_ocr(doc, page=2, version="sha256:stale:v1").status_code)
            self.assertEqual(403, self.post_ocr(doc, page=2, csrf=False).status_code)
            self.assertEqual(404, self.post_ocr(doc, page=999).status_code)
            self.assertEqual([], calls)
            selected = self.client.post(self.ocr_route(doc), json={
                "page": 2, "document_version": reader_version(doc), "ocr_clockwise": 90,
            }, headers={"X-CSRF-Token": self.csrf})
            self.assert_private_audio(selected)
            self.assertEqual(1, self.spoken[-1].count("Native heading"))
            self.assertIn("SCANNED BODY", self.spoken[-1])
            self.assertNotIn("Other page", self.spoken[-1])
            self.assertEqual([(2, 90)], calls)
            blank = self.post_ocr(doc, page=4)
            self.assertEqual((422, "ocr_no_text"), (blank.status_code, blank.get_json()["error"]))
        desktop.assert_not_called()
        images.assert_not_called()
        self.assertEqual(pdf, (self.root / doc["last_path"]).read_bytes())

    def test_portable_reader_retains_selectable_text_if_native_ocr_finds_no_text(self):
        doc = self.document("reader-native-fallback.pdf", self.pdf())
        with patch("app.reader_speech_text.shutil.which", return_value=None), \
                patch("app.android_pdf_ocr._recognizer", return_value=("ok", "")) as callback, \
                patch(self.speech_patch, side_effect=self.render_wave):
            self.assert_private_audio(self.post_ocr(doc, page=2))
        self.assertEqual(["Second unique page"], self.spoken)
        callback.assert_called_once()

    def test_local_ocr_tools_and_deadline_have_fixed_private_errors(self):
        document = self.document("ordinary.pdf", self.pdf(False))
        with patch("app.reader_routes.pdf_page_text", return_value=""), patch(self.speech_patch) as piper:
            with patch("app.reader_page_ocr.shutil.which", return_value=None):
                unavailable = self.post_ocr(document)
            with patch("app.reader_page_ocr.shutil.which", side_effect=lambda name: name), \
                    patch("app.reader_page_ocr._OCR_TIMEOUT_SECONDS", 0):
                timeout = self.post_ocr(document)
        for response, expected in ((unavailable, "ocr_unavailable"), (timeout, "ocr_timeout")):
            self.assertEqual(503, response.status_code)
            self.assertEqual(expected, response.get_json()["error"])
            self.assertEqual("private, no-store", response.headers["Cache-Control"])
        piper.assert_not_called()

    def test_guards_reject_permission_csrf_stale_and_client_text_before_render(self):
        document = self.document("ordinary.txt", b"not submitted by the browser")
        private = self.document("private.txt", b"only a named room member")
        self.store.update_metadata(private["document_id"], author="admin", attributes={
            "chat_attachment": {"visibility": "chat", "allowed_local_users": ["another-member"]},
        })
        with patch(self.speech_patch) as renderer:
            self.assertEqual(403, self.post(document, csrf=False).status_code)
            self.assertEqual(409, self.post(document, version="sha256:stale:v1").status_code)
            injected = self.client.post(self.route(document), json={
                "page": 1, "document_version": reader_version(document), "text": "not permitted",
            }, headers={"X-CSRF-Token": self.csrf})
            self.assertEqual(400, injected.status_code)
            long = self.client.post(self.route(document), data=b" " * 1025, content_type="application/json",
                                    headers={"X-CSRF-Token": self.csrf})
            self.assertEqual(413, long.status_code)
            self.login("limited")
            self.assertEqual(403, self.post(document).status_code)
            self.login("member")
            self.assertEqual(404, self.post(private).status_code)
        renderer.assert_not_called()

    def test_changed_source_or_revoked_visibility_is_rechecked_before_audio_leaves_server(self):
        changed = self.document("changes.txt", b"First draft")
        revoked = self.document("revoked.txt", b"Currently readable")
        self.login("member")

        def render_then_change(text, voice, directory, *, model, document_root=None):
            generated = self.render_wave(text, voice, directory, model=model, document_root=document_root)
            record = self.store.get_document(changed["document_id"])
            record["version_number"] += 1
            self.store._save_document(record)
            return generated

        def render_then_revoke(text, voice, directory, *, model, document_root=None):
            generated = self.render_wave(text, voice, directory, model=model, document_root=document_root)
            record = self.store.get_document(revoked["document_id"])
            record["attributes"]["chat_attachment"] = {"visibility": "chat", "allowed_local_users": ["elsewhere"]}
            self.store._save_document(record)
            return generated

        for document, rendering, expected in ((changed, render_then_change, 409), (revoked, render_then_revoke, 404)):
            with self.subTest(status=expected), patch(self.speech_patch, side_effect=rendering):
                result = self.post(document)
                self.assertEqual(expected, result.status_code)
                self.assertEqual("private, no-store", result.headers["Cache-Control"])
                self.assertFalse(result.data.startswith(b"RIFF"))
        self.assertEqual(2, len(self.temp_dirs))
        self.assertTrue(all(not path.exists() for path in self.temp_dirs))

    def test_document_size_rejected_before_piper_and_timeout_returns_no_data(self):
        document = self.document("bounded.txt", b"This is an ordinary test.")
        with patch("app.reader_routes.MAX_READ_ALOUD_TEXT_BYTES", 5), patch(self.speech_patch) as renderer:
            self.assertEqual(413, self.post(document).status_code)
        renderer.assert_not_called()
        with patch(self.speech_patch, side_effect=TimeoutError):
            failed = self.post(document)
        self.assertEqual(503, failed.status_code)
        self.assertEqual("private, no-store", failed.headers["Cache-Control"])
        self.assertNotIn(b"This is an ordinary test.", failed.data)

    def test_long_txt_reaches_last_bounded_section_by_next_or_direct_link(self):
        line = "Jeden Morgen geht Jörg am Ufer entlang.\n"
        normalized = line * 128 + "Letzter Satz am Ufer."
        source = ("\ufeff" + normalized.replace("\n", "\r\n")).encode()
        document = self.document("long-notes.txt", source)
        initial = f"/documents/reader/{document['document_id']}/text"

        def get_page(url):
            result = self.client.get(url)
            self.assertEqual(200, result.status_code)
            return BeautifulSoup(result.data, "html.parser")

        page = get_page(initial)
        last_url = page.select_one("[data-text-last-section]")["href"]
        parts = []
        while True:
            parts.append(page.select_one("main pre").get_text())
            current = page.select_one("a[rel=next]")
            if current is None:
                break
            page = get_page(current["href"])
        self.assertGreater(len(parts), 2)
        self.assertEqual(normalized, "".join(parts))
        self.assertLessEqual(max(map(len, parts)), MAX_READ_ALOUD_TEXT_SECTION_CHARS)
        last_page = get_page(last_url)
        self.assertEqual(parts[-1], last_page.select_one("main pre").get_text())
        self.assertEqual(str(len(parts)), last_page.select_one("[data-reader-position]")["value"])
        version = last_page.select_one("[data-document-reader]")["data-document-version"]
        with patch(self.speech_patch, side_effect=self.render_wave):
            self.assert_private_audio(self.post(document, page=len(parts), version=version))
        self.assertEqual([" ".join(parts[-1].split())], self.spoken)
        self.assertEqual(source, (self.root / document["last_path"]).read_bytes())


    def test_busy_or_timed_out_speech_can_be_retried_without_changing_source(self):
        from app.private_read_aloud import _slots

        text = "Eine lokale Probe. Nach der Wartezeit geht es weiter."
        document = self.document("speech-retry.txt", text.encode("utf-8"))
        path = f"/documents/reader/{document['document_id']}/text"
        for language, busy, timeout in (
            ("de", "gerade ausgelastet", "zu lange gebraucht"),
            ("en", "is busy", "took too long"),
        ):
            with self.client.session_transaction() as session:
                session["simpleoffice_language"] = language
            view = self.client.get(path)
            self.assertEqual(200, view.status_code)
            player = BeautifulSoup(view.data, "html.parser").select_one("[data-reader-read-aloud]")
            self.assertIn(busy, player["data-speech-busy"])
            self.assertIn(timeout, player["data-speech-timeout"])

        with _slots, _slots, patch(self.speech_patch) as render:
            unavailable = self.post(document)
        render.assert_not_called()
        self.assertEqual((503, {"error": "read_aloud_busy"}),
                         (unavailable.status_code, unavailable.get_json()))
        with patch(self.speech_patch, side_effect=TimeoutError("synthetic renderer deadline")):
            late = self.post(document)
        self.assertEqual((503, {"error": "read_aloud_timeout"}), (late.status_code, late.get_json()))
        for refused in (unavailable, late):
            self.assertEqual("private, no-store", refused.headers["Cache-Control"])
            self.assertNotIn(text.encode(), refused.data)

        model = os.environ.get("SIMPLEOFFICE_TEST_PIPER_MODEL")
        real = model and shutil.which("piper") and Path(model).is_file()
        if real:
            with patch("app.private_read_aloud.configured_piper_model", return_value=model), \
                    patch(self.speech_patch, wraps=render_tts) as synthesize:
                recovered = self.post(document)
            self.assertEqual(text, synthesize.call_args.args[0])
            self.assertFalse(Path(synthesize.call_args.args[2]).exists())
            self.assertEqual(200, recovered.status_code)
            self.assertEqual("private, no-store", recovered.headers["Cache-Control"])
            with wave.open(io.BytesIO(recovered.data), "rb") as audio:
                self.assertGreater(audio.getnframes(), 1000)
                self.assertTrue(any(audio.readframes(audio.getnframes())))
        else:
            with patch(self.speech_patch, side_effect=self.render_wave):
                self.assert_private_audio(self.post(document))
        sources = list(self.root.rglob("*.txt"))
        self.assertEqual([text.encode()], [source.read_bytes() for source in sources])


class ReaderSpeechJavascriptTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js is required")
    def test_same_origin_playback_and_cancellation(self):
        result = subprocess.run([shutil.which("node"), "--test",
                                 str(Path(__file__).with_name("reader_read_aloud.test.cjs"))],
                                capture_output=True, text=True, check=False, timeout=20)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
