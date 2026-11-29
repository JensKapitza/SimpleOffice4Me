"""The embedded PDF OCR callback accepts a live private descriptor, not a path."""
from pathlib import Path
import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from app import android_pdf_ocr
from app.private_read_aloud import ReadAloudError


class AndroidPdfOcrTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.pdf = Path(temporary.name) / "authorized-stage.pdf"
        self.pdf.write_bytes(b"%PDF-synthetic descriptor fixture")
        self.addCleanup(setattr, android_pdf_ocr, "_recognizer", android_pdf_ocr._recognizer)

    def test_descriptor_alive_only_during_callback_and_source_unmodified(self):
        original = self.pdf.read_bytes()
        descriptor = None

        def native(fd, page, rotation):
            nonlocal descriptor
            self.assertIs(type(fd), int)
            self.assertEqual((3, 270), (page, rotation))
            self.assertEqual(original, os.read(fd, len(original)))
            descriptor = fd
            return ("ok", "  recognized sample  ")

        android_pdf_ocr.register_recognizer(native)
        self.assertTrue(android_pdf_ocr.configured())
        self.assertEqual("recognized sample", android_pdf_ocr.recognize(self.pdf, 3, clockwise=270))
        self.assertIsNotNone(descriptor)
        with self.assertRaises(OSError):
            os.fstat(descriptor)
        self.assertEqual(original, self.pdf.read_bytes())

    def test_errors_do_not_send_document_names_or_native_details(self):
        def failed(*_):
            raise RuntimeError("test-only path details")
        for callback, expected in (
            (lambda *_: ("timeout", ""), ("ocr_timeout", 503)),
            (lambda *_: ("busy", ""), ("ocr_unavailable", 503)),
            (lambda *_: ("unavailable", ""), ("ocr_unavailable", 503)),
            (lambda *_: ("failed", "test-only path details"), ("ocr_render_failed", 422)),
            (lambda *_: ("ok", "   "), ("ocr_no_text", 422)),
            (failed, ("ocr_unavailable", 503)),
        ):
            with self.subTest(expected=expected):
                android_pdf_ocr.register_recognizer(callback)
                with self.assertRaises(ReadAloudError) as caught:
                    android_pdf_ocr.recognize(self.pdf, 1)
                self.assertEqual(expected, (caught.exception.code, caught.exception.status))
                self.assertNotIn("test-only", str(caught.exception))

    def test_limits_before_native_and_utf8_afterward(self):
        with patch.object(android_pdf_ocr, "MAX_READ_ALOUD_PDF_BYTES", 1):
            android_pdf_ocr.register_recognizer(lambda *_: self.fail("oversized PDF was rendered"))
            with self.assertRaises(ReadAloudError) as caught:
                android_pdf_ocr.recognize(self.pdf, 1)
            self.assertEqual(("document_too_large", 413), (caught.exception.code, caught.exception.status))
        android_pdf_ocr.register_recognizer(lambda *_: ("ok", "äö"))
        with patch.object(android_pdf_ocr, "MAX_PDF_STDOUT_BYTES", 3), self.assertRaises(ReadAloudError) as caught:
            android_pdf_ocr.recognize(self.pdf, 1)
        self.assertEqual(("too_much_text", 413), (caught.exception.code, caught.exception.status))

    def test_rejects_invalid_page_and_rotation_without_invoking_native(self):
        android_pdf_ocr.register_recognizer(lambda *_: self.fail("invalid request was rendered"))
        for page, clockwise, code in ((False, 0, "invalid_page"), (10001, 0, "invalid_page"),
                                      (1, True, "invalid_rotation"), (1, 45, "invalid_rotation")):
            with self.subTest(page=page, clockwise=clockwise), self.assertRaises(ReadAloudError) as caught:
                android_pdf_ocr.recognize(self.pdf, page, clockwise=clockwise)
            self.assertEqual(code, caught.exception.code)
