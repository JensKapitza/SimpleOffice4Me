import os
import shutil
import subprocess
import unittest
from pathlib import Path

from app.settings_store import TRANSLATIONS


class SlideshowFrontendTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js is not installed")
    def test_frame_control_behavior(self):
        root = Path(__file__).resolve().parents[1]
        subprocess.run(["node", "--test", "tests/slideshow_frame.test.cjs"], cwd=root, check=True, timeout=30)

    def test_initialization_waits_for_bootstrap_and_uses_selected_delay(self):
        root = Path(__file__).resolve().parents[1]
        script = (root / "static" / "js" / "slideshow.js").read_text(encoding="utf-8")
        template = (root / "templates" / "documents" / "images.html").read_text(encoding="utf-8")

        self.assertIn('document.addEventListener("DOMContentLoaded", initializeSlideshow', script)
        self.assertIn("window.bootstrap?.Carousel", script)
        self.assertIn("window.setTimeout(() => carousel.next(), delay())", script)
        self.assertIn('data-original-url="{{ url_for(', template)
        self.assertIn("js/slideshow.js", template)
        self.assertIn("css/slideshow.css", template)
        self.assertIn('class="slideshow-filmstrip"', template)
        self.assertIn('class="slideshow-details"', template)
        self.assertIn('class="slideshow-thumb', template)
        self.assertIn('thumbnails[safeIndex]?.scrollIntoView', script)
        self.assertIn('currentTitle.textContent', script)
        self.assertNotIn("carousel-caption", template)
        self.assertNotIn("!window.bootstrap || !bootstrap.Carousel", template)

    def test_slideshow_labels_exist_in_german_and_english(self):
        keys = {
            "slideshow.title", "slideshow.close", "slideshow.info_controls",
            "slideshow.autostart", "slideshow.duration", "slideshow.seconds",
            "slideshow.start", "slideshow.stop", "slideshow.open_original",
            "slideshow.previous", "slideshow.next", "slideshow.thumbnails",
        }
        for language in ("de", "en"):
            self.assertTrue(keys.issubset(TRANSLATIONS[language]))


    def test_single_image_only_exposes_useful_playback_controls(self):
        import io
        import tempfile
        from bs4 import BeautifulSoup
        from PIL import Image
        from app import app, db
        from app.document_store import DocumentStore

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            keys = ("DATABASE", "DOCUMENT_ROOT", "TESTING")
            saved = {key: app.config.get(key) for key in keys}
            app.config.update(DATABASE=str(root / "auth.sqlite"), DOCUMENT_ROOT=str(root / "documents"), TESTING=True)
            try:
                with app.app_context():
                    db.ensure_auth_database()
                    connection = db.get_db()
                    user_id = connection.execute(
                        "INSERT INTO user (username,password,is_admin) VALUES ('single-frame','unused',1)"
                    ).lastrowid
                    connection.commit()
                def add(name, color):
                    data = io.BytesIO()
                    Image.new("RGB", (20, 20), color).save(data, format="JPEG")
                    DocumentStore(root / "documents").import_upload(io.BytesIO(data.getvalue()), name, "single-frame")
                add("synthetic-one.jpg", (20, 40, 60))
                client = app.test_client()
                with client.session_transaction() as state:
                    state["user_id"] = user_id
                    state["simpleoffice_language"] = "de"
                response = client.get("/documents/images")
                self.assertEqual(200, response.status_code)
                page = BeautifulSoup(response.data, "html.parser")
                for id_ in ("slide-autostart", "slide-seconds", "slide-autoplay-start", "slide-autoplay-stop"):
                    self.assertTrue(page.select_one("#" + id_).has_attr("disabled"), id_)
                self.assertIsNotNone(page.select_one("#slide-single-image"))
                self.assertIsNone(page.select_one(".carousel-control-prev"))
                self.assertIsNone(page.select_one(".carousel-control-next"))
                self.assertIsNotNone(page.select_one("#slide-open-original[href]"))
                self.assertIsNotNone(page.select_one(".slideshow-close"))
                self.assertIn("Ein Bild", page.select_one("#slide-single-image").get_text(" ", strip=True))
                with client.session_transaction() as state:
                    state["simpleoffice_language"] = "en"
                english = BeautifulSoup(client.get("/documents/images").data, "html.parser")
                self.assertIn("One image", english.select_one("#slide-single-image").get_text(" ", strip=True))
                self.assertTrue(english.select_one("#slide-autoplay-start").has_attr("disabled"))
                add("synthetic-two.jpg", (100, 120, 140))
                multi = BeautifulSoup(client.get("/documents/images").data, "html.parser")
                self.assertIsNone(multi.select_one("#slide-single-image"))
                for id_ in ("slide-autostart", "slide-seconds", "slide-autoplay-start"):
                    self.assertFalse(multi.select_one("#" + id_).has_attr("disabled"), id_)
                self.assertIsNotNone(multi.select_one(".carousel-control-prev"))
                self.assertIsNotNone(multi.select_one(".carousel-control-next"))
            finally:
                app.config.update(saved)

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_SLIDESHOW_FRAME_BROWSER") == "1", "requires Chromium")
    def test_slideshow_frame_keeps_active_image_and_focus_in_chromium(self):
        import io
        import tempfile
        from threading import Thread

        from PIL import Image
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        from app import app, db
        from app.document_store import DocumentStore

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            keys = ("DATABASE", "DOCUMENT_ROOT", "TESTING")
            saved = {key: app.config.get(key) for key in keys}
            app.config.update(DATABASE=str(root / "auth.sqlite"), DOCUMENT_ROOT=str(root / "documents"), TESTING=True)
            try:
                with app.app_context():
                    db.ensure_auth_database()
                    connection = db.get_db()
                    user_id = connection.execute(
                        "INSERT INTO user (username,password,is_admin) VALUES ('frame-fixture','unused',1)"
                    ).lastrowid
                    connection.commit()
                jpeg = io.BytesIO()
                Image.new("RGB", (480, 320), (34, 96, 142)).save(jpeg, format="JPEG")
                DocumentStore(root / "documents").import_upload(
                    io.BytesIO(jpeg.getvalue()), "synthetic-frame.jpg", "frame-fixture",
                )
                for i, color in enumerate(((112, 33, 20), (22, 94, 29)), start=2):
                    extra = io.BytesIO()
                    Image.new("RGB", (480, 320), color).save(extra, format="JPEG")
                    DocumentStore(root / "documents").import_upload(
                        io.BytesIO(extra.getvalue()), f"synthetic-frame-{i}.jpg", "frame-fixture",
                    )
                client = app.test_client()
                cookie_name = app.config.get("SESSION_COOKIE_NAME", "session")
                with make_server("127.0.0.1", 0, app, threaded=True) as server, sync_playwright() as pw:
                    thread = Thread(target=server.serve_forever, daemon=True)
                    thread.start()
                    origin = f"http://127.0.0.1:{server.server_port}"
                    try:
                        with pw.chromium.launch() as browser:
                            for width, language, label in ((390, "de", "Bildformat"), (1280, "en", "Image frame")):
                                with self.subTest(width=width, language=language), browser.new_context(
                                    viewport={"width": width, "height": 850}, service_workers="block",
                                ) as context:
                                    with client.session_transaction() as state:
                                        state["user_id"] = user_id
                                        state["simpleoffice_language"] = language
                                    cookie = client.get_cookie(cookie_name)
                                    context.add_cookies([{"name": cookie_name, "value": cookie.value, "url": origin}])
                                    page = context.new_page()
                                    page.goto(origin + "/documents/images")
                                    opener = page.locator('button[data-bs-target="#slideshow"]')
                                    opener.press("Enter")
                                    modal = page.locator("#slideshow")
                                    expect(modal).to_be_visible()
                                    modal.locator("summary").press("Enter")
                                    stop = modal.locator("#slide-autoplay-stop")
                                    start = modal.locator("#slide-autoplay-start")
                                    # The modal is visible during its transition, but
                                    # autoplay is started only by shown.bs.modal.
                                    expect(stop).to_be_enabled()
                                    stop.press("Enter")
                                    expect(start).to_be_focused()
                                    expect(stop).to_be_disabled()
                                    start.press("Enter")
                                    expect(stop).to_be_focused()
                                    expect(start).to_be_disabled()
                                    stop.press("Enter")
                                    expect(start).to_be_focused()
                                    thumbs = modal.locator(".slideshow-thumb")
                                    expect(thumbs).to_have_count(3)
                                    expect(modal.locator('.slideshow-thumb[tabindex="0"]')).to_have_count(1)
                                    initial_src = modal.locator(".carousel-item.active .slideshow-image").get_attribute("src")
                                    thumbs.nth(0).press("ArrowLeft")
                                    expect(thumbs.nth(2)).to_be_focused()
                                    expect(thumbs.nth(2)).to_have_attribute("aria-current", "true")
                                    expect(thumbs.nth(2)).to_have_attribute("tabindex", "0")
                                    expect(modal.locator(".carousel-item.active .slideshow-image")).not_to_have_attribute("src", initial_src)
                                    thumbs.nth(2).press("Home")
                                    expect(thumbs.nth(0)).to_have_attribute("aria-current", "true")
                                    expect(thumbs.nth(0)).to_be_focused()
                                    expect(modal.locator('.slideshow-thumb[tabindex="0"]')).to_have_count(1)
                                    control = modal.get_by_role("combobox", name=label, exact=True)
                                    expect(control).to_have_value("auto")
                                    frame = modal.locator("#image-carousel")
                                    still = modal.locator(".carousel-item.active .slideshow-image")
                                    expect(still).to_be_visible()
                                    expect(still).to_have_attribute("src", initial_src)
                                    expect(still).to_have_css("object-fit", "contain")
                                    expected_source = still.get_attribute("src")
                                    control.focus()
                                    for mode, ratio in (("wide", 16 / 9), ("classic", 4 / 3), ("portrait", 9 / 16)):
                                        control.select_option(mode)
                                        expect(control).to_be_focused()
                                        expect(frame).to_have_attribute("data-slide-frame", mode)
                                        size = still.bounding_box()
                                        self.assertGreater(size["height"], 0)
                                        self.assertAlmostEqual(ratio, size["width"] / size["height"], delta=0.02)
                                        self.assertLessEqual(size["x"] + size["width"], width + 1)
                                        expect(still).to_have_attribute("src", expected_source)
                                        expect(still).to_have_css("object-fit", "contain")
                                    if width == 390:
                                        control.select_option("classic")
                                        page.set_viewport_size({"width": 1280, "height": 720})
                                        expect(control).to_have_value("classic")
                                        expect(frame).to_have_attribute("data-slide-frame", "classic")
                                        expect(control).to_be_focused()
                                        expect(still).to_have_attribute("src", expected_source)
                                        size = still.bounding_box()
                                        self.assertGreater(size["height"], 0)
                                        self.assertAlmostEqual(4 / 3, size["width"] / size["height"], delta=0.02)

                                    control.select_option("original")
                                    expect(frame).to_have_attribute("data-slide-frame", "original")
                                    expect(control).to_be_focused()
                                    expect(still).to_have_attribute("src", expected_source)
                                    page.wait_for_function(
                                        "() => document.querySelector('.carousel-item.active .slideshow-image')"
                                        ".naturalWidth > 0"
                                    )
                                    size = still.bounding_box()
                                    self.assertGreater(size["height"], 0)
                                    self.assertAlmostEqual(480 / 320, size["width"] / size["height"], delta=0.02)
                                    control.press("Home")
                                    expect(control).to_have_value("auto")
                                    expect(frame).to_have_attribute("data-slide-frame", "auto")
                                    expect(still).to_have_attribute("src", expected_source)
                                    expect(control).to_be_focused()
                                    thumbs.nth(0).focus()
                                    page.keyboard.press("Tab")
                                    expect(thumbs.nth(0)).not_to_be_focused()
                                    page.keyboard.press("Shift+Tab")
                                    expect(thumbs.nth(0)).to_be_focused()
                                    page.keyboard.press("Escape")
                                    expect(modal).not_to_be_visible()
                                    expect(opener).to_be_focused()
                    finally:
                        server.shutdown()
                        thread.join(timeout=5)
            finally:
                app.config.update(saved)


if __name__ == "__main__":
    unittest.main()
