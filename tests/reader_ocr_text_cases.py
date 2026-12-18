"""Display-only OCR checks sharing the normal Reader HTTP fixture."""
from unittest.mock import patch

from app.reading_store import reader_version


class ReaderOcrTextCases:
    def test_pdf_ocr_text_is_private_and_does_not_require_or_invoke_a_voice(self):
        doc = self.document("ocr-preview.pdf", self.pdf())
        url = self.route(doc).removesuffix("/read-aloud") + "/pdf/ocr-text"
        locator = {"page": 2, "document_version": reader_version(doc), "ocr_clockwise": 90}
        headers = {"X-CSRF-Token": self.csrf}
        original = (self.root / doc["last_path"]).read_bytes()
        with patch("app.reader_routes.android_pdf_ocr.configured", return_value=True), \
                patch("app.reader_routes.android_pdf_ocr.recognize", return_value="Scanned <tag>\nSecond OCR line") as recognized, \
                patch("app.private_read_aloud._speech_choice", side_effect=AssertionError("No speech in text mode")):
            self.assertEqual(403, self.client.post(url, json=locator).status_code)
            self.assertEqual(409, self.client.post(url, json={**locator, "document_version": "sha256:stale:v1"},
                                                    headers=headers).status_code)
            self.assertEqual(413, self.client.post(url, json={**locator, "text": "x" * 1300},
                                                    headers=headers).status_code)
            recognized.assert_not_called()
            result = self.client.post(url, json=locator, headers=headers)
            self.assertEqual(200, result.status_code)
            self.assertEqual("text/plain; charset=utf-8", result.content_type)
            self.assertEqual("private, no-store", result.headers["Cache-Control"])
            self.assertEqual("no-referrer", result.headers["Referrer-Policy"])
            self.assertEqual("nosniff", result.headers["X-Content-Type-Options"])
            self.assertIn("Second unique page", result.get_data(as_text=True))
            self.assertIn("Scanned <tag>\nSecond OCR line", result.get_data(as_text=True))
            self.assertNotIn("First unique page", result.get_data(as_text=True))
            self.assertEqual(2, recognized.call_args.args[1])
            self.assertEqual({"clockwise": 90}, recognized.call_args.kwargs)
            self.login("limited")
            self.assertEqual(403, self.client.post(url, json=locator, headers=headers).status_code)
            recognized.assert_called_once()
        self.assertEqual(original, (self.root / doc["last_path"]).read_bytes())

    def test_pdf_ocr_text_can_offer_isbn_without_rerendering_or_saving(self):
        doc = self.document("ocr-isbn-preview.pdf", self.pdf())
        url = self.route(doc).removesuffix("/read-aloud") + "/pdf/ocr-text"
        locator = {"page": 2, "document_version": reader_version(doc)}
        headers = {"Accept": "application/json", "X-CSRF-Token": self.csrf}
        text = "ISBN 978-3-16-148410-0\nUngültig 978-3-16-148410-1"
        with patch("app.reader_routes.android_pdf_ocr.configured", return_value=True), \
                patch("app.reader_routes.android_pdf_ocr.recognize", return_value=text) as recognized:
            result = self.client.post(url, json=locator, headers=headers)
            self.assertEqual(200, result.status_code)
            self.assertEqual("private, no-store", result.headers["Cache-Control"])
            payload = result.get_json()
            self.assertIn(text, payload["text"])
            self.assertEqual(["9783161484100"], payload["isbns"])
            recognized.assert_called_once()
            self.login("limited")
            self.assertEqual(403, self.client.post(url, json=locator, headers=headers).status_code)
            recognized.assert_called_once()
