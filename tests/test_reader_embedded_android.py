"""Reader regression: embedded Android has no standalone Python interpreter."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from app import android_pdf_ocr, reader_routes, reader_speech_text
from app.private_read_aloud import ReadAloudError


class EmbeddedAndroidReaderTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.source = Path(temporary.name) / "verified-stage.pdf"
        self.source.write_bytes(b"%PDF-1.7\nSynthetic descriptor fixture")
        platform = SimpleNamespace(getandroidapilevel=lambda: 35)
        self.start_patch(reader_routes, "sys", platform)
        self.python = self.start_patch(
            reader_speech_text, "_python_pdf_page_text",
            side_effect=AssertionError("Embedded runtime must not launch Python"),
        )
        self.which = self.start_patch(reader_speech_text.shutil, "which", return_value=None)
        self.recognizer = self.start_patch(
            android_pdf_ocr, "_recognizer", return_value=("ok", "Selected page\nSelected page"),
        )
        self.start_patch(android_pdf_ocr, "_text_extractor", None)
        self.desktop = self.start_patch(reader_routes, "recognize_pdf_page")
        self.images = self.start_patch(reader_routes, "pdf_page_has_images")

    def start_patch(self, obj, name, *args, **kwargs):
        patcher = patch.object(obj, name, *args, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def read(self, *, allow_ocr=True):
        return reader_routes._speech_pdf_page(
            self.source, 2, "de", allow_ocr=allow_ocr, clockwise=90,
        )

    def assert_error(self, code, status, *, allow_ocr=True):
        with self.assertRaises(ReadAloudError) as caught:
            self.read(allow_ocr=allow_ocr)
        self.assertEqual((code, status), (caught.exception.code, caught.exception.status))

    def test_explicit_ocr_works_without_standalone_extractor(self):
        import os

        original = self.source.read_bytes()

        def recognize(fd, page, clockwise):
            self.assertEqual(original, os.read(fd, len(original)))
            self.assertEqual((2, 90), (page, clockwise))
            return ("ok", "Selected page\nSelected page")

        self.recognizer.side_effect = recognize
        self.assertEqual("Selected page\nSelected page", self.read())
        self.recognizer.assert_called_once()
        self.python.assert_not_called()
        self.desktop.assert_not_called()
        self.images.assert_not_called()
        self.assertEqual(original, self.source.read_bytes())

    def test_text_only_does_not_silently_run_ocr(self):
        self.assert_error("pdf_extractor_unavailable", 503, allow_ocr=False)
        self.recognizer.assert_not_called()
        self.python.assert_not_called()

    def test_native_text_uses_live_descriptor_and_never_ocr_in_text_mode(self):
        import os

        original = self.source.read_bytes()

        def extract(fd, page):
            self.assertEqual(2, page)
            self.assertEqual(original, os.read(fd, len(original)))
            return ("ok", "Selected page")

        android_pdf_ocr.register_text_extractor(extract)
        self.assertEqual("Selected page\n", self.read(allow_ocr=False))
        self.recognizer.assert_not_called()
        self.python.assert_not_called()

    def test_native_text_and_explicit_ocr_are_combined(self):
        android_pdf_ocr.register_text_extractor(lambda *_: ("ok", "Selected page"))
        self.recognizer.return_value = ("ok", "Selected page\nScanned line")
        self.assertEqual("Selected page\nScanned line", self.read())
        self.recognizer.assert_called_once()

    def test_empty_native_text_is_not_ocr_without_explicit_request(self):
        android_pdf_ocr.register_text_extractor(lambda *_: ("ok", ""))
        self.assertEqual("", self.read(allow_ocr=False))
        self.recognizer.assert_not_called()
        self.assertTrue(self.read())

    def test_native_text_errors_do_not_start_ocr(self):
        for native_status, code, http in (
            ("timeout", "read_aloud_timeout", 503),
            ("busy", "read_aloud_timeout", 503),
            ("invalid_page", "invalid_page", 404),
            ("too_much_text", "too_much_text", 413),
            ("failed", "pdf_text_unavailable", 422),
        ):
            with self.subTest(status=native_status):
                android_pdf_ocr.register_text_extractor(lambda *_: (native_status, ""))
                self.assert_error(code, http)
        self.recognizer.assert_not_called()

    def test_older_android_keeps_explicit_ocr_fallback(self):
        android_pdf_ocr.register_text_extractor(lambda *_: ("unavailable", ""))
        self.assert_error("pdf_extractor_unavailable", 503, allow_ocr=False)
        self.assertTrue(self.read())
        self.recognizer.assert_called_once()

    def test_native_failure_is_not_swallowed(self):
        self.recognizer.return_value = ("timeout", "")
        self.assert_error("ocr_timeout", 503)
        self.python.assert_not_called()

    def test_other_extractor_errors_do_not_bypass_validation(self):
        self.which.return_value = "/synthetic/pdftotext"
        with patch.object(reader_speech_text, "bounded_tool_output") as run:
            for code, status in (
                ("invalid_page", 404), ("read_aloud_timeout", 503),
                ("pdf_text_unavailable", 422), ("too_much_text", 413),
            ):
                with self.subTest(code=code):
                    run.side_effect = ReadAloudError(code, status)
                    self.assert_error(code, status)
        self.recognizer.assert_not_called()

    def test_available_extractor_preserves_native_text_and_deduplication(self):
        self.which.return_value = "/synthetic/pdftotext"
        with patch.object(reader_speech_text, "bounded_tool_output", return_value=b"Selected page\n"):
            self.assertEqual("Selected page", self.read())
        self.recognizer.assert_called_once()
        self.python.assert_not_called()

    def test_desktop_unavailable_extractor_does_not_trigger_native_fallback(self):
        with patch.object(reader_routes, "sys", SimpleNamespace()):
            self.python.side_effect = ReadAloudError("pdf_extractor_unavailable", 503)
            self.assert_error("pdf_extractor_unavailable", 503)
        self.python.assert_called_once()
        self.recognizer.assert_not_called()

    def test_missing_sys_executable_is_reported_without_spawning(self):
        with patch.object(reader_speech_text, "sys", SimpleNamespace(executable="")):
            with self.assertRaises(ReadAloudError) as caught:
                reader_speech_text.pdf_page_text(self.source, 2)
        self.assertEqual("pdf_extractor_unavailable", caught.exception.code)
        self.python.assert_not_called()
