"""Capture-first photo intake browser checks on desktop and mobile engines."""
from __future__ import annotations

import hashlib
import importlib.util
import io
import os
import re
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from werkzeug.serving import make_server

from app import app
from app import db as database
from PIL import Image


@unittest.skipUnless(importlib.util.find_spec("playwright"), "install the optional web-export extra")
class CaptureFirstBrowserTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.saved = {
            key: app.config.get(key)
            for key in ("DATABASE", "DOCUMENT_ROOT", "TESTING", "TEST_CSRF_PROTECTION")
        }
        self.root = Path(self.temp.name) / "documents"
        app.config.update(
            TESTING=True,
            TEST_CSRF_PROTECTION=False,
            DATABASE=str(Path(self.temp.name) / "users.sqlite"),
            DOCUMENT_ROOT=str(self.root),
        )
        with app.app_context():
            database.ensure_auth_database()
        self.client = app.test_client()
        credentials = {"username": "capture-browser-user", "password": "browser-capture-password"}
        self.client.post("/auth/register", data=credentials)
        self.client.post("/auth/login", data=credentials)
        cookie = self.client.get_cookie(app.config.get("SESSION_COOKIE_NAME", "session"))
        self.assertIsNotNone(cookie)
        self.cookie = cookie.value
        self.server = make_server("127.0.0.1", 0, app, threaded=True)
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server_thread.join(timeout=5)
        app.config.update(self.saved)
        self.temp.cleanup()

    @staticmethod
    def _jpeg_bytes(seed: int) -> bytes:
        output = io.BytesIO()
        Image.new("RGB", (12, 12), (seed, seed + 20, seed + 40)).save(output, format="JPEG")
        return output.getvalue()

    def test_camera_snapshot_and_multi_photo_import_work_on_desktop_android_and_ios(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            scenarios = (
                (playwright.chromium, {"viewport": {"width": 1280, "height": 900}}, "desktop"),
                (playwright.chromium, playwright.devices["Pixel 7"], "android"),
                (playwright.webkit, playwright.devices["iPhone 14"], "ios"),
            )
            for index, (browser_type, device_options, label) in enumerate(scenarios):
                with self.subTest(platform=label):
                    self._exercise_capture(browser_type, device_options, index)

    def test_statement_photo_waits_for_explicit_preview_at_phone_width(self):
        from playwright.sync_api import expect, sync_playwright
        from app.finance_scan_sample import ScanSample

        path = "/documents/business/bookkeeping/finances/statements/scan-sample"
        url = self.base_url + path
        jpeg = self._jpeg_bytes(45)
        with patch("app.finance_scan_sample.render_scan_photo") as reader, sync_playwright() as playwright:
            reader.return_value = ScanSample(1, "", 12, 12, (), ())
            browser = playwright.chromium.launch(executable_path=os.environ.get("SIMPLEOFFICE_TEST_CHROMIUM") or None)
            try:
                with browser.new_context(viewport={"width": 390, "height": 850}) as context:
                    context.add_cookies([{
                        "name": app.config.get("SESSION_COOKIE_NAME", "session"),
                        "value": self.cookie, "url": self.base_url,
                    }])
                    page = context.new_page()
                    requests = []
                    page.on("request", lambda request: requests.append(request.url)
                            if request.method == "POST" and request.url == url else None)
                    page.goto(url)
                    camera = page.locator("#scan-camera-open")
                    submit = page.locator("#scan-camera-preview")
                    still = page.locator("#scan-camera-image")
                    expect(camera).to_be_visible()
                    expect(submit).to_be_disabled()
                    expect(still).to_be_hidden()
                    self.assertEqual("CANVAS", still.evaluate("e => e.tagName"))
                    # Reject an ordinary non-image even if the chooser reports image/jpeg.
                    page.locator("#scan-camera-photo").set_input_files({
                        "name": "unreadable.jpg", "mimeType": "image/jpeg", "buffer": b"not a photo",
                    })
                    expect(page.locator("#scan-camera-status")).not_to_have_text("")
                    expect(still).to_be_hidden()
                    expect(submit).to_be_disabled()
                    self.assertEqual([], requests)
                    # Inject a still through the browser chooser, not via a live camera.
                    with page.expect_file_chooser() as requested:
                        camera.press("Enter")
                    requested.value.set_files({
                        "name": "synthetic-statement.jpg", "mimeType": "image/jpeg", "buffer": jpeg,
                    })
                    expect(still).to_be_visible()
                    expect(submit).to_be_enabled()
                    self.assertEqual([], requests)
                    reader.assert_not_called()
                    with page.expect_response(lambda response: response.url == url
                                              and response.request.method == "POST") as submitted:
                        submit.press("Enter")
                    result = submitted.value
                    self.assertEqual(200, result.status)
                    cache_directives = {
                        field.strip().split("=", 1)[0].lower()
                        for field in result.headers.get("cache-control", "").split(",")
                    }
                    self.assertIn("no-store", cache_directives)
                    self.assertNotIn("public", cache_directives)
                    expect(page.get_by_text(re.compile(r"Quelle: Foto|Source: photo"))).to_be_visible()
                    self.assertEqual([url], requests)
                    reader.assert_called_once()
                    self.assertEqual(jpeg, reader.call_args.args[0])
                    self.assertFalse(any(self.root.rglob("synthetic-statement.jpg")))
            finally:
                browser.close()

    def test_statement_error_has_keyboard_return_to_authorized_live_camera(self):
        from playwright.sync_api import expect, sync_playwright

        url = self.base_url + "/documents/business/bookkeeping/finances/statements/scan-sample"
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=os.environ.get("SIMPLEOFFICE_TEST_CHROMIUM") or None,
                args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"],
            )
            try:
                for width in (390, 1280):
                    with self.subTest(width=width), browser.new_context(viewport={"width": width, "height": 850}) as context:
                        context.add_cookies([{
                            "name": app.config.get("SESSION_COOKIE_NAME", "session"),
                            "value": self.cookie, "url": self.base_url,
                        }])
                        page = context.new_page()
                        page.goto(url)
                        sample = page.locator("#scan-sample")
                        sample.set_input_files({
                            "name": "unreadable.pdf", "mimeType": "application/pdf", "buffer": b"not a PDF",
                        })
                        with page.expect_response(lambda response: response.url == url and response.request.method == "POST") as submitted:
                            page.locator("form").filter(has=sample).locator("button[type=submit]").press("Enter")
                        self.assertEqual(400, submitted.value.status)
                        self.assertIn("camera=()", submitted.value.headers["permissions-policy"])
                        expect(page.locator("#scan-camera-live")).to_have_count(0)
                        expect(page.locator("#scan-camera-photo")).to_have_count(1)
                        expect(page.locator("#scan-camera-file")).to_have_count(1)
                        retry = page.locator("#scan-camera-retry")
                        expect(retry).to_be_visible()
                        # Traverse the actual keyboard order; Locator.press would focus the link for us.
                        page.bring_to_front()
                        page.wait_for_function("document.hasFocus()")
                        for _ in range(100):
                            if retry.evaluate("el => document.activeElement === el"):
                                break
                            page.keyboard.press("Tab")
                        expect(retry).to_be_focused()
                        retry_url = url + "?camera_retry=1"
                        expect(retry).to_have_attribute("href", retry_url.removeprefix(self.base_url) + "#scan-camera-title")
                        with page.expect_response(lambda response: response.url.split("#", 1)[0] == retry_url and response.request.method == "GET") as fresh:
                            page.keyboard.press("Enter")
                        self.assertEqual(200, fresh.value.status)
                        self.assertIn("camera=(self)", fresh.value.headers["permissions-policy"])
                        expect(page).to_have_url(retry_url + "#scan-camera-title")
                        heading = page.locator("#scan-camera-title")
                        expect(heading).to_be_in_viewport()
                        expect(heading).to_be_focused()
                        live = page.locator("#scan-camera-live")
                        expect(live).to_be_visible()
                        for _ in range(6):
                            if live.evaluate("el => document.activeElement === el"):
                                break
                            page.keyboard.press("Tab")
                        expect(live).to_be_focused()
                        self.assertTrue(page.locator("#scan-camera-video").evaluate("v => v.srcObject === null"))
            finally:
                browser.close()

    def test_statement_live_camera_capture_is_explicit_and_stops_tracks(self):
        from playwright.sync_api import expect, sync_playwright
        from app.finance_scan_sample import ScanSample

        path = "/documents/business/bookkeeping/finances/statements/scan-sample"
        url = self.base_url + path
        with patch("app.finance_scan_sample.render_scan_photo") as reader, sync_playwright() as playwright:
            reader.return_value = ScanSample(1, "", 12, 12, (), ())
            browser = playwright.chromium.launch(
                executable_path=os.environ.get("SIMPLEOFFICE_TEST_CHROMIUM") or None,
                args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"],
            )
            try:
                for width in (390, 1280):
                    with self.subTest(width=width), browser.new_context(viewport={"width": width, "height": 850}) as context:
                        context.grant_permissions(["camera"], origin=self.base_url)
                        context.add_cookies([{
                            "name": app.config.get("SESSION_COOKIE_NAME", "session"),
                            "value": self.cookie, "url": self.base_url,
                        }])
                        page = context.new_page()
                        requests = []
                        page.on("request", lambda request: requests.append(request.url)
                                if request.method == "POST" and request.url == url else None)
                        page.goto(url)
                        live = page.locator("#scan-camera-live")
                        video = page.locator("#scan-camera-video")
                        take = page.locator("#scan-camera-take")
                        submit = page.locator("#scan-camera-preview")
                        expect(live).to_be_visible()
                        expect(submit).to_be_disabled()
                        self.assertTrue(video.evaluate("v => v.srcObject === null"))
                        # Native camera input retains capture; existing photo picker is separate.
                        self.assertEqual("environment", page.locator("#scan-camera-photo").get_attribute("capture"))
                        self.assertIsNone(page.locator("#scan-camera-file").get_attribute("capture"))
                        live.press("Enter")
                        expect(take).to_be_enabled(timeout=15000)
                        expect(take).to_be_focused()
                        page.wait_for_function("document.querySelector('#scan-camera-video').readyState >= 2")
                        page.evaluate("window.__fixtureCameraTracks = document.querySelector('#scan-camera-video').srcObject.getTracks()")
                        expect(submit).to_be_disabled()
                        page.keyboard.press("Tab")
                        expect(page.locator("#scan-camera-cancel")).to_be_focused()
                        page.keyboard.press("Enter")
                        expect(live).to_be_focused()
                        self.assertTrue(video.evaluate("v => v.srcObject === null"))
                        self.assertTrue(page.evaluate("window.__fixtureCameraTracks.every(t => t.readyState === 'ended')"))
                        self.assertEqual([], requests)
                        live.press("Enter")
                        expect(take).to_be_enabled(timeout=15000)
                        expect(take).to_be_focused()
                        page.wait_for_function("document.querySelector('#scan-camera-video').readyState >= 2")
                        page.evaluate("window.__fixtureCameraTracks = document.querySelector('#scan-camera-video').srcObject.getTracks()")
                        page.keyboard.press("Enter")
                        expect(page.locator("#scan-camera-image")).to_be_visible()
                        expect(submit).to_be_enabled()
                        expect(submit).to_be_focused()
                        self.assertTrue(video.evaluate("v => v.srcObject === null"))
                        self.assertTrue(page.evaluate("window.__fixtureCameraTracks.every(t => t.readyState === 'ended')"))
                        self.assertEqual([], requests)
                        count_before = reader.call_count
                        with page.expect_response(lambda response: response.url == url and response.request.method == "POST") as posted:
                            submit.press("Enter")
                        self.assertEqual(200, posted.value.status)
                        self.assertEqual([url], requests)
                        self.assertEqual(count_before + 1, reader.call_count)
                        self.assertTrue(reader.call_args.args[0].startswith(b"\xff\xd8\xff"))
            finally:
                browser.close()

    def test_dashboard_book_entry_opens_the_matching_capture_workflows(self):
        from playwright.sync_api import expect, sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.environ.get("SIMPLEOFFICE_TEST_CHROMIUM") or None)
            try:
                for width in (390, 1280):
                    with self.subTest(width=width), browser.new_context(viewport={"width": width, "height": 860}) as context:
                        context.add_cookies([{
                            "name": app.config.get("SESSION_COOKIE_NAME", "session"),
                            "value": self.cookie, "url": self.base_url,
                        }])
                        page = context.new_page()
                        mutations = []
                        page.on("request", lambda request: mutations.append(request.url)
                                if request.method == "POST" else None)
                        page.goto(self.base_url + "/documents/dashboard")
                        actions = page.locator("#dashboard-capture-actions")
                        expect(actions.get_by_role("link", name=re.compile(r"Dokument erfassen|Capture document"))).to_be_visible()
                        self.assertTrue(actions.evaluate("element => element.scrollWidth <= element.clientWidth"))
                        capture = actions.get_by_role("link", name=re.compile(r"Buch erfassen|Capture a book"))
                        expect(capture).to_be_visible()
                        capture.press("Enter")
                        expect(page).to_have_url(self.base_url + "/inventory/capture#capture-new-book")
                        expect(page.locator("#capture-new-book")).to_be_in_viewport()
                        page.go_back()
                        scan = actions.get_by_role("link", name=re.compile(r"Buchseiten scannen|Scan book pages"))
                        expect(scan).to_be_visible()
                        scan.press("Enter")
                        expect(page).to_have_url(self.base_url + "/library/book-scan")
                        expect(page.locator("#book-scan-heading")).to_be_visible()
                        expect(page.locator("#book-scan-camera")).to_be_visible()
                        self.assertEqual([], mutations)
            finally:
                browser.close()

    def test_inventory_upload_keeps_original_book_and_never_grants_late_consent(self):
        from playwright.sync_api import expect, sync_playwright
        from app.capture_inbox_store import CaptureInboxStore

        files = {name: self._jpeg_bytes(80 + idx * 20) for idx, name in enumerate(
            ("a-cover", "a-imprint", "b-cover", "c-cover", "c-imprint")
        )}
        names = {raw: name for name, raw in files.items()}
        started = {name: threading.Event() for name in ("a-cover", "c-cover")}
        release = {name: threading.Event() for name in started}
        decisions = {}

        def analyze(raw, _entry_id, *, consent_meta, root, book_hint):
            name = names[raw]
            decisions[name] = consent_meta
            if name in started:
                started[name].set()
                if not release[name].wait(15):
                    raise AssertionError("Synthetic upload did not resume")
            return {}

        def upload(page, selector, *selected):
            page.locator(selector).set_input_files([
                {"name": name + ".jpg", "mimeType": "image/jpeg", "buffer": files[name]}
                for name in selected
            ])

        with patch("app.inventory_capture.analyze_photo", side_effect=analyze), sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.environ.get("SIMPLEOFFICE_TEST_CHROMIUM") or None)
            context = browser.new_context(**playwright.devices["Pixel 7"])
            context.add_cookies([{
                "name": app.config.get("SESSION_COOKIE_NAME", "session"),
                "value": self.cookie, "url": self.base_url,
            }])
            try:
                page = context.new_page()
                page_errors = []
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.goto(self.base_url + "/inventory/capture")
                book = page.locator("#capture-new-book")
                consent = page.locator("#capture-consent-meta")
                cards = page.locator("#capture-cards [data-entry-id]")
                book.click()
                upload(page, "#capture-choose-input", "a-cover", "a-imprint")
                self.assertTrue(started["a-cover"].wait(8), "First A photo did not reach analysis")
                book.click()
                consent.check()
                upload(page, "#capture-take-input", "b-cover")
                release["a-cover"].set()
                expect(cards).to_have_count(3)

                book.click()
                upload(page, "#capture-choose-input", "c-cover", "c-imprint")
                self.assertTrue(started["c-cover"].wait(8), "First C photo did not reach analysis")
                consent.uncheck()
                consent.check()
                page.locator("#capture-single").click()
                release["c-cover"].set()
                expect(cards).to_have_count(5)
                self.assertEqual([], page_errors)
            finally:
                for signal in release.values():
                    signal.set()
                context.close()
                browser.close()

        rows = CaptureInboxStore(str(self.root)).list("capture-browser-user")
        by_hash = {row["original"]["sha256"]: row["batch_id"] for row in rows}
        groups = {name: by_hash[hashlib.sha256(raw).hexdigest()] for name, raw in files.items()}
        self.assertTrue(all(groups.values()), "Switching to single photo may not ungroup a pending upload")
        self.assertEqual(groups["a-cover"], groups["a-imprint"])
        self.assertEqual(groups["c-cover"], groups["c-imprint"])
        self.assertEqual(3, len({groups["a-cover"], groups["b-cover"], groups["c-cover"]}))
        self.assertEqual({
            "a-cover": False, "a-imprint": False, "b-cover": True,
            "c-cover": True, "c-imprint": False,
        }, decisions)

    def test_capture_shows_both_ocr_engines_and_verbatim_text_without_markup(self):
        from playwright.sync_api import expect, sync_playwright

        text = "Autor: Anna Muster\n<script>synthetic cover text</script>"
        rapid = {"engine": "rapidocr", "status": "completed", "text": "Titel: Das Testbuch",
                 "confidence": 0.98, "blocks": []}
        classic = {"engine": "tesseract", "status": "completed", "text": text, "confidence": None}
        with (
            patch("app.object_vision._run_rapidocr", return_value=rapid),
            patch("app.object_vision._run_tesseract", return_value=classic),
            sync_playwright() as playwright,
        ):
            browser = playwright.chromium.launch(executable_path=os.environ.get("SIMPLEOFFICE_TEST_CHROMIUM") or None)
            context = browser.new_context(**playwright.devices["Pixel 7"])
            context.add_cookies([{
                "name": app.config.get("SESSION_COOKIE_NAME", "session"),
                "value": self.cookie, "url": self.base_url,
            }])
            try:
                page = context.new_page()
                page.goto(self.base_url + "/inventory/capture")
                page.locator("#capture-choose-input").set_input_files({
                    "name": "cover.jpg", "mimeType": "image/jpeg", "buffer": self._jpeg_bytes(20),
                })
                card = page.locator("#capture-cards [data-entry-id]")
                expect(card).to_have_count(1)
                expect(card).to_contain_text("rapidocr: completed")
                expect(card).to_contain_text("tesseract: completed")
                detail = card.locator("[data-capture-ocr-text]")
                detail.locator("summary").click()
                expect(detail.locator("pre")).to_contain_text(text)
                expect(detail.locator("script")).to_have_count(0)
            finally:
                context.close()
                browser.close()

    def test_inventory_upload_skips_large_photo_before_network_on_mobile(self):
        from playwright.sync_api import expect, sync_playwright
        from app.capture_inbox_store import CaptureInboxStore
        from app.inventory import MAX_PHOTO_BYTES

        large = Path(self.temp.name) / "gross.png"
        small = Path(self.temp.name) / "klein.jpg"
        Image.new("RGB", (2048, 2048), (31, 127, 219)).save(large, compress_level=0)
        self.assertGreater(large.stat().st_size, MAX_PHOTO_BYTES)
        small.write_bytes(self._jpeg_bytes(80))
        first_raw = self._jpeg_bytes(120)
        first_started, first_release = threading.Event(), threading.Event()

        def analyze(raw, *_args, **_kwargs):
            if raw == first_raw:
                first_started.set()
                if not first_release.wait(15):
                    raise AssertionError("Synthetic upload did not resume")
            return {}

        uploads = []
        with patch("app.inventory_capture.analyze_photo", side_effect=analyze) as analyzer, sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.environ.get("SIMPLEOFFICE_TEST_CHROMIUM") or None)
            context = browser.new_context(**playwright.devices["Pixel 7"], locale="de-DE")
            context.add_cookies([{
                "name": app.config.get("SESSION_COOKIE_NAME", "session"),
                "value": self.cookie, "url": self.base_url,
            }])
            try:
                page = context.new_page()
                page.on("request", lambda request: uploads.append(request.url)
                        if request.method == "POST" and request.url.endswith("/inventory/capture/upload") else None)
                page.goto(self.base_url + "/inventory/capture")
                book = page.locator("#capture-new-book")
                cards = page.locator("#capture-cards [data-entry-id]")
                book.click()
                page.locator("#capture-take-input").set_input_files({
                    "name": "einband.jpg", "mimeType": "image/jpeg", "buffer": first_raw,
                })
                self.assertTrue(first_started.wait(8), "First selection did not reach analysis")
                book.click()
                page.locator("#capture-choose-input").set_input_files([large, small])
                expect(cards).to_have_count(1)
                first_release.set()
                expect(cards).to_have_count(2)
                status = page.locator("#capture-global-status")
                expect(status).to_contain_text(re.compile(r"2 (?:von 3 Fotos gespeichert|of 3 photos saved)"))
                expect(status).to_contain_text("gross.png")
                expect(status).to_contain_text("12 MiB")
                self.assertEqual(2, len(uploads))
                self.assertCountEqual([first_raw, small.read_bytes()], [
                    call.args[0] for call in analyzer.call_args_list
                ])
            finally:
                first_release.set()
                context.close()
                browser.close()

        rows = CaptureInboxStore(str(self.root)).list("capture-browser-user")
        self.assertTrue(all(row["batch_id"] for row in rows))
        self.assertEqual(2, len({row["batch_id"] for row in rows}))
        self.assertCountEqual([hashlib.sha256(raw).hexdigest() for raw in (first_raw, small.read_bytes())],
                              [row["original"]["sha256"] for row in rows])

    def _exercise_capture(self, browser_type, device_options, seed: int):
        from playwright.sync_api import expect

        browser = browser_type.launch()
        context = browser.new_context(**device_options)
        context.add_cookies([{
            "name": app.config.get("SESSION_COOKIE_NAME", "session"),
            "value": self.cookie,
            "url": self.base_url,
        }])
        try:
            page = context.new_page()
            page_errors = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.goto(self.base_url + "/documents/images")
            snapshot_input = page.locator("#photo-snapshot-file")
            self.assertEqual("environment", snapshot_input.get_attribute("capture"))
            expect(page.locator("#photo-snapshot-open")).to_be_visible()
            expect(page.locator("#photo-snapshot-submit")).to_be_disabled()

            with page.expect_response(
                lambda response: response.url.endswith("/documents/photos/upload")
                and response.request.method == "POST"
            ) as uploaded:
                with page.expect_navigation(wait_until="domcontentloaded"):
                    snapshot_input.set_input_files({
                        "name": f"capture-{seed}.jpg", "mimeType": "image/jpeg",
                        "buffer": self._jpeg_bytes(80 + seed),
                    })
                    expect(page.locator("#photo-snapshot-preview")).to_be_visible()
                    expect(page.locator("#photo-snapshot-submit")).to_be_enabled()
                    page.locator("#photo-snapshot-submit").click()
            self.assertEqual(200, uploaded.value.status)
            self.assertGreaterEqual(page.locator("img.card-img-top").count(), 1)
            self.assertIn(f"capture-{seed}.jpg", page.locator("#main-content").inner_text())

            bulk_input = page.locator("#photo-files")
            self.assertTrue(bulk_input.evaluate("node => node.multiple"))
            bulk_input.set_input_files([
                {"name": f"gallery-a-{seed}.jpg", "mimeType": "image/jpeg", "buffer": self._jpeg_bytes(110 + seed)},
                {"name": f"gallery-b-{seed}.jpg", "mimeType": "image/jpeg", "buffer": self._jpeg_bytes(150 + seed)},
            ])
            self.assertIn("2 photo(s)", page.locator("#photo-selection").inner_text())
            page.locator("#photo-start").click()
            expect(page.locator("#photo-summary")).to_contain_text("2 new", timeout=30000)
            self.assertEqual(2, page.locator("#photo-results a").count())
            self.assertEqual([], page_errors)
        finally:
            context.close()
            browser.close()


if __name__ == "__main__":
    unittest.main()
