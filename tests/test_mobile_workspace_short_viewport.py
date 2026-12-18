"""Checks for the compact action menu in short browser windows."""
import os
import re
import shutil
import unittest
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


ROOT = Path(__file__).resolve().parents[1]
CSS = ROOT / "static" / "css" / "mobile-workspace.css"


class CompactActionMenuTests(unittest.TestCase):
    def test_short_viewport_keeps_scroll_inside_the_menu(self):
        styles = CSS.read_text(encoding="utf-8")
        menu = re.search(r"\.so-fab-menu \{([^}]+)\}", styles)[1]
        self.assertIn("box-sizing: border-box;", menu)
        self.assertIn("max-height: max(0px, calc(100vh - 160px", menu)
        self.assertIn("max-height: max(0px, calc(100dvh - 160px", menu)
        self.assertIn("overflow-y: auto;", menu)
        self.assertIn("min-height: 48px;", styles)


class CompactActionMenuLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        required = os.environ.get("SIMPLEOFFICE_SHORT_WORKSPACE_BROWSER") == "1"
        if required and sync_playwright is None:
            raise RuntimeError("The required short-viewport test needs Playwright")
        cls.chromium_path = None if required else shutil.which("chromium")
        if not required and (sync_playwright is None or not cls.chromium_path):
            raise unittest.SkipTest("Chromium and Playwright are needed for layout checks")

    def test_short_window_keeps_first_and_last_actions_reachable(self):
        # Use the production stylesheet with an already open menu. Opening,
        # closing and action order are covered in test_mobile_workspace_browser.
        fixture = (
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<style>{CSS.read_text(encoding="utf-8")}</style>'
            '<div class="so-fab-wrap"><div class="so-fab-menu">'
            + ''.join(f'<button class="so-fab-action">Aktion {i}</button>' for i in range(1, 5))
            + '</div><button class="so-fab">+</button></div>'
        )
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=self.chromium_path)
            try:
                for width, height in ((740, 360), (390, 844), (1280, 720)):
                    with self.subTest(width=width, height=height):
                        page = browser.new_page(viewport={"width": width, "height": height},
                                                has_touch=True)
                        page.set_content(fixture)
                        menu = page.locator(".so-fab-menu")
                        if width == 1280:
                            self.assertFalse(menu.is_visible())
                            page.close()
                            continue
                        actions = menu.get_by_role("button")
                        self.assertGreaterEqual(menu.bounding_box()["y"], 7)
                        self.assertGreaterEqual(actions.first.bounding_box()["height"], 48)
                        self.assertEqual(width, page.evaluate("document.documentElement.scrollWidth"))
                        if height == 360:
                            self.assertTrue(menu.evaluate("(el) => el.scrollHeight > el.clientHeight"))
                            actions.last.focus()
                            self.assertGreater(menu.evaluate("(el) => el.scrollTop"), 0)
                            self.assertLessEqual(
                                actions.last.bounding_box()["y"] + actions.last.bounding_box()["height"],
                                menu.bounding_box()["y"] + menu.bounding_box()["height"],
                            )
                        page.close()
            finally:
                browser.close()
