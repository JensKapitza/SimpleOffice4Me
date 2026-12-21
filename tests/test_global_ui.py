from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]


class GlobalUiQuickWinsTest(unittest.TestCase):
    def test_layout_loads_accessibility_helpers_after_translations(self):
        layout = (ROOT / "templates" / "layout.html").read_text(encoding="utf-8")
        self.assertIn('class="skip-link" href="#main-content"', layout)
        self.assertLess(layout.index("js/i18n.js"), layout.index("js/global_ui.js"))

    def test_helper_has_keyboard_and_repeat_submit_guards(self):
        script = (ROOT / "static" / "js" / "global_ui.js").read_text(encoding="utf-8")
        self.assertIn('key === "/"', script)
        self.assertIn('key === "k"', script)
        self.assertIn('event.ctrlKey || event.metaKey', script)
        self.assertIn('input.type = "search"', script)
        self.assertIn('setAttribute("role", "search")', script)
        self.assertIn('form.dataset.allowMultipleSubmit', script)
        self.assertIn('setAttribute("aria-busy", "true")', script)
        self.assertIn('window.addEventListener("pageshow"', script)
        self.assertIn('rel.add("noopener")', script)

    @unittest.skipUnless(shutil.which("node"), "Node.js not installed")
    def test_shared_search_keyboard_dispatch(self):
        suite = Path(__file__).with_name("search_shortcuts.test.cjs")
        result = subprocess.run(["node", "--test", str(suite)], capture_output=True,
                                text=True, timeout=30, check=False)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_mobile_nav_dropdown_toggles_do_not_close_the_navbar(self):
        script = (ROOT / "static" / "js" / "global_ui.js").read_text(encoding="utf-8")
        dropdown_guard = 'navLink.matches(\'[data-bs-toggle="dropdown"]\')'
        href_guard = 'navLink.getAttribute("href") === "#"' 
        collapse_hide = 'window.bootstrap.Collapse.getOrCreateInstance(collapse, {toggle: false}).hide()'
        self.assertIn(dropdown_guard, script)
        self.assertIn(href_guard, script)
        self.assertIn(collapse_hide, script)
        self.assertLess(script.index(dropdown_guard), script.index(collapse_hide))


if __name__ == "__main__":
    unittest.main()
