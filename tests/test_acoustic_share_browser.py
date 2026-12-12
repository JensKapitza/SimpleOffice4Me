"""Mobile Chromium integration coverage for acoustic quick sharing."""
from __future__ import annotations

import importlib.util
import os
import re
import shutil
import tempfile
import threading
import unittest
from pathlib import Path

from werkzeug.serving import make_server

from app import app
from app import db as database


@unittest.skipUnless(importlib.util.find_spec("playwright"), "Playwright browser extra is required")
class AcousticShareBrowserTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.saved = {
            key: app.config.get(key)
            for key in ("DATABASE", "DOCUMENT_ROOT", "TESTING", "TEST_CSRF_PROTECTION", "ALLOW_PUBLIC_REGISTRATION")
        }
        self.addCleanup(app.config.update, self.saved)
        app.config.update(
            TESTING=True,
            TEST_CSRF_PROTECTION=False,
            ALLOW_PUBLIC_REGISTRATION="1",
            DATABASE=str(base / "users.sqlite"),
            DOCUMENT_ROOT=str(base / "documents"),
        )
        with app.app_context():
            database.ensure_auth_database()
        client = app.test_client()
        response = client.post(
            "/auth/register",
            data={"username": "acoustic-mobile", "password": "acoustic-mobile-password"},
        )
        self.assertEqual(302, response.status_code)
        response = client.post(
            "/auth/login",
            data={"username": "acoustic-mobile", "password": "acoustic-mobile-password"},
        )
        self.assertEqual(302, response.status_code)
        cookie = client.get_cookie(app.config.get("SESSION_COOKIE_NAME", "session"))
        self.assertIsNotNone(cookie)
        self.cookie = cookie.value
        self.server = make_server("127.0.0.1", 0, app, threaded=True)
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()
        self.addCleanup(self._stop_server)

    def _stop_server(self):
        self.server.shutdown()
        self.server_thread.join(timeout=5)

    def test_mobile_send_and_receive_generated_acoustic_signal(self):
        self._round_trip('fast', 6)

    def test_mobile_send_and_receive_with_legacy_tempo(self):
        self._round_trip('legacy', 12)

    def test_mobile_media_receives_and_downloads_a_real_png_without_upload(self):
        from playwright.sync_api import expect, sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
            try:
                context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
                context.add_cookies([{
                    "name": app.config.get("SESSION_COOKIE_NAME", "session"),
                    "value": self.cookie, "url": self.base_url,
                }])
                page = context.new_page()
                page.goto(self.base_url + "/quick-share", wait_until="networkidle")
                panel = page.locator("[data-acoustic-media]")
                panel.locator("summary").tap()
                placeholders = {}
                for selector in ("[data-media-outgoing]", "[data-media-preview]"):
                    image = panel.locator(selector)
                    expect(image).to_be_hidden()
                    placeholders[selector] = image.get_attribute("src")
                    self.assertTrue(placeholders[selector].startswith("data:image/gif;"))
                save = panel.locator("[data-media-save]")
                expect(save).to_be_hidden()
                self.assertIsNone(save.get_attribute("href"))
                self.assertIsNone(save.get_attribute("download"))
                panel.locator("[data-media-band]").select_option("audible")
                page.evaluate("""() => {
                  const expose = URL.createObjectURL.bind(URL);
                  window.__acousticPreviewSizes = new Map();
                  URL.createObjectURL = blob => {
                    const uri = expose(blob);
                    window.__acousticPreviewSizes.set(uri, blob.size);
                    return uri;
                  };
                }""")
                panel.locator("[data-media-target]").select_option("30")
                fixture = page.evaluate("""() => {
                  const canvas = document.createElement('canvas');
                  canvas.width = canvas.height = 256;
                  const paint = canvas.getContext('2d');
                  const input = paint.createImageData(256, 256);
                  let noise = 209;
                  for (let i = 0; i < input.data.length; i += 4) {
                    for (let c = 0; c < 3; c++) {
                      noise = (Math.imul(noise, 1664525) + 1013904223) >>> 0;
                      input.data[i + c] = noise >>> 24;
                    }
                    input.data[i + 3] = 255;
                  }
                  paint.putImageData(input, 0, 0);
                  return Array.from(atob(canvas.toDataURL('image/png').split(',')[1]), c => c.charCodeAt(0));
                }""")
                self.assertGreater(len(fixture), 16384)
                panel.locator("[data-media-file]").set_input_files({
                    "name": "quick-share-source.png", "mimeType": "image/png", "buffer": bytes(fixture),
                })
                outgoing = panel.locator("[data-media-outgoing]")
                expect(outgoing).to_be_hidden()
                self.assertEqual(placeholders["[data-media-outgoing]"], outgoing.get_attribute("src"))
                panel.locator("[data-media-prepare]").tap()
                expect(outgoing).to_be_visible(timeout=12000)
                page.wait_for_function(
                    "document.querySelector('[data-media-outgoing]').naturalWidth > 0", timeout=8000,
                )
                prepared_uri = outgoing.get_attribute("src")
                length = outgoing.evaluate("image => window.__acousticPreviewSizes.get(image.src)")
                self.assertLessEqual(length, 1502)
                self.assertEqual(len(fixture), panel.locator("[data-media-file]").evaluate("el => el.files[0].size"))
                panel.locator("[data-media-repeat]").select_option("2")
                self.assertEqual(prepared_uri, outgoing.get_attribute("src"))
                request_methods = []
                page.on("request", lambda request: request_methods.append(request.method))
                from tools.acoustic_media_pcm_fixture import install_media_fixture, pump_media_pcm

                original = install_media_fixture(page)
                panel.locator("[data-media-receive]").tap()
                pump_media_pcm(page)
                expect(panel.locator("[data-media-status]")).to_contain_text(
                    re.compile(r"Datei geprüft|File verified", re.I), timeout=20000,
                )
                preview = panel.locator("[data-media-preview]")
                expect(preview).to_be_visible()
                page.wait_for_function(
                    "document.querySelector('[data-media-preview]').naturalWidth === 2", timeout=8000,
                )
                expect(panel.locator("[data-media-stop]")).to_be_disabled()
                self.assertTrue(page.evaluate("window.__simpleofficeMediaFixture.session.stream.getTracks().every(t => t.readyState === 'ended')"))
                with page.expect_download() as downloaded:
                    panel.locator("[data-media-save]").tap()
                result = downloaded.value
                self.assertEqual("bild.png", result.suggested_filename)
                self.assertEqual(bytes(original), Path(result.path()).read_bytes())
                # Exercise the same reset used when the page is left or cached.
                page.evaluate("window.dispatchEvent(new Event('pagehide'))")
                for selector, placeholder in placeholders.items():
                    image = panel.locator(selector)
                    expect(image).to_be_hidden()
                    self.assertEqual(placeholder, image.get_attribute("src"))
                expect(save).to_be_hidden()
                self.assertIsNone(save.get_attribute("href"))
                self.assertIsNone(save.get_attribute("download"))
                self.assertNotIn("POST", request_methods)
                context.close()
            finally:
                browser.close()

    def _round_trip(self, selected_speed, symbol_ms):
        from playwright.sync_api import sync_playwright
        from playwright.sync_api import expect

        executable = os.environ.get("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH") or shutil.which("chromium")
        if not executable:
            self.skipTest("System Chromium is required")
        payload = "Mobile send: Grüße 🌍"
        incoming = "Rx café ☕"
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=executable,
                headless=True,
                args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"],
            )
            try:
                context = browser.new_context(
                    viewport={"width": 390, "height": 844},
                    is_mobile=True,
                    has_touch=True,
                )
                context.add_cookies([{
                    "name": app.config.get("SESSION_COOKIE_NAME", "session"),
                    "value": self.cookie,
                    "url": self.base_url,
                }])
                page = context.new_page()
                response = page.goto(self.base_url + "/quick-share", wait_until="networkidle")
                self.assertEqual(200, response.status)
                container = page.locator("[data-acoustic-share]")
                container.locator("summary").tap()
                self.assertTrue(container.is_visible())
                text_input = page.locator("[data-acoustic-text]")
                result = page.locator("[data-acoustic-result]")
                status = page.locator("[data-acoustic-status]")
                band = page.locator("[data-acoustic-band]")
                fec = page.locator("[data-acoustic-fec]")
                speed = page.locator("[data-acoustic-speed]")
                send = page.locator("[data-acoustic-send]")
                receive = page.locator("[data-acoustic-receive]")

                self.assertTrue(text_input.is_visible())
                self.assertTrue(send.is_visible())
                self.assertTrue(receive.is_visible())
                self.assertEqual("audible", band.input_value())
                self.assertEqual("hamming", fec.input_value())
                self.assertEqual("fast", speed.input_value())
                text_input.fill(payload)
                speed.select_option(selected_speed)
                fec.select_option("repeat3")
                send.tap()
                expect(status).to_contain_text(
                    re.compile(r"complete|abgeschlossen", re.I),
                    timeout=15000,
                )

                # Feed a genuine modem waveform into the real receiver through a
                # Web Audio MediaStreamDestination, replacing only getUserMedia.
                # The page's decoder, framing, FEC, and output UI remain real.
                page.evaluate("""({incoming, symbolMs}) => {
                  const sampleRate = 48000;
                  const context = new AudioContext({sampleRate});
                  const pcm = window.AcousticCodec.encode(incoming, {sampleRate, band: 'audible', fec: 'repeat3', symbolMs});
                  const leadSilence = 24000;
                  const buffer = context.createBuffer(1, leadSilence + pcm.length + 4096, sampleRate);
                  const channel = buffer.getChannelData(0);
                  channel.set(pcm, leadSilence);
                  const destination = context.createMediaStreamDestination();
                  const source = context.createBufferSource();
                  source.buffer = buffer;
                  source.connect(destination);
                  Object.defineProperty(navigator.mediaDevices, 'getUserMedia', {
                    configurable: true,
                    value: async constraints => {
                      window.__acousticGetUserMediaConstraints = constraints;
                      await context.resume();
                      source.start();
                      return destination.stream;
                    }
                  });
                  window.__acousticTestAudio = {context, source, destination};
                }""", {"incoming": incoming, "symbolMs": symbol_ms})
                receive.tap()
                expect(result).to_have_value(incoming, timeout=15000)
                self.assertEqual(incoming, result.input_value())
                self.assertEqual("audio", page.evaluate("window.__acousticGetUserMediaConstraints.audio ? 'audio' : ''"))
                self.assertLessEqual(
                    page.locator("[data-acoustic-share]").evaluate("el => el.scrollWidth"),
                    page.locator("[data-acoustic-share]").evaluate("el => el.clientWidth") + 1,
                    "Acoustic share controls should fit the mobile viewport",
                )
                self.assertTrue(page.locator("[data-acoustic-stop]").is_disabled())
                context.close()
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
