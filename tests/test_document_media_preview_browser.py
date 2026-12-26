"""Desktop/mobile browser regressions for authenticated document media previews."""
from __future__ import annotations

import importlib.util
import io
import re
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path

from PIL import Image
from werkzeug.serving import make_server

from app import app
from app import db as database
from app.document_store import DocumentStore
from app.preview_service import PreviewService


# Product UI renders English by default and German when the session pins
# ``simpleoffice_language`` to ``de``. Browser CI runs with a fresh session
# (English); assertions accept both locales without dropping the functional
# payload (fallback shown, no inline <pre>, truncation note).
_UNSUPPORTED_TEXT_RE = re.compile(r"(kein unterstützter UTF-8-Text|not supported UTF-8)")
_TRUNCATION_NOTE_RE = re.compile(r"300 (Zeilen|lines)")
_DOWNLOAD_ORIGINAL_RE = re.compile(r"(Download original file|Originaldatei herunterladen)")
_DOWNLOAD_PDF_RE = re.compile(r"(Download PDF|PDF herunterladen)")


@unittest.skipUnless(importlib.util.find_spec("playwright"), "Playwright browser extra is required")
class DocumentMediaPreviewBrowserTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.saved = {
            key: app.config.get(key)
            for key in ("DATABASE", "DOCUMENT_ROOT", "TESTING")
        }
        self.addCleanup(app.config.update, self.saved)
        self.root = Path(self.temp.name) / "documents"
        app.config.update(
            TESTING=True,
            DATABASE=str(Path(self.temp.name) / "users.sqlite"),
            DOCUMENT_ROOT=str(self.root),
        )
        with app.app_context():
            database.ensure_auth_database()
        client = app.test_client()
        client.post(
            "/auth/register",
            data={"username": "media-browser", "password": "media-preview-test-password"},
        )
        client.post(
            "/auth/login",
            data={"username": "media-browser", "password": "media-preview-test-password"},
        )
        cookie = client.get_cookie(app.config.get("SESSION_COOKIE_NAME", "session"))
        self.assertIsNotNone(cookie)
        self.cookie = cookie.value
        self.store = DocumentStore(self.root)
        self.store.initialize()
        self.documents = self._create_documents()
        self.server = make_server("127.0.0.1", 0, app, threaded=True)
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()
        self.addCleanup(self._stop_server)

    def _stop_server(self):
        self.server.shutdown()
        self.server_thread.join(timeout=5)

    def _add_document(self, relative_path: str, payload: bytes) -> dict:
        path = self.root / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        self.store._scan_file(path, force_hash=True)
        return self.store.get_document(path)

    def _create_documents(self) -> dict[str, dict]:
        video = self._add_document(
            "imports/very-long-folder-name/another-long-folder-name/recording.mp4",
            b"not-a-decodable-video",
        )
        audio = self._add_document("imports/recording.m4a", b"not-a-decodable-audio")
        pdf = self._add_document("imports/scanned.pdf", b"%PDF-1.7\nnot-a-complete-pdf")
        image_path = self.root / "imports/photo.png"
        image_path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (8, 6), "navy").save(image_path, format="PNG")
        self.store._scan_file(image_path, force_hash=True)
        image = self.store.get_document(image_path)
        preview = PreviewService(self.root).generate(image_path, image)
        self.assertEqual("ready", preview.get("status"))
        self.store.set_preview_metadata(image["document_id"], preview)
        inline_photo_path = self.root / "imports" / "photo-with-recognized-text.png"
        Image.new("RGB", (40, 24), "white").save(inline_photo_path, format="PNG")
        self.store._scan_file(inline_photo_path, force_hash=True)
        inline_photo = self.store.get_document(inline_photo_path)
        inline_photo.update(
            ocr_text="Recognized words from the test photo.",
            image_analysis={
                "source_sha256": inline_photo["sha256"],
                "format": "PNG",
                "width": 40,
                "height": 24,
                "ocr_status": "completed",
                "exif": {},
            },
            preview={"status": "pending"},
        )
        self.store._save_document(inline_photo)
        pending_photo_payload = io.BytesIO()
        Image.new("RGB", (7, 5), "lime").save(pending_photo_payload, format="PNG")
        pending_photo = self._add_document("imports/pending-photo.png", pending_photo_payload.getvalue())
        # The scanner normally computes verified dimensions immediately. Clear only
        # this synthetic row's analysis for the state before bounded inline display.
        pending_photo.pop("image_analysis", None)
        pending_photo["preview"] = {"status": "pending"}
        self.store._save_document(pending_photo)
        unknown = self._add_document("imports/archive.unknown", b"opaque payload")
        archive_payload = io.BytesIO()
        with zipfile.ZipFile(archive_payload, "w", zipfile.ZIP_DEFLATED) as archive_file:
            archive_file.writestr(
                "reports/<script>window.archivePreviewAttack=true</script>.txt",
                b"safe text member",
            )
            archive_file.writestr("../outside.txt", b"must not be listed")
        archive_document = self._add_document("imports/safe.zip", archive_payload.getvalue())
        archive_path = self.root / "imports" / "safe.zip"
        archive_preview = PreviewService(self.root).generate(archive_path, archive_document)
        self.assertEqual("ready", archive_preview.get("archive", {}).get("status"))
        self.store.set_preview_metadata(archive_document["document_id"], archive_preview)
        archive_document = self.store.get_document(archive_path)
        text = self._add_document(
            "imports/notes.md",
            b"# Plain text\n<script>window.previewAttack = true</script>",
        )
        html = self._add_document(
            "imports/untrusted.html",
            b"<script>window.htmlPreviewAttack = true</script><p>Not executable</p>",
        )
        svg = self._add_document(
            "imports/untrusted.svg",
            b'<svg xmlns="http://www.w3.org/2000/svg"><script>window.svgPreviewAttack = true</script></svg>',
        )
        binary_text = self._add_document("imports/binary.txt", b"\x00\xff\x00")
        invalid_text = self._add_document("imports/invalid-encoding.txt", b"\xff\xfe")
        large_text = self._add_document("imports/large.json", b"x" * (256 * 1024 + 1))
        long_text = self._add_document("imports/long.csv", b"row\n" * 301)
        return {
            "video": video,
            "audio": audio,
            "pdf": pdf,
            "image": image,
            "inline_photo": inline_photo,
            "pending_photo": pending_photo,
            "unknown": unknown,
            "archive": archive_document,
            "text": text,
            "html": html,
            "svg": svg,
            "binary_text": binary_text,
            "invalid_text": invalid_text,
            "large_text": large_text,
            "long_text": long_text,
        }

    def test_media_preview_controls_fallbacks_and_long_paths_on_desktop_and_mobile(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            scenarios = (
                (playwright.chromium, {}, "desktop"),
                (playwright.chromium, playwright.devices["Pixel 7"], "Android-sized Chromium"),
                (playwright.webkit, playwright.devices["iPhone 14"], "iPhone viewport"),
            )
            for browser_type, options, label in scenarios:
                with self.subTest(browser=label):
                    self._exercise_media_pages(browser_type, options, label)

    def _exercise_media_pages(self, browser_type, options, label: str):
        browser = browser_type.launch()
        context = browser.new_context(**options)
        context.add_cookies([{
            "name": app.config.get("SESSION_COOKIE_NAME", "session"),
            "value": self.cookie,
            "url": self.base_url,
        }])
        try:
            page = context.new_page()
            video_document = self.documents["video"]
            page.goto(f"{self.base_url}/documents/{video_document['document_id']}")
            panel = page.locator("#document-preview")
            player = panel.locator("video")
            self.assertTrue(player.is_visible(), f"video player is hidden at {label}")
            self.assertTrue(player.evaluate("node => node.controls && node.playsInline"))
            self.assertEqual("metadata", player.get_attribute("preload"))
            self.assertEqual("video/mp4", player.locator("source").get_attribute("type"))
            self.assertEqual(0, panel.locator("img").count())
            self.assertTrue(panel.get_by_role("link", name=_DOWNLOAD_ORIGINAL_RE).is_visible())
            breadcrumbs = page.locator("nav ol.breadcrumb")
            self.assertIn("very-long-folder-name", breadcrumbs.inner_text())
            self.assertLessEqual(
                breadcrumbs.evaluate("node => node.scrollWidth"),
                breadcrumbs.evaluate("node => node.clientWidth") + 1,
            )
            bounds = panel.bounding_box()
            viewport_width = page.evaluate("window.innerWidth")
            self.assertLessEqual(bounds["x"] + bounds["width"], viewport_width + 1)

            audio_document = self.documents["audio"]
            page.goto(f"{self.base_url}/documents/{audio_document['document_id']}")
            audio_panel = page.locator("#document-preview")
            audio_player = audio_panel.locator("audio[controls][preload='metadata']")
            self.assertTrue(audio_player.is_visible())
            self.assertEqual("audio/mp4", audio_player.locator("source").get_attribute("type"))
            self.assertEqual(0, audio_panel.locator("img").count())

            pdf_document = self.documents["pdf"]
            page.goto(f"{self.base_url}/documents/{pdf_document['document_id']}")
            pdf_panel = page.locator("#document-preview")
            self.assertTrue(pdf_panel.locator("iframe").is_visible())
            self.assertEqual(0, pdf_panel.locator("img").count())
            self.assertTrue(pdf_panel.get_by_role("link", name=_DOWNLOAD_PDF_RE).is_visible())

            image_document = self.documents["image"]
            page.goto(f"{self.base_url}/documents/{image_document['document_id']}")
            image = page.locator("#document-preview img")
            image.scroll_into_view_if_needed()
            image.evaluate("node => node.decode()")
            self.assertTrue(image.is_visible())
            self.assertGreater(image.evaluate("node => node.naturalWidth"), 0)

            inline_photo = self.documents["inline_photo"]
            page.goto(f"{self.base_url}/documents/{inline_photo['document_id']}")
            photo_panel = page.locator("#document-preview")
            photo = photo_panel.locator("img[src$='/photo-preview']")
            photo.scroll_into_view_if_needed()
            photo.evaluate("node => node.decode()")
            self.assertTrue(photo.is_visible(), f"original photo is hidden at {label}")
            self.assertGreater(photo.evaluate("node => node.naturalWidth"), 0)
            self.assertIn(
                "Recognized words from the test photo",
                photo_panel.locator("[data-text-preview-body]").inner_text(),
            )
            speech = page.locator("[data-reader-read-aloud]")
            self.assertTrue(speech.is_visible(), f"read-aloud controls are hidden at {label}")
            self.assertLessEqual(
                page.locator("main").evaluate("node => node.scrollWidth"),
                page.locator("main").evaluate("node => node.clientWidth") + 1,
                f"photo detail content overflows horizontally at {label}",
            )

            unknown_document = self.documents["unknown"]
            page.goto(f"{self.base_url}/documents/{unknown_document['document_id']}")
            unknown_panel = page.locator("#document-preview")
            self.assertEqual(0, unknown_panel.locator("img, video, audio, iframe").count())
            self.assertEqual("file", unknown_panel.get_attribute("data-preview-kind"))
            fallback = unknown_panel.locator("[data-preview-fallback]")
            self.assertEqual("status", fallback.get_attribute("role"))
            self.assertTrue(fallback.is_visible())
            fallback_text = fallback.inner_text()
            self.assertRegex(fallback_text, r"No inline preview is available|keine Vorschau verfügbar")
            self.assertRegex(fallback_text, r"The original remains unchanged|Das Original bleibt unverändert")
            self.assertNotRegex(fallback_text, r"still being generated|noch erstellt")
            download = unknown_panel.get_by_role(
                "link", name=re.compile(r"^(Download original|Original herunterladen)$"),
            )
            self.assertTrue(download.is_visible())
            self.assertIsNotNone(download.get_attribute("download"))
            saved = context.request.get(download.evaluate("node => node.href"))
            self.assertEqual(200, saved.status)
            self.assertEqual(b"opaque payload", saved.body())

            pending_document = self.documents["pending_photo"]
            page.goto(f"{self.base_url}/documents/{pending_document['document_id']}")
            pending_panel = page.locator("#document-preview")
            self.assertEqual("image", pending_panel.get_attribute("data-preview-kind"))
            self.assertEqual(0, pending_panel.locator("img").count())
            pending_status = pending_panel.locator("[data-preview-fallback]")
            self.assertTrue(pending_status.is_visible())
            self.assertRegex(pending_status.inner_text(), r"still being generated|noch erstellt")

            archive_document = self.documents["archive"]
            page.goto(f"{self.base_url}/documents/{archive_document['document_id']}")
            archive_panel = page.locator("#document-preview")
            archive_item = archive_panel.locator(".archive-preview-item")
            self.assertEqual(1, archive_item.count())
            self.assertIn("<script>window.archivePreviewAttack=true</script>.txt", archive_item.inner_text())
            self.assertEqual(0, archive_item.locator("script").count())
            self.assertFalse(page.evaluate("window.archivePreviewAttack === true"))
            self.assertNotIn("outside.txt", archive_panel.inner_text())

            text_document = self.documents["text"]
            page.goto(f"{self.base_url}/documents/{text_document['document_id']}")
            text_panel = page.locator("#document-preview")
            text_preview = text_panel.locator("pre")
            self.assertTrue(text_preview.is_visible())
            self.assertIn("# Plain text", text_preview.inner_text())
            self.assertIn("<script>window.previewAttack = true</script>", text_preview.inner_text())
            self.assertEqual(0, text_panel.locator("script").count())
            self.assertFalse(page.evaluate("window.previewAttack === true"))

            for key, script, global_name in (
                ("html", "window.htmlPreviewAttack = true", "htmlPreviewAttack"),
                ("svg", "window.svgPreviewAttack = true", "svgPreviewAttack"),
            ):
                active_document = self.documents[key]
                page.goto(f"{self.base_url}/documents/{active_document['document_id']}")
                active_panel = page.locator("#document-preview")
                active_text = active_panel.locator("pre").inner_text()
                self.assertIn(script, active_text)
                self.assertEqual(0, active_panel.locator("script, svg").count())
                self.assertFalse(page.evaluate(f"window.{global_name} === true"))

            binary_document = self.documents["binary_text"]
            page.goto(f"{self.base_url}/documents/{binary_document['document_id']}")
            self.assertEqual(0, page.locator("#document-preview pre").count())
            self.assertRegex(
                page.locator("#document-preview").inner_text(), _UNSUPPORTED_TEXT_RE
            )

            invalid_document = self.documents["invalid_text"]
            page.goto(f"{self.base_url}/documents/{invalid_document['document_id']}")
            self.assertEqual(0, page.locator("#document-preview pre").count())
            self.assertRegex(
                page.locator("#document-preview").inner_text(), _UNSUPPORTED_TEXT_RE
            )

            large_document = self.documents["large_text"]
            page.goto(f"{self.base_url}/documents/{large_document['document_id']}")
            self.assertEqual(0, page.locator("#document-preview pre").count())
            self.assertIn("256 KiB", page.locator("#document-preview").inner_text())

            long_document = self.documents["long_text"]
            page.goto(f"{self.base_url}/documents/{long_document['document_id']}")
            self.assertEqual(300, len(page.locator("#document-preview pre").inner_text().splitlines()))
            self.assertRegex(
                page.locator("#document-preview").inner_text(), _TRUNCATION_NOTE_RE
            )
        finally:
            context.close()
            browser.close()


if __name__ == "__main__":
    unittest.main()
