"""Exercise the WebView-facing motion UI in real Chromium with a synthetic native bridge."""
import importlib.util
import os
import threading
import unittest

from werkzeug.serving import make_server

from app import app
from app.datalogger_store import DataLoggerStore
from tests.http_api_fixture import PublicHttpTestCase


@unittest.skipUnless(importlib.util.find_spec("playwright"), "install the optional browser test dependency")
class AndroidMotionBrowserTest(PublicHttpTestCase):
    def test_nfc_gate_waits_for_delayed_top_level_shim(self):
        from playwright.sync_api import Error, sync_playwright
        from tools.android_nfc_fallback_acceptance import wait_native_nfc
        from playwright.sync_api import TimeoutError as PlaywrightTimeout

        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(executable_path=os.environ.get("SIMPLEOFFICE_TEST_CHROMIUM") or None)
            except Error as exc:
                if "Executable doesn't exist" in str(exc):
                    self.skipTest("install Playwright Chromium")
                raise
            with browser:
                page = browser.new_page()
                origin = "http://127.0.0.1:8765"
                page.route(f"{origin}/**", lambda route: route.fulfill(
                    status=200, content_type="text/html", body="<button>Visible</button>",
                ))
                page.goto(f"{origin}/other")
                page.evaluate("window.SimpleOfficeNativeNfc = {start() {}}")
                with self.assertRaises(PlaywrightTimeout):
                    wait_native_nfc(page, timeout=200)

                page.goto(f"{origin}/inventory")
                with self.assertRaises(PlaywrightTimeout):
                    wait_native_nfc(page, timeout=200)
                self.assertTrue(page.locator("button").is_visible())
                page.evaluate("""() => {
                    setTimeout(() => { window.SimpleOfficeNativeNfc = {start() {}}; }, 275);
                }""")
                wait_native_nfc(page, timeout=3000)

    def test_preview_does_not_store_before_trusted_save(self):
        from playwright.sync_api import Error, sync_playwright

        store = DataLoggerStore(app.config["DOCUMENT_ROOT"])
        motion = store.create_channel("Bewegung", "owner", unit="m/s²")
        turn = store.create_channel("Drehung", "owner", unit="rad/s")
        light = store.create_channel("Licht", "owner", unit="lx")
        cookie_name = app.config["SESSION_COOKIE_NAME"]
        cookie = self.client.get_cookie(cookie_name)
        self.assertIsNotNone(cookie)
        server = make_server("127.0.0.1", 0, app, threaded=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        origin = f"http://127.0.0.1:{server.server_port}"
        try:
            with sync_playwright() as pw:
                try:
                    browser = pw.chromium.launch(executable_path=os.environ.get("SIMPLEOFFICE_TEST_CHROMIUM") or None)
                except Error as exc:
                    if "Executable doesn't exist" in str(exc):
                        self.skipTest("install Playwright Chromium")
                    raise
                try:
                    context = browser.new_context(service_workers="block")
                    context.add_cookies([{"name": cookie_name, "value": cookie.value, "url": origin}])
                    page = context.new_page()
                    self._exercise_timeout(page, origin, store, motion)
                    page = context.new_page()
                    self._exercise(page, origin, store, motion, turn)
                    self._exercise_light(context.new_page(), origin, store, light)
                finally:
                    browser.close()
        finally:
            server.shutdown()
            thread.join(5)

    def _exercise_light(self, page, origin, store, light):
        from playwright.sync_api import expect

        page.add_init_script("""
            window.SimpleOfficeAndroid = {requestMotion(token, nonce, kind) {
                window.SimpleOfficeAndroidMotion.result(nonce, kind, 'captured', 85.5);
                return 'pending';
            }};
        """)
        page.goto(origin + "/datalogger/android-motion")
        page.evaluate("SimpleOfficeAndroidMotion.bind('fixture', 'device', false, false, ['light', 'unsupported'])")
        expect(page.locator('[data-motion-kind="pressure"]')).to_be_disabled()
        expect(page.locator('[data-motion-availability="pressure"]')).to_have_text("Nicht verfügbar")
        page.locator('[data-motion-kind="light"]').click()
        expect(page.locator("[data-motion-status]")).to_contain_text("85,5 lx")
        self.assertEqual([], store.samples(light))
        page.locator("#motion-new-channel-name").fill("Handy-Licht")
        page.locator("[data-motion-create]").click()
        expect(page.locator("[data-motion-series-status]")).to_contain_text("Messkanal angelegt")
        expect(page.locator("[name=value]")).to_have_value("85.5")
        chosen = page.locator("#motion-channel").input_value()
        self.assertNotEqual(light, chosen)
        self.assertEqual([], store.samples(chosen))
        self.assertEqual("lx", store.channel(chosen)["unit"])
        page.locator("[data-motion-run]").click()
        expect(page.locator("[data-motion-series-status]")).to_contain_text("Gespeichert: 1.", timeout=4000)
        page.locator("[data-motion-stop]").click()
        expect(page.locator("[data-motion-series-status]")).to_contain_text("Dauermessung gestoppt")
        self.assertEqual([85.5], [sample["value"] for sample in store.samples(chosen)])
        self.assertEqual([], store.samples(light))

    def _exercise_timeout(self, page, origin, store, motion):
        from playwright.sync_api import expect

        page.add_init_script("window.SimpleOfficeAndroid = {requestMotion() {return 'pending';}}")
        page.clock.install()
        page.goto(origin + "/datalogger/android-motion")
        measure = page.locator('[data-motion-kind="acceleration"]')
        reconnect = page.locator("[data-motion-reconnect]")
        page.evaluate("SimpleOfficeAndroidMotion.bind('fixture', 'lost', true, false)")
        measure.click()
        expect(page.locator("[data-motion-status]")).to_contain_text("Einzelmessung wird gelesen")
        page.clock.fast_forward(9001)
        expect(reconnect).to_be_visible()
        expect(measure).to_be_disabled()
        page.evaluate("SimpleOfficeAndroidMotion.result('lost','acceleration','captured',99)")
        expect(page.locator("[data-motion-save] button")).to_be_disabled()
        expect(page.locator("[name=value]")).to_have_value("")
        self.assertEqual([], store.samples(motion))
        with page.expect_navigation():
            reconnect.click()
        expect(reconnect).to_be_hidden()
        page.evaluate("SimpleOfficeAndroidMotion.bind('fixture', 'fresh', true, false)")
        measure.click()
        page.evaluate("SimpleOfficeAndroidMotion.result('lost','acceleration','captured',99)")
        expect(page.locator("[name=value]")).to_have_value("")
        page.evaluate("SimpleOfficeAndroidMotion.result('fresh','acceleration','blocked',null)")
        expect(page.locator("[data-motion-status]")).to_contain_text("Sitzung oder Berechtigung")
        expect(page.locator("[name=value]")).to_have_value("")
        expect(page.locator("[data-motion-save] button")).to_be_disabled()
        expect(measure).to_be_enabled()
        measure.click()
        page.evaluate("SimpleOfficeAndroidMotion.result('fresh','acceleration','captured',13)")
        expect(page.locator("[name=value]")).to_have_value("13")
        page.clock.fast_forward(9001)
        expect(reconnect).to_be_hidden()
        self.assertEqual([], store.samples(motion))

    def _exercise(self, page, origin, store, motion, turn):
        page.add_init_script("""
            window.motionRequests = [];
            window.SimpleOfficeAndroid = {requestMotion(token,nonce,kind) {
                window.motionRequests.push(kind);
                window.SimpleOfficeAndroidMotion.result('stale',kind,'captured',99);
                window.SimpleOfficeAndroidMotion.result(nonce,kind,'captured',13);
                return 'pending';
            }};
        """)
        page.goto(origin + "/datalogger/android-motion")
        measure = page.locator('[data-motion-kind="acceleration"]')
        self.assertTrue(measure.is_disabled())
        page.evaluate("SimpleOfficeAndroidMotion.bind('fixture', 'active', true, false)")
        self.assertTrue(page.locator('[data-motion-kind="angular_speed"]').is_disabled())
        measure.evaluate("(b) => b.click()")  # synthetic DOM event, not a user gesture
        self.assertEqual([], page.evaluate("motionRequests"))
        measure.click()
        self.assertIn("13 m/s²", page.locator("[data-motion-status]").inner_text())
        self.assertEqual([], store.samples(motion))
        self.assertTrue(page.locator(f'option[value="{turn}"]').is_disabled())
        page.locator("#motion-channel").select_option(motion)
        page.evaluate("SimpleOfficeAndroidMotion.clear()")
        self.assertTrue(page.locator("[data-motion-save] button").is_disabled())
        self.assertEqual([], store.samples(motion))
        page.evaluate("SimpleOfficeAndroidMotion.bind('fixture', 'new-session', true, false)")
        measure.click()
        page.locator("#motion-channel").select_option(motion)
        page.locator("[data-motion-save] button").click()
        page.wait_for_url(f"**/datalogger/channels/{motion}")
        self.assertEqual([13], [s["value"] for s in store.samples(motion)])
