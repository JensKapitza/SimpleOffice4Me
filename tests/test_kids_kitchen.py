"""Kitchen safety game: config unit tests plus page integration tests."""
import os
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
        self.assertEqual(["fetch-adult"], kids_kitchen.KITCHEN_LEVELS["2-3"]["steps"])
        self.assertEqual(
            ["fetch-adult", "measure"], kids_kitchen.KITCHEN_LEVELS["4-5"]["steps"]
        )
        self.assertEqual(
            ["fetch-adult", "measure", "knob-off"],
            kids_kitchen.KITCHEN_LEVELS["6-7"]["steps"],
        )
        self.assertEqual(
            ["fetch-adult", "measure", "knob-off", "cool-down"],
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
        self.assertIn('data-kids-retry-audio hidden>Play', html)

    def test_single_speech_controls_have_active_card_slots(self):
        from bs4 import BeautifulSoup
        for language in ("de", "en"):
            with self.subTest(language=language):
                self.client.post("/auth/language", data={"language": language}, headers=self._csrf_headers(self.client, "/kids"))
                soup = BeautifulSoup(self.client.get("/kids/kitchen/").data, "html.parser")
                self.assertEqual(1, len(soup.select("[data-kitchen-speech-controls]")))
                self.assertEqual(1, len(soup.select("[data-speech-status]")))
                self.assertEqual(1, len(soup.select("[data-kids-retry-audio]")))
                self.assertEqual(1, len(soup.select('[data-setup] [data-kitchen-speech-slot="setup"] [data-speech-status]')))
                self.assertEqual(1, len(soup.select('[data-play] [data-kitchen-speech-slot="play"]')))
                self.assertEqual(1, len(soup.select('[data-result] [data-kitchen-speech-slot="result"]')))

    def test_template_carries_german_kid_texts(self):
        template = TEMPLATE.read_text(encoding="utf-8")
        for german in ("Sicher in der Küche", "Nochmal hören", "Wie alt bist du?",
                       "Temperaturfühler im Spiel", "Nochmal spielen"):
            self.assertIn(german, template)

    def test_temperature_examples_and_simulation_boundary(self):
        html = self.client.get("/kids/kitchen/").get_data(as_text=True)
        for label in ("20 °C", "40 °C", "100 °C", "game", "keep back", "grown-up"):
            self.assertIn(label, html)
        self.assertNotIn('data-step="pot-away"', html)
        self.assertNotIn('data-step="handles-in"', html)

    def test_primary_action_precedes_stove_in_rendered_markup(self):
        from bs4 import BeautifulSoup
        for language in ("de", "en"):
            with self.subTest(language=language):
                self.client.post("/auth/language", data={"language": language},
                                 headers=self._csrf_headers(self.client, "/kids"))
                html = self.client.get("/kids/kitchen/").get_data(as_text=True)
                self.assertLess(html.index('data-step="fetch-adult"'), html.index("data-stove"))
                soup = BeautifulSoup(html, "html.parser")
                self.assertIsNotNone(soup.select_one('[data-step="fetch-adult"] svg[aria-hidden="true"]'))
                retry = soup.select_one("[data-kids-retry-audio][hidden]")
                self.assertEqual("Abspielen" if language == "de" else "Play", retry.get_text(strip=True))
                self.assertIn("Erwachsene holen" if language == "de" else "Get help from a grown-up",
                              soup.select_one('[data-step="fetch-adult"]').get_text(" ", strip=True))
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
        markers = re.findall(r"<line[^>]*\bdata-active-knob\b[^>]*>", template)
        self.assertEqual(1, len(markers))
        self.assertIn('x1="500"', markers[0])
        self.assertIn("pot-body", template)
        # The stove itself is drawn, not an emoji picture.
        stove = template.split("<svg", 1)[1].split("</svg>", 1)[0]
        self.assertNotIn("🍳", stove)

    def test_step_buttons_are_large_and_labelled(self):
        template = TEMPLATE.read_text(encoding="utf-8")
        buttons = re.findall(r'<button[^>]*data-step="([^"]+)"[^>]*aria-label="([^"]+)"', template)
        self.assertEqual({step for step, _ in buttons}, {'fetch-adult', 'measure', 'knob-off', 'cool-down'})
        for step, label in buttons:
            with self.subTest(step=step):
                self.assertTrue(label.strip(), f"{step} needs a spoken label")

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_KITCHEN_BROWSER") == "1", "requires Chromium")
    def test_mobile_browser_help_probe_and_residual_heat(self):
        from playwright.sync_api import expect, sync_playwright

        def serve(route):
            request_path = "/" + route.request.url.split("/", 3)[-1]
            response = self.client.get(request_path)
            route.fulfill(status=response.status_code, content_type=response.content_type, body=response.data)

        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            ctx = browser.new_context(viewport={"width": 360, "height": 800}, is_mobile=True, has_touch=True)
            try:
                ctx.route("https://kitchen.test/**", serve)
                ctx.route(re.compile(r"^https?://(?!kitchen\.test/)"), lambda route: route.abort())
                page = ctx.new_page()
                for lang, help_text, heat_text in (
                    ("de", "Abstand", "Platte noch heiß"),
                    ("en", "Keep back", "burner still hot"),
                ):
                    self.client.post(
                        "/auth/language", data={"language": lang},
                        headers=self._csrf_headers(self.client, "/kids"),
                    )
                    for width, height in ((390, 650), (1280, 800)):
                        page.set_viewport_size({"width": width, "height": height})
                        page.goto("https://kitchen.test/kids/kitchen/")
                        page.locator('[data-level="2-3"]').click()
                        help_button = page.locator('[data-step="fetch-adult"]')
                        expect(help_button).to_be_visible()
                        for advanced in ("measure", "knob-off", "cool-down"):
                            expect(page.locator(f'[data-step="{advanced}"]')).to_be_hidden()
                        expect(help_button).to_be_focused()
                        geometry = page.evaluate("""() => {
                            const button = document.querySelector('[data-step="fetch-adult"]');
                            const stove = document.querySelector('[data-stove]');
                            const b = button.getBoundingClientRect();
                            const x = b.left + b.width / 2, y = b.top + b.height / 2;
                            return {top: b.top, bottom: b.bottom, left: b.left, right: b.right,
                                    stoveTop: stove.getBoundingClientRect().top,
                                    width: innerWidth, height: innerHeight,
                                    scrollWidth: document.documentElement.scrollWidth,
                                    x, y, hit: button.contains(document.elementFromPoint(x, y))};
                        }""")
                        self.assertTrue(geometry["top"] >= 0 and geometry["bottom"] <= geometry["height"]
                                        and geometry["left"] >= 0 and geometry["right"] <= geometry["width"]
                                        and geometry["bottom"] <= geometry["stoveTop"]
                                        and geometry["scrollWidth"] <= geometry["width"] and geometry["hit"],
                                        f"{lang} {width}x{height}: {geometry}")
                        if width == 390:
                            # Coordinates, not locator.tap(): no automatic scrolling into view.
                            page.touchscreen.tap(geometry["x"], geometry["y"])
                        else:
                            page.keyboard.press("Enter")
                        expect(page.locator("[data-result]")).to_be_visible()
                        page.locator("[data-result-back]").click()
                        expect(page.locator('[data-level="2-3"]')).to_be_focused()
                    page.set_viewport_size({"width": 390, "height": 800})
                    page.locator('[data-level="8-10"]').click()
                    for advanced in ("measure", "knob-off", "cool-down"):
                        expect(page.locator(f'[data-step="{advanced}"]')).to_be_visible()
                    expect(page.locator("[data-prompt]")).to_contain_text(help_text)
                    page.locator('[data-step="knob-off"]').click()
                    expect(page.locator('[data-step="fetch-adult"]')).to_have_class(re.compile("is-next"))
                    expect(page.locator("[data-knob-value]")).to_have_text("9")
                    page.locator('[data-step="fetch-adult"]').click()
                    page.locator('[data-step="measure"]').click()
                    expect(page.locator("[data-temperature]")).to_contain_text("100 °C")
                    page.locator('[data-step="knob-off"]').click()
                    expect(page.locator("[data-active-knob]")).to_have_attribute("x2", "500")
                    expect(page.locator("[data-active-knob]")).to_have_attribute("y2", "224")
                    expect(page.locator("[data-knob-value]")).to_have_text("0")
                    expect(page.locator("[data-stove]")).to_have_class(re.compile("is-off"))
                    expect(page.locator("[data-heat]")).to_contain_text(heat_text)
                    expect(page.locator("[data-hot-plate]")).not_to_have_class(re.compile("is-cool"))
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                    page.locator('[data-step="cool-down"]').click()
                    expect(page.locator("[data-result]")).to_be_visible()
                    expect(page.locator("[data-hot-plate]")).to_have_class(re.compile("is-cool"))
            finally:
                ctx.close()
                browser.close()

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_KITCHEN_BROWSER") == "1", "requires Chromium")
    def test_mobile_browser_retries_rendered_speech_without_new_request(self):
        from playwright.sync_api import expect, sync_playwright

        def serve(route):
            request_path = "/" + route.request.url.split("/", 3)[-1]
            response = self.client.get(request_path)
            route.fulfill(status=response.status_code, content_type=response.content_type, body=response.data)

        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            ctx = browser.new_context(viewport={"width": 390, "height": 650}, has_touch=True)
            try:
                ctx.route("https://kitchen.test/**", serve)
                ctx.route(re.compile(r"^https?://(?!kitchen\.test/)"), lambda route: route.abort())
                page = ctx.new_page()
                page.add_init_script("""(() => {
                  const original = window.fetch;
                  window.fixture = {requests:0, plays:0, players:0, urls:0, revoked:0, unavailable:false};
                  const create = URL.createObjectURL.bind(URL), revoke = URL.revokeObjectURL.bind(URL);
                  URL.createObjectURL = blob => {window.fixture.urls++;return create(blob);};
                  URL.revokeObjectURL = url => {window.fixture.revoked++;return revoke(url);};
                  window.fetch = (url, opts) => {
                    if (String(url).includes('/kids/lernen/sprache')) {
                      window.fixture.requests++;
                      if (window.fixture.unavailable) return Promise.resolve({ok:false,status:503,
                        json:async()=>({error:'piper_unavailable'})});
                      return Promise.resolve({ok:true,
                        headers:{get:()=>'audio/wav'},
                        blob: async()=>new Blob(['mock fixture only'])});
                    }
                    return original(url, opts);
                  };
                  window.Audio = class extends EventTarget {
                    constructor(url) {
                      super(); this.url=url; this.attempts=0; window.fixture.players++;
                    }
                    play() {
                      window.fixture.plays++;
                      if (++this.attempts === 1)
                        return Promise.reject(new DOMException('fixture', 'NotAllowedError'));
                      queueMicrotask(() => {this.dispatchEvent(new Event('playing'));
                        this.dispatchEvent(new Event('ended'));});
                      return Promise.resolve();
                    }
                    pause() {}
                  };
                })();""")
                def require_in_viewport():
                    # No focus(), locator.tap() or scrollIntoView() before this probe.
                    page.wait_for_function("""() => {
                      const b = document.querySelector('[data-kids-retry-audio]');
                      if (!b || b.hidden) return false;
                      const r = b.getBoundingClientRect();
                      const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
                      return r.width > 0 && r.height > 0 && r.left >= 0 && r.top >= 0 &&
                        r.right <= innerWidth && r.bottom <= innerHeight && (hit === b || b.contains(hit));
                    }""", timeout=5000)

                for width, height, lang, label, ready in (
                    (390, 650, "de", "Abspielen", "bereit"), (390, 650, "en", "Play", "ready"),
                    (1280, 800, "de", "Abspielen", "bereit"), (1280, 800, "en", "Play", "ready"),
                ):
                    page.set_viewport_size({"width": width, "height": height})
                    self.client.post("/auth/language", data={"language": lang},
                                     headers=self._csrf_headers(self.client, "/kids"))
                    page.goto("https://kitchen.test/kids/kitchen/")
                    button = page.locator("[data-kids-retry-audio]")
                    status = page.locator("[data-speech-status]")
                    expect(button).to_be_hidden()
                    page.locator('[data-level="2-3"]').tap()
                    expect(button).to_be_visible()
                    expect(button).to_have_text(label)
                    require_in_viewport()
                    expect(page.locator('[data-kitchen-speech-slot="play"] [data-speech-status]')).to_have_count(1)
                    expect(status).to_contain_text(ready)
                    self.assertEqual({"requests":1,"plays":1,"players":1,"urls":1,"revoked":0,"unavailable":False},
                                     page.evaluate("window.fixture"))
                    button.focus()
                    page.keyboard.press("Enter")
                    expect(button).to_be_hidden()
                    expect(status).to_have_text("")
                    expect(page.locator("[data-kids-stop-audio]")).to_be_focused()
                    self.assertEqual({"requests":1,"plays":2,"players":1,"urls":1,"revoked":1,"unavailable":False},
                                     page.evaluate("window.fixture"))
                    page.locator("[data-repeat]").tap()
                    expect(button).to_be_visible()
                    require_in_viewport()
                    page.locator("[data-back]").tap()
                    expect(page.locator('[data-level="2-3"]')).to_be_focused()
                    expect(button).to_be_hidden()
                    expect(status).to_have_text("")
                    self.assertEqual({"requests":2,"plays":3,"players":2,"urls":2,"revoked":2,"unavailable":False},
                                     page.evaluate("window.fixture"))
                    page.evaluate("window.fixture.unavailable=true")
                    page.locator('[data-level="2-3"]').tap()
                    expect(button).to_be_hidden()
                    expect(status).to_contain_text("Optionale Komponenten" if lang == "de" else "Optional components")
                    self.assertEqual({"requests":3,"plays":3,"players":2,"urls":2,"revoked":2,"unavailable":True},
                                     page.evaluate("window.fixture"))
                    page.evaluate("window.fixture.unavailable=false")
                    page.locator('[data-step="fetch-adult"]').tap()
                    expect(page.locator("[data-result]")).to_be_visible()
                    expect(button).to_be_visible()
                    require_in_viewport()
                    expect(page.locator('[data-kitchen-speech-slot="result"] [data-speech-status]')).to_have_count(1)
                    expect(page.locator("[data-speech-status]")).to_have_count(1)
            finally:
                ctx.close()
                browser.close()

    @unittest.skipUnless(shutil.which("node"), "Node.js is needed for browser logic")
    def test_kitchen_logic_node_tests(self):
        result = subprocess.run(
            [shutil.which("node"), "--test", "tests/kids_kitchen.test.cjs"],
            cwd=ROOT, capture_output=True, text=True, check=False, timeout=30,
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
