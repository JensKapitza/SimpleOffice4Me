"""Mobile workspace: quick-access bar and contextual action button markers."""
from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

from bs4 import BeautifulSoup

try:
    from tests.http_api_fixture import PublicHttpTestCase
except ImportError:  # `unittest discover -s tests` puts tests/ on sys.path
    from http_api_fixture import PublicHttpTestCase


ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "static" / "js" / "mobile_workspace.js"
STYLES = ROOT / "static" / "css" / "mobile-workspace.css"


class MobileWorkspaceTests(PublicHttpTestCase):
    def test_layout_embeds_mobile_bar_fab_and_assets(self):
        html = self.client.get("/documents/").get_data(as_text=True)
        for marker in (
            "data-mobile-bar", "data-mobile-fab", "data-mobile-fab-menu",
            "mobile-workspace.css", "mobile_workspace.js",
        ):
            self.assertIn(marker, html)
        for href in ("/documents/quick-search", "/documents/calendar", "/documents/",
                     "/tasks/", "/chat/"):
            self.assertIn(f'href="{href}"', html)

    def test_fab_toggle_precedes_its_actions_in_keyboard_order(self):
        html = self.client.get("/documents/").get_data(as_text=True)
        page = BeautifulSoup(html, "html.parser")
        toggle = page.select_one("[data-mobile-fab-toggle]")
        menu = page.select_one("[data-mobile-fab-menu]")
        self.assertEqual(menu["id"], toggle["aria-controls"])
        self.assertEqual("false", toggle["aria-expanded"])
        self.assertTrue(menu.has_attr("hidden"))
        order = page.select("[data-mobile-fab-toggle], [data-mobile-action]")
        self.assertIs(toggle, order[0])
        self.assertIs(toggle.parent, menu.parent)
        self.assertEqual("button", toggle["type"])
        self.assertEqual(["event", "capture", "task", "resubmit", "copy", "share"],
                         [node["data-mobile-action"] for node in order[1:]])
        self.assertFalse(any(node.has_attr("tabindex") for node in order))
        links = {node["data-mobile-action"]: node.get("href") for node in menu.select("a[data-mobile-action]")}
        self.assertEqual({"event": "/documents/calendar", "capture": "/documents/#capture-first",
                          "task": "/tasks/", "resubmit": "/tasks/#new-task"}, links)

    def test_fab_lists_contextual_actions(self):
        html = self.client.get("/documents/").get_data(as_text=True)
        for action in ("event", "capture", "task", "resubmit", "copy", "share"):
            self.assertIn(f'data-mobile-action="{action}"', html)
        self.assertIn("data-mobile-feedback", html)
        self.assertIn("/tasks/#new-task", html)

    def test_mobile_workspace_stays_out_of_kids_mode(self):
        html = self.client.get("/kids/").get_data(as_text=True)
        self.assertNotIn("data-mobile-bar", html)
        self.assertNotIn("data-mobile-fab", html)
        self.assertIn("data-kids-header", html)

    def test_workspace_script_stays_safe(self):
        script = SCRIPT.read_text(encoding="utf-8")
        self.assertNotIn("innerHTML", script)
        self.assertIn("navigator.share", script)
        self.assertIn("clipboard", script)
        self.assertIn("aria-current", script)
        self.assertIn("getSelection", script)

    def test_workspace_styles_keep_desktop_clean_and_targets_large(self):
        css = STYLES.read_text(encoding="utf-8")
        self.assertIn("@media (max-width: 991.98px)", css)
        self.assertIn("min-height: 64px", css)
        self.assertIn("width: 56px", css)
        self.assertIn("min-height: 48px", css)
        self.assertIn("safe-area-inset-bottom", css)
        self.assertIn('html[data-so-keyboard-open="1"] .so-fab-wrap', css)


class MobileWorkspaceNavigationTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js is required for frontend tests")
    def test_mobile_navigation_has_one_current_destination(self):
        script = ROOT / "tests" / "mobile_workspace_navigation.test.cjs"
        result = subprocess.run(
            [shutil.which("node"), "--test", str(script)],
            capture_output=True, text=True, timeout=30, check=False,
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
