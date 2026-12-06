"""Photo OCR preview and read-aloud integration regressions."""
from __future__ import annotations

import io
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from bs4 import BeautifulSoup
from PIL import Image

from app import app
from app.photo_preview_speech import inline_photo_eligible
from app.settings_store import SettingsStore
import tests.test_reader_read_aloud as reader_tests


class PhotoPreviewReadAloudTests(unittest.TestCase):
    def setUp(self):
        reader_tests.ReaderReadAloudTests.setUp(self)

    login = reader_tests.ReaderReadAloudTests.login
    render_wave = reader_tests.ReaderReadAloudTests.render_wave
    document = reader_tests.ReaderReadAloudTests.document
    assert_private_audio = reader_tests.ReaderReadAloudTests.assert_private_audio
    csrf = reader_tests.ReaderReadAloudTests.csrf
    speech_patch = reader_tests.ReaderReadAloudTests.speech_patch

    def _photo_ocr_fixture(self):
        image = io.BytesIO()
        Image.new("RGB", (20, 12), "white").save(image, format="PNG")
        row = self.document("phone-ocr-fixture.png", image.getvalue())
        row = self.store.get_document(row["document_id"])
        row.update(ocr_text="Nur erkannter Text aus dem Testfoto.",
                   image_analysis={"source_sha256": row["sha256"], "format": "PNG", "width": 20,
                                   "height": 12, "ocr_status": "completed", "exif": {}},
                   preview={"status": "pending"})
        self.store._save_document(row)
        return row, f"/documents/{row['document_id']}"

    def test_photo_detail_shows_verified_image_and_reads_saved_ocr_offline(self):
        row, url = self._photo_ocr_fixture()
        stored = SimpleNamespace(size=100, version=row["sha256"])
        self.assertTrue(inline_photo_eligible(row, stored))
        html = BeautifulSoup(self.client.get(url).data, "html.parser")
        raster = self.client.get(html.select_one("img[src$='/photo-preview']")["src"])
        self.assertEqual(200, raster.status_code)
        self.assertEqual("image/png", raster.content_type)
        self.assertEqual("private, no-store", raster.headers["Cache-Control"])
        self.assertTrue(raster.data.startswith(b"\x89PNG"))
        speech = html.select_one("[data-reader-read-aloud]")["data-speech-url"]
        version = html.select_one("[data-speech-section-picker]")["data-document-version"]
        payload = {"page": 1, "document_version": version}
        headers = {"X-CSRF-Token": self.csrf}

        def device(text, language, path, voice, rate, pitch):
            self.render_wave(text, "android", path.parent, model=None).rename(path)
            return True

        SettingsStore(self.root).save({"media": {"android_private_speech": True}}, "admin")
        with patch.dict(app.config, ANDROID_PRIVATE_SPEECH=device):
            self.assertEqual(403, self.client.post(speech, json=payload).status_code)
            self.assertEqual(400, self.client.post(speech, json={**payload, "text": "external"}, headers=headers).status_code)
            self.assert_private_audio(self.client.post(speech, json=payload, headers=headers))
            self.assertEqual([row["ocr_text"]], self.spoken)
            row = self.store.get_document(row["document_id"])
            row["ocr_text"] = "Neu erkannt, dieselben Pixel."
            self.store._save_document(row)
            self.assertEqual(409, self.client.post(speech, json=payload, headers=headers).status_code)
        self.assertEqual(1, len(self.spoken))
        self.login("limited")
        self.assertEqual(403, self.client.post(speech, json=payload, headers=headers).status_code)
        self.assertEqual(403, self.client.get(f"{url}/photo-preview").status_code)

    def test_inline_photo_fallback_hides_oversized_or_stale_image_metadata(self):
        row, url = self._photo_ocr_fixture()
        for field, value, size, version in (
            ("size", None, 8 * 1024 * 1024 + 1, row["sha256"]),
            ("width", 16_000_001, 100, row["sha256"]),
            ("source_sha256", "0" * 64, 100, row["sha256"]),
            ("version", None, 100, "0" * 64),
        ):
            with self.subTest(field=field):
                changed = self.store.get_document(row["document_id"])
                if field != "size" and field != "version":
                    changed["image_analysis"][field] = value
                self.store._save_document(changed)
                self.assertFalse(inline_photo_eligible(changed, SimpleNamespace(size=size, version=version)))
                if field in {"width", "source_sha256"}:
                    html = BeautifulSoup(self.client.get(url).data, "html.parser")
                    self.assertIsNone(html.select_one("img[src$='/photo-preview']"))

    def test_inline_photo_fallback_rejects_corrupt_bytes_even_with_matching_metadata(self):
        row = self.document("corrupt-photo.png", b"not a PNG image")
        row = self.store.get_document(row["document_id"])
        row["image_analysis"] = {
            "source_sha256": row["sha256"], "format": "PNG",
            "width": 20, "height": 12,
        }
        self.store._save_document(row)
        url = f"/documents/{row['document_id']}"

        html = BeautifulSoup(self.client.get(url).data, "html.parser")
        self.assertIsNone(html.select_one("img[src$='/photo-preview']"))
        self.assertEqual(415, self.client.get(f"{url}/photo-preview").status_code)

    def test_photo_ocr_does_not_read_changed_original_without_rescan(self):
        row, url = self._photo_ocr_fixture()
        html = BeautifulSoup(self.client.get(url).data, "html.parser")
        speech = html.select_one("[data-reader-read-aloud]")["data-speech-url"]
        version = html.select_one("[data-speech-section-picker]")["data-document-version"]
        (self.root / row["last_path"]).write_bytes(b"replaced without indexing")
        with patch(self.speech_patch, side_effect=AssertionError("Unverified OCR cannot be spoken")):
            response = self.client.post(speech, json={"page": 1, "document_version": version},
                                        headers={"X-CSRF-Token": self.csrf})
        self.assertIn(response.status_code, (404, 409))
