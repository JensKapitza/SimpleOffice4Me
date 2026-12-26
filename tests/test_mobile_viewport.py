from __future__ import annotations

import os
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class MobileViewportRegressionTests(unittest.TestCase):
    def test_layout_loads_mobile_viewport_assets(self):
        layout = (ROOT / "templates" / "layout.html").read_text(encoding="utf-8")
        self.assertIn("css/mobile-viewport.css", layout)
        self.assertIn("js/mobile_viewport.js", layout)
        self.assertLess(layout.index("js/global_ui.js"), layout.index("js/mobile_viewport.js"))

    def test_visual_viewport_tracks_android_keyboard_without_user_agent_sniffing(self):
        script = (ROOT / "static" / "js" / "mobile_viewport.js").read_text(encoding="utf-8")
        self.assertIn("window.visualViewport", script)
        self.assertIn("--so-keyboard-inset", script)
        self.assertIn("--so-visual-viewport-height", script)
        self.assertIn("rawInset >= 80", script)
        self.assertIn("scrollIntoView", script)
        self.assertIn('document.addEventListener("focusin"', script)
        self.assertNotIn("userAgent", script)

    @unittest.skipUnless(shutil.which("node"), "requires Node for the viewport DOM simulation")
    def test_zoom_and_keyboard_behavior(self):
        subprocess.run(["node", "--test", "tests/mobile_viewport.test.cjs"], cwd=ROOT, check=True)

    def test_mobile_css_keeps_sticky_actions_above_keyboard(self):
        css = (ROOT / "static" / "css" / "mobile-viewport.css").read_text(encoding="utf-8")
        self.assertIn('html[data-so-keyboard-open="1"] .sticky-bottom', css)
        self.assertIn("bottom: var(--so-keyboard-inset)", css)
        self.assertIn("env(safe-area-inset-bottom)", css)
        self.assertIn("scroll-margin-bottom", css)
        self.assertIn(".modal-dialog-scrollable", css)

    def test_android_build_metadata_is_embedded_and_only_read_in_native_wrapper(self):
        script = (ROOT / "static" / "js" / "mobile_viewport.js").read_text(encoding="utf-8")
        gradle = (ROOT / "android" / "apk" / "app" / "build.gradle").read_text(encoding="utf-8")
        self.assertIn("if (!window.SimpleOfficeAndroid) return", script)
        self.assertIn('fetch("/static/android-build.json"', script)
        self.assertIn('cache: "no-store"', script)
        self.assertIn('badge.id = "android-build-info"', script)
        self.assertIn("APK ${version} · ${architecture}", script)
        self.assertIn("static/android-build.json", gradle)
        self.assertIn("architecture: architecture", gradle)
        self.assertIn("python: pythonRuntimeVersion", gradle)
        self.assertIn("min_sdk: 24", gradle)
        self.assertIn("target_sdk: 36", gradle)

    def test_native_android_shell_gets_a_global_history_back_button(self):
        script = (ROOT / "static" / "js" / "mobile_viewport.js").read_text(encoding="utf-8")
        self.assertIn('document.getElementById("android-history-back")', script)
        self.assertIn('button.id = "android-history-back"', script)
        self.assertIn('window.history.back()', script)
        self.assertIn('window.location.assign("/")', script)
        self.assertIn('SimpleOfficeI18n?.text("Zurück", "Back")', script)
        self.assertIn("button.textContent = backLabel", script)


class MobileViewportBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get("SIMPLEOFFICE_MOBILE_VIEWPORT_BROWSER") != "1":
            raise unittest.SkipTest("Opt-in Chromium viewport acceptance")
        from playwright.sync_api import sync_playwright
        cls.playwright = staticmethod(sync_playwright)

    def fixture(self, page):
        css = (ROOT / "static/css/mobile-viewport.css").read_text(encoding="utf-8")
        workspace = (ROOT / "static/css/mobile-workspace.css").read_text(encoding="utf-8")
        page.set_content('<!doctype html><meta name="viewport" content="width=device-width, initial-scale=1">'
                         f'<style>{css}\n{workspace}</style>'
                         '<input id="editor" aria-label="Synthetic editor">'
                         '<div class="so-fab-wrap"><button class="so-fab">+</button></div>')
        page.add_script_tag(content=(ROOT / "static/js/mobile_viewport.js").read_text(encoding="utf-8"))
        page.locator("#editor").focus()

    def assert_no_keyboard(self, page):
        page.wait_for_function("""() => document.documentElement.style.getPropertyValue('--so-visual-viewport-height')
            === Math.round(window.visualViewport.height) + 'px'""")
        self.assertTrue(page.locator("#editor").evaluate("node => node === document.activeElement"))
        self.assertIsNone(page.locator("html").get_attribute("data-so-keyboard-open"))
        self.assertEqual("0px", page.locator("html").evaluate(
            "node => node.style.getPropertyValue('--so-keyboard-inset')"))

    def test_pinch_zoom_no_keyboard_state(self):
        with self.playwright() as pw:
            browser = pw.chromium.launch()
            try:
                for width, height in ((390, 844), (740, 360)):
                    with self.subTest(width=width, height=height):
                        page = browser.new_page(viewport={"width": width, "height": height},
                                                is_mobile=True, has_touch=True)
                        try:
                            self.fixture(page)
                            self.assert_no_keyboard(page)
                            cdp = page.context.new_cdp_session(page)
                            cdp.send("Emulation.setPageScaleFactor", {"pageScaleFactor": 2.0})
                            page.wait_for_function("() => window.visualViewport.scale > 1.8")
                            self.assertGreater(page.evaluate("""() => Math.max(document.documentElement.clientHeight,
                                window.innerHeight) - window.visualViewport.height"""), 80)
                            self.assert_no_keyboard(page)
                            self.assertNotEqual("none", page.locator(".so-fab-wrap").evaluate(
                                "node => getComputedStyle(node).display"))
                            cdp.send("Emulation.setPageScaleFactor", {"pageScaleFactor": 1.0})
                            page.wait_for_function("() => Math.abs(window.visualViewport.scale - 1) < 0.02")
                            self.assert_no_keyboard(page)
                        finally:
                            page.close()
            finally:
                browser.close()

    def test_reduced_layout_viewport_proxy_no_keyboard_state(self):
        with self.playwright() as pw:
            browser = pw.chromium.launch()
            try:
                page = browser.new_page(viewport={"width": 1280, "height": 720})
                try:
                    self.fixture(page)
                    self.assert_no_keyboard(page)
                    self.assertEqual("none", page.locator(".so-fab-wrap").evaluate(
                        "node => getComputedStyle(node).display"))
                    # Proxy of a 2x page-zoom CSS layout viewport; not a native zoom command.
                    page.set_viewport_size({"width": 640, "height": 360})
                    page.wait_for_function("""() => document.documentElement.clientHeight === 360
                        && Math.abs(window.visualViewport.scale - 1) < 0.02""")
                    self.assert_no_keyboard(page)
                    self.assertNotEqual("none", page.locator(".so-fab-wrap").evaluate(
                        "node => getComputedStyle(node).display"))
                finally:
                    page.close()
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
