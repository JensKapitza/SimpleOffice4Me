"""Kitchen safety game: config unit tests plus page integration tests."""
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

# Keep this module runnable both via `discover -s tests` and via
# `python -m unittest tests.test_kids_kitchen` from the repository root.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from http_api_fixture import PublicHttpTestCase  # noqa: E402

from app import app  # noqa: E402
from app import kids_kitchen  # noqa: E402


ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "templates" / "kids" / "kitchen.html"
DASHBOARD = ROOT / "templates" / "kids" / "dashboard.html"
LOGIC = ROOT / "static" / "js" / "kids_kitchen_logic.js"
SCRIPT = ROOT / "static" / "js" / "kids_kitchen.js"
STYLES = ROOT / "static" / "css" / "kids_kitchen.css"


class KidsKitchenConfigTests(unittest.TestCase):
    def test_levels_cover_ages_two_to_ten(self):
        self.assertEqual({"2-3", "4-5", "6-7", "8-10"}, set(kids_kitchen.KITCHEN_LEVELS))
        self.assertEqual(["knob-off"], kids_kitchen.KITCHEN_LEVELS["2-3"]["steps"])
        self.assertEqual(
            ["hot-plate", "knob-off"], kids_kitchen.KITCHEN_LEVELS["4-5"]["steps"]
        )
        self.assertEqual(
            ["pot-away", "knob-off", "check-off"],
            kids_kitchen.KITCHEN_LEVELS["6-7"]["steps"],
        )
        self.assertEqual(
            ["knob-off", "cool-down", "handles-in", "fetch-adult"],
            kids_kitchen.KITCHEN_LEVELS["8-10"]["steps"],
        )

    def test_levels_grow_with_age_and_stay_short(self):
        previous = 0
        for level_id in ("2-3", "4-5", "6-7", "8-10"):
            level = kids_kitchen.KITCHEN_LEVELS[level_id]
            self.assertEqual({"ageDe", "ageEn", "steps"}, set(level))
            self.assertTrue(level["ageDe"].strip())
            self.assertTrue(level["ageEn"].strip())
            self.assertGreaterEqual(len(level["steps"]), 1)
            self.assertLessEqual(len(level["steps"]), 4)
            self.assertGreaterEqual(len(level["steps"]), previous)
            previous = len(level["steps"])
            self.assertEqual(len(set(level["steps"])), len(level["steps"]))

    def test_every_step_has_a_button_in_the_template(self):
        template = TEMPLATE.read_text(encoding="utf-8")
        steps = set()
        for level in kids_kitchen.KITCHEN_LEVELS.values():
            steps.update(level["steps"])
        for step in sorted(steps):
            self.assertIn(f'data-step="{step}"', template)

    def test_blueprint_is_registered(self):
        self.assertIn("kids_kitchen", app.blueprints)
        blueprint = app.blueprints["kids_kitchen"]
        self.assertEqual("/kids/kitchen", blueprint.url_prefix)


class KidsKitchenPageTests(PublicHttpTestCase):
    def test_kitchen_page_renders_game_shell(self):
        response = self.client.get("/kids/kitchen/")
        self.assertEqual(200, response.status_code)
        html = response.get_data(as_text=True)
        self.assertIn("data-kids-kitchen", html)
        self.assertIn('id="kids-kitchen-config"', html)
        self.assertIn("kids_kitchen.js", html)
        self.assertIn("kids_kitchen_logic.js", html)
        self.assertIn("kids_kitchen.css", html)
        for level in ("2-3", "4-5", "6-7", "8-10"):
            self.assertIn(f'data-level="{level}"', html)
        # The default test account uses English; German is covered in
        # the template source below.
        self.assertIn("Safe in the kitchen", html)
        self.assertIn("Hear again", html)
        self.assertIn("data-speech-status", html)

    def test_template_carries_german_kid_texts(self):
        template = TEMPLATE.read_text(encoding="utf-8")
        for german in ("Sicher in der Küche", "Nochmal hören", "Wie alt bist du?",
                       "Knopf auf 0", "Nochmal spielen"):
            self.assertIn(german, template)

    def test_dashboard_links_the_kitchen_game(self):
        response = self.client.get("/kids/")
        self.assertEqual(200, response.status_code)
        html = response.get_data(as_text=True)
        self.assertIn("/kids/kitchen", html)
        # Rendered in the fixture default English; German lives in the template.
        self.assertIn("Safe in the kitchen", html)
        self.assertIn("Sicher in der Küche", DASHBOARD.read_text(encoding="utf-8"))

    def test_kitchen_page_needs_login(self):
        # PublicHttpTestCase logs in; a fresh client without a session
        # must be redirected to login instead of seeing the game.
        anonymous = app.test_client()
        response = anonymous.get("/kids/kitchen/", follow_redirects=False)
        self.assertIn(response.status_code, (302, 303))

    def test_new_kitchen_files_carry_no_judgement_words(self):
        # Positive-only is a hard rule for this game: no word that marks
        # a childs tap as a mistake, in any new kitchen file.
        for path in (TEMPLATE, LOGIC, SCRIPT, STYLES):
            content = path.read_text(encoding="utf-8")
            with self.subTest(path=path.name):
                self.assertNotIn("wrong", content)
                self.assertNotIn("Falsch", content)
                self.assertNotIn("😟", content)
                self.assertNotIn("is-wrong", content)
                self.assertNotIn("attempt", content)

    def test_stove_is_a_realistic_drawing_not_an_emoji(self):
        template = TEMPLATE.read_text(encoding="utf-8")
        self.assertIn("<svg", template)
        self.assertIn("burner-hot", template)
        self.assertIn("oven-door", template)
        self.assertIn("knob-dial", template)
        self.assertIn("pot-body", template)
        # The stove itself is drawn, not an emoji picture.
        stove = template.split("<svg", 1)[1].split("</svg>", 1)[0]
        self.assertNotIn("🍳", stove)

    def test_step_buttons_are_large_and_labelled(self):
        template = TEMPLATE.read_text(encoding="utf-8")
        buttons = re.findall(r'<button[^>]*data-step="([^"]+)"[^>]*aria-label="([^"]+)"', template)
        self.assertGreaterEqual(len(buttons), 7)
        for step, label in buttons:
            with self.subTest(step=step):
                self.assertTrue(label.strip(), f"{step} needs a spoken label")

    @unittest.skipUnless(shutil.which("node"), "Node.js is needed for browser logic")
    def test_kitchen_logic_node_tests(self):
        result = subprocess.run(
            [shutil.which("node"), "--test", "tests/kids_kitchen.test.cjs"],
            cwd=ROOT, capture_output=True, text=True, check=False, timeout=30,
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
