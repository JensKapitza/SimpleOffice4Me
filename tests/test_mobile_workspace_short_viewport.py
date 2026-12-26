"""Short mobile action menu: CSS geometry and isolated production JS."""
import os
import re
import unittest
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

ROOT = Path(__file__).resolve().parents[1]
CSS = ROOT / "static/css/mobile-workspace.css"
JS = ROOT / "static/js/mobile_workspace.js"


class CompactActionMenuTests(unittest.TestCase):
    def test_short_viewport_keeps_scroll_inside_the_menu(self):
        styles = CSS.read_text(encoding="utf-8")
        menu = re.search(r"\.so-fab-menu \{([^}]+)\}", styles)[1]
        for marker in ("box-sizing: border-box", "100vh - 160px", "100dvh - 160px",
                       "overflow-y: auto", "overscroll-behavior-y: contain"):
            self.assertIn(marker, menu)
        self.assertIn("min-height: 48px", styles)
        for height in (360, 390, 844):
            for inset in (0, 20):
                available = max(0, height - 160 - inset)
                self.assertEqual(8, height - 88 - inset - 64 - available)


class CompactActionMenuLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get("SIMPLEOFFICE_SHORT_WORKSPACE_BROWSER") != "1":
            raise unittest.SkipTest("Opt-in Chromium geometry and keyboard acceptance")
        if sync_playwright is None:
            raise RuntimeError("Required short-viewport test needs Playwright")

    def test_short_window_keeps_first_and_last_actions_reachable(self):
        fixture = ('<!doctype html><meta name="viewport" content="width=device-width, initial-scale=1">'
                   f'<style>{CSS.read_text(encoding="utf-8")}</style>'
                   '<button id="outside">Outside</button><nav data-mobile-bar></nav>'
                   '<div class="so-fab-wrap" data-mobile-fab><div class="so-fab-menu" data-mobile-fab-menu hidden>'
                   + ''.join(f'<button type="button" class="so-fab-action" data-mobile-action="{name}">{label}</button>'
                             for name, label in (("event", "Termin erstellen"), ("capture", "Dokument erfassen"),
                                 ("task", "Aufgabe anlegen"), ("resubmit", "Wiedervorlage anlegen"),
                                 ("copy", "Text kopieren"), ("share", "Teilen")))
                   + '<span data-mobile-feedback role="status" aria-live="polite"></span></div>'
                   '<button type="button" class="so-fab" data-mobile-fab-toggle aria-expanded="false">+</button></div>')
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                # 640x360 models a reduced CSS layout viewport (1280x720 at 2x), not physical pinch zoom.
                for width, height in ((740, 360), (390, 844), (1280, 720), (640, 360)):
                    with self.subTest(width=width, height=height):
                        page = browser.new_page(viewport={"width": width, "height": height},
                                                has_touch=width < 992, is_mobile=width < 992)
                        try:
                            origin = "http://mobile-workspace.test/tasks/"
                            page.route("**/*", lambda route: route.fulfill(status=200, content_type="text/html", body=fixture)
                                       if route.request.url == origin else route.abort())
                            page.goto(origin)
                            page.add_script_tag(content=JS.read_text(encoding="utf-8"))
                            menu = page.locator(".so-fab-menu")
                            toggle = page.locator("[data-mobile-fab-toggle]")
                            self.assertFalse(menu.is_visible())
                            if width == 1280:
                                self.assertFalse(toggle.is_visible())
                                continue
                            toggle.press("Enter")
                            self.assertTrue(menu.is_visible())
                            self.assertEqual("true", toggle.get_attribute("aria-expanded"))
                            actions = menu.locator("[data-mobile-action]:not([hidden])")
                            self.assertEqual(["resubmit", "task", "copy", "share"], actions.evaluate_all(
                                "els => els.map(el => el.dataset.mobileAction)"))
                            self.assertGreaterEqual(menu.bounding_box()["y"], 7)
                            self.assertEqual(width, page.evaluate("document.documentElement.scrollWidth"))
                            for action in (actions.first, actions.last):
                                self.assertGreaterEqual(action.bounding_box()["height"], 48)
                            self.assertEqual(height == 360, menu.evaluate("el => el.scrollHeight > el.clientHeight"))
                            if height == 360:
                                actions.last.focus()
                                self.assertGreater(menu.evaluate("el => el.scrollTop"), 0)
                                self.assertLessEqual(actions.last.bounding_box()["y"] + actions.last.bounding_box()["height"],
                                                     menu.bounding_box()["y"] + menu.bounding_box()["height"])
                            page.keyboard.press("Escape")
                            self.assertFalse(menu.is_visible())
                            self.assertEqual("false", toggle.get_attribute("aria-expanded"))
                            self.assertTrue(toggle.evaluate("el => el === document.activeElement"))
                            toggle.press("Space")
                            self.assertTrue(menu.is_visible())
                            page.locator("#outside").click()
                            self.assertFalse(menu.is_visible())
                            self.assertEqual("false", toggle.get_attribute("aria-expanded"))
                        finally:
                            page.close()
            finally:
                browser.close()
