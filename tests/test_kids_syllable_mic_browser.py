"""Browser integration with a real Web Audio graph and purely generated PCM.

The fixture supplies its own generated MediaStream, never a physical microphone,
child voice, or saved recording. The production analyser consumes the stream.
"""
from __future__ import annotations

import os
import threading
import unittest

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None

from werkzeug.serving import make_server

from app import app
from tests.http_api_fixture import PublicHttpTestCase
from tests.test_kids_syllable_mic import GAME

SYNTHETIC_INPUT = r"""(() => {
  if (!navigator.mediaDevices) return;
  const state = window.micFixture = {requests: [], played: [], streams: [], deny: false, deferred: false};
  // Signal actual fixture events through DOM selectors: the real page CSP
  // disallows the nested eval used by Playwright's wait_for_function.
  const mark = (event) => document.documentElement.setAttribute('data-mic-fixture-' + event, '');
  const clear = (event) => document.documentElement.removeAttribute('data-mic-fixture-' + event);
  // Start the generated signal source on the preceding trusted level click,
  // not in parallel with the production context on the microphone click.
  // This graph is confined to the synthetic fixture and never uses speakers.
  document.addEventListener('click', event => {
    if (!event.isTrusted || !event.target.closest?.('[data-syll-level="clap"]') || state.producer) return;
    state.producer = new AudioContext();
    state.producerReady = state.producer.resume().then(() => mark('producer-ready'), error => {
      mark('producer-failed');
      throw error;
    });
  }, {capture: true});
  const rawPlay = HTMLMediaElement.prototype.play;
  HTMLMediaElement.prototype.play = function (...args) {
    if (state.current) {
      state.played.push(state.current.track.readyState);
      mark('played');
    }
    return rawPlay.apply(this, args);
  };
  navigator.mediaDevices.getUserMedia = async (constraints) => {
    state.requests.push(constraints);
    if (state.deny) throw new DOMException('test denial', 'NotAllowedError');
    await state.producerReady;
    const context = state.producer;
    const destination = context.createMediaStreamDestination();
    const track = destination.stream.getAudioTracks()[0];
    state.current = {context, destination, track};
    state.streams.push(track);
    if (state.deferred) await new Promise(resolve => {
      state.release = () => {
        const check = () => {
          if (track.readyState === 'ended') mark('late-track-ended');
          else requestAnimationFrame(check);
        };
        requestAnimationFrame(check);
        resolve();
      };
      mark('grant-pending');
    });
    return destination.stream;
  };
  state.feed = (sounds, ms) => {
    const {context, destination} = state.current;
    const rate = context.sampleRate;
    const buffer = context.createBuffer(1, Math.ceil(rate * ms / 1000), rate);
    const pcm = buffer.getChannelData(0);
    let seed = 700821;
    const noise = () => (seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0) / 0x80000000 - 1;
    for (let i = 0; i < pcm.length; ++i) {
      const t = i * 1000 / rate;
      let v = noise() * .0008;
      for (const [start, duration, kind, hz = 200, amplitude = kind === 'clap' ? .8 : .25] of sounds) {
        const n = t - start;
        if (n < 0 || n >= duration) continue;
        if (kind === 'clap') v += noise() * amplitude * Math.exp(-n / 10);
        if (kind === 'noise') v += noise() * .24;
        if (kind === 'loud-noise') v += noise() * .6;
        if (kind === 'voice') {
          const phase = n * 2 * Math.PI * hz / 1000;
          v += amplitude * Math.min(1, n / 12, (duration - n) / 12) *
            (.78 * Math.sin(phase) + .18 * Math.sin(phase * 2) + .1 * Math.sin(phase * 3));
        }
      }
      pcm[i] = v;
    }
    const source = context.createBufferSource();
    clear('signal-finished');
    source.addEventListener('ended', () => mark('signal-finished'), {once: true});
    source.buffer = buffer;
    source.connect(destination);
    source.start(context.currentTime + .05);
  };
})();"""


@unittest.skipIf(sync_playwright is None, "Playwright extra and browser required")
class SyllableMicrophoneBrowserTests(PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        self.client.post("/documents/settings/language", data={"language": "de"},
                         headers=self._csrf_headers(self.client))
        self.server = make_server("127.0.0.1", 0, app, threaded=True)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        cookie = self.client.get_cookie(app.config.get("SESSION_COOKIE_NAME", "session"))
        self.cookie = {"name": cookie.key, "value": cookie.value, "url": self.origin}

    def _stop(self):
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.server.server_close()

    @staticmethod
    def _launch(playwright):
        engine = os.getenv("SIMPLEOFFICE_SYLLABLE_BROWSER", "chromium")
        if engine == "firefox":
            return playwright.firefox.launch()
        if engine == "chromium":
            return playwright.chromium.launch(
                args=["--use-fake-device-for-media-stream"],
                executable_path=os.getenv("SIMPLEOFFICE_SYLLABLE_CHROMIUM_EXECUTABLE") or None,
            )
        raise ValueError(f"Unknown test browser: {engine}")

    def _game(self, browser, viewport=None):
        options = {"viewport": viewport, "has_touch": viewport["width"] == 390} if viewport else {}
        context = browser.new_context(service_workers="block", **options)
        context.add_cookies([self.cookie])
        context.add_init_script(SYNTHETIC_INPUT)
        page = context.new_page()
        outside = []
        page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(self.origin + "/")
                   else (outside.append(r.request.url), r.abort()))
        page.goto(self.origin + "/kids/", wait_until="domcontentloaded")
        with page.expect_response(self.origin + GAME) as game_response:
            page.locator(f'main a[href="{GAME}"]').click()
        expect(page).to_have_url(self.origin + GAME)
        policy = game_response.value.headers.get("content-security-policy", "")
        self.assertIn("script-src ", policy)
        self.assertNotIn("'unsafe-eval'", policy)
        page.wait_for_load_state("domcontentloaded")
        self.assertTrue(page.evaluate("() => !!(window.KidsSyllables && window.KidsSyllableMic && window.micFixture)"))
        # Reorder shipped dictionary rows only for a deterministic three-syllable
        # task. Use the public level click and original prompts/answer UI.
        page.evaluate("""() => {
          const words = window.KidsSyllables.WORDS.de;
          const favorites = ['Banane', 'Tomate', 'Giraffe'];
          words.splice(0, words.length, ...favorites.map(name => words.find(row => row.word === name)));
          Math.random = () => .99;
        }""")
        page.locator('[data-syll-level="clap"]').click()
        expect(page.locator("html[data-mic-fixture-producer-ready]")).to_be_attached()
        page.locator('[data-syll-mic] summary').click()
        self.assertEqual(page.evaluate("micFixture.requests.length"), 0)
        return context, page, outside

    def test_voiced_blocks_review_and_example_input_are_separate(self):
        with sync_playwright() as pw, self._launch(pw) as browser:
            context, page, outside = self._game(browser)
            try:
                voice = page.locator('[data-syll-mic-mode="voice"]')
                status = page.locator("[data-syll-mic-status]")
                count = page.locator("[data-syll-mic-count]")
                meter = page.locator("[data-syll-mic-level]")
                expect(meter).to_be_hidden()
                voice.click()
                expect(status).to_contain_text("Jetzt bist du dran")
                expect(meter).to_be_visible()
                expect(meter).to_have_attribute("value", "0")
                expect(page.locator("[data-syll-mic-target]")).to_have_text("3")
                self.assertTrue(page.evaluate("micFixture.requests.every(option => option.video === false && option.audio)"))
                page.evaluate("micFixture.feed([[220,220,'voice',210],[630,230,'voice',300],[1050,250,'voice',370]], 1900)")
                expect(meter).not_to_have_attribute("value", "0")
                expect(count).to_have_text("3")
                self.assertTrue(page.locator("[data-syll-next]").is_hidden(),
                                "Measurement must not automatically commit an answer")
                page.locator(".kids-syll-example").click()
                expect(status).to_contain_text("Nach dem Ton")
                expect(meter).to_be_hidden()
                expect(meter).to_have_attribute("value", "0")
                self.assertEqual(page.evaluate("micFixture.current.track.readyState"), "ended")
                expect(page.locator("html[data-mic-fixture-played]")).to_be_attached()
                self.assertTrue(page.evaluate("micFixture.played.every(state => state === 'ended')"))
                self.assertEqual(page.evaluate("micFixture.requests.length"), 1)
                expect(count).to_have_text("3")
                page.locator("[data-syll-mic-subtract]").click()
                page.locator("[data-syll-mic-use]").click()
                expect(status).to_contain_text("passt noch nicht")
                expect(count).to_have_text("2")
                page.locator("[data-syll-mic-add]").click()
                page.locator("[data-syll-mic-use]").click()
                expect(page.locator("[data-syll-next]")).to_be_visible()
                self.assertEqual(outside, [])
            finally:
                context.close()

    def test_attenuated_real_webaudio_voice_and_claps_count_at_phone_and_desktop_widths(self):
        with sync_playwright() as pw, self._launch(pw) as browser:
            for width in (390, 1280):
                with self.subTest(width=width):
                    context, page, outside = self._game(browser, viewport={"width": width, "height": 844})
                    try:
                        count = page.locator("[data-syll-mic-count]")
                        status = page.locator("[data-syll-mic-status]")
                        voice = page.locator('[data-syll-mic-mode="voice"]')
                        clap = page.locator('[data-syll-mic-mode="clap"]')
                        voice.click()
                        expect(status).to_contain_text("Jetzt bist du dran")
                        page.evaluate("micFixture.feed([[220,260,'voice',240,.009],"
                                      "[710,260,'voice',320,.009],[1180,260,'voice',300,.009]], 1850)")
                        expect(page.locator("[data-syll-mic-level]")).not_to_have_attribute("value", "0")
                        expect(count).to_have_text("3", timeout=6500)
                        expect(page.locator("[data-syll-next]")).to_be_hidden()
                        clap.click()
                        expect(status).to_contain_text("Jetzt bist du dran")
                        expect(count).to_have_text("0")
                        page.evaluate("micFixture.feed([[220,52,'clap',180,.07],[310,42,'clap',180,.056],"
                                      "[720,52,'clap',180,.07],[1180,52,'clap',180,.07]], 1700)")
                        expect(page.locator("[data-syll-mic-level]")).not_to_have_attribute("value", "0")
                        expect(count).to_have_text("3", timeout=6500)
                        expect(page.locator("[data-syll-next]")).to_be_hidden()
                        page.locator("[data-syll-mic-use]").click()
                        expect(page.locator("[data-syll-next]")).to_be_visible()
                        self.assertEqual(page.evaluate("micFixture.current.track.readyState"), "ended")
                        self.assertEqual(outside, [])
                    finally:
                        context.close()

    def test_audible_uncounted_voice_hint_clears_after_count(self):
        with sync_playwright() as pw, self._launch(pw) as browser:
            for width in (390, 1280):
                with self.subTest(width=width):
                    context, page, outside = self._game(browser, viewport={"width": width, "height": 844})
                    try:
                        hint = page.locator("[data-syll-mic-voice-hint]")
                        count = page.locator("[data-syll-mic-count]")
                        meter = page.locator("[data-syll-mic-level]")
                        expect(hint).to_be_attached()
                        expect(hint).to_have_attribute("role", "status")
                        expect(hint).to_have_attribute("aria-live", "polite")
                        expect(hint).to_have_attribute("aria-atomic", "true")
                        expect(hint).to_have_text("")
                        self.assertFalse(hint.evaluate("node => node.hasAttribute('hidden')"))
                        # Observe writes to an already present live region; no speech-engine inference.
                        page.evaluate("""() => {
                          const hint = document.querySelector('[data-syll-mic-voice-hint]');
                          window.voiceHintUpdates = [];
                          const observer = new MutationObserver(() => window.voiceHintUpdates.push(hint.textContent));
                          observer.observe(hint, {childList:true, characterData:true, subtree:true});
                        }""")
                        voice = page.locator('[data-syll-mic-mode="voice"]')
                        if width == 390:
                            voice.tap()
                        else:
                            voice.focus()
                            page.keyboard.press("Enter")
                        expect(page.locator("[data-syll-mic-status]")).to_contain_text("Jetzt bist du dran")
                        expect(hint).to_have_text("")
                        expect(meter).to_have_attribute("value", "0")
                        page.evaluate("micFixture.feed([[220,3000,'voice',200,.004],[3510,320,'voice',210]], 4300)")
                        message = "Ton kommt an. Sprich das Wort langsam mit kurzen Pausen oder tippe auf die Hände."
                        expect(hint).to_have_text(message, timeout=6500)
                        expect(hint).to_be_visible()
                        expect(meter).not_to_have_attribute("value", "0")
                        expect(count).to_have_text("0")
                        expect(count).to_have_text("1", timeout=6500)
                        expect(hint).to_have_text("")
                        self.assertEqual([message, ""], page.evaluate("window.voiceHintUpdates"))
                        self.assertTrue(page.locator("[data-syll-next]").is_hidden())
                        self.assertEqual(outside, [])
                        pause = page.locator("[data-syll-mic-pause]")
                        if width == 390:
                            pause.tap()
                        else:
                            pause.focus()
                            page.keyboard.press("Enter")
                        self.assertEqual(page.evaluate("micFixture.current.track.readyState"), "ended")
                    finally:
                        context.close()

    def test_sustained_level_guidance_shares_existing_live_region(self):
        with sync_playwright() as pw, self._launch(pw) as browser:
            for width in (390, 1280):
                with self.subTest(width=width):
                    context, page, outside = self._game(browser, viewport={"width": width, "height": 844})
                    try:
                        hint = page.locator("[data-syll-mic-voice-hint]")
                        expect(hint).to_have_count(1)
                        expect(page.locator("[data-syll-mic-hint]")).to_have_count(0)
                        expect(hint).to_have_text("")
                        page.evaluate("""() => {
                          const hint = document.querySelector('[data-syll-mic-voice-hint]');
                          window.levelHintUpdates = [];
                          new MutationObserver(() => window.levelHintUpdates.push(hint.textContent))
                            .observe(hint, {childList:true, characterData:true, subtree:true});
                        }""")
                        clap = page.locator('[data-syll-mic-mode="clap"]')
                        if width == 390:
                            clap.tap()
                        else:
                            clap.focus()
                            page.keyboard.press("Enter")
                        expect(page.locator("[data-syll-mic-status]")).to_contain_text("Jetzt bist du dran")
                        quiet = "Noch kein nutzbares Mikrofonsignal. Sprich oder klatsche etwas lauter. Bleibt der Balken bei 0, prüfe das Mikrofon."
                        loud = "Hier ist es gerade sehr laut. Versuch es in einem ruhigeren Moment – oder tippe einfach auf die Hände."
                        expect(hint).to_have_text(quiet, timeout=10000)
                        expect(hint).to_be_visible()
                        page.evaluate("micFixture.feed([[120,7600,'loud-noise']], 8000)")
                        expect(hint).to_have_text(loud, timeout=10000)
                        expect(page.locator("[data-syll-mic-count]")).to_have_text("0")
                        self.assertTrue(page.locator("[data-syll-next]").is_hidden())
                        pause = page.locator("[data-syll-mic-pause]")
                        if width == 390:
                            pause.tap()
                        else:
                            pause.focus()
                            page.keyboard.press("Enter")
                        expect(hint).to_have_text("")
                        self.assertEqual([quiet, "", loud, ""], page.evaluate("window.levelHintUpdates"))
                        self.assertEqual(page.evaluate("micFixture.current.track.readyState"), "ended")
                        self.assertEqual(outside, [])
                    finally:
                        context.close()

    def test_clap_impulses_noise_denial_and_late_grant_from_old_task(self):
        with sync_playwright() as pw, self._launch(pw) as browser:
            context, page, outside = self._game(browser)
            try:
                clap = page.locator('[data-syll-mic-mode="clap"]')
                voice = page.locator('[data-syll-mic-mode="voice"]')
                status = page.locator("[data-syll-mic-status]")
                count = page.locator("[data-syll-mic-count]")
                page.evaluate("micFixture.deny = true")
                clap.click()
                expect(status).to_contain_text("Kein Mikrofonzugriff")
                expect(page.locator(".kids-syll-clap")).to_be_enabled()
                page.locator(".kids-syll-clap").click()
                expect(page.locator('.kids-syll-dot').first).to_have_text("●")
                page.evaluate("micFixture.deny = false")
                clap.click()
                expect(status).to_contain_text("Jetzt bist du dran")
                page.evaluate("micFixture.feed([[220,50,'clap'],[305,45,'clap'],[710,510,'noise']], 1500)")
                expect(page.locator("html[data-mic-fixture-signal-finished]")).to_be_attached()
                expect(count).to_have_text("1")
                page.evaluate("micFixture.feed([[220,52,'clap'],[660,52,'clap']], 1100)")
                expect(count).to_have_text("3")
                page.locator("[data-syll-mic-pause]").click()
                self.assertEqual(page.evaluate("micFixture.current.track.readyState"), "ended")
                page.evaluate("micFixture.deferred = true")
                voice.click()
                expect(page.locator("html[data-mic-fixture-grant-pending]")).to_be_attached()
                self.assertEqual(page.evaluate("micFixture.current.track.readyState"), "live")
                page.locator("[data-syll-back]").click()
                page.evaluate("micFixture.release()")
                expect(page.locator("html[data-mic-fixture-late-track-ended]")).to_be_attached()
                self.assertEqual(page.evaluate("micFixture.current.track.readyState"), "ended")
                expect(page.locator("[data-syll-mic]")).to_be_hidden()
                expect(page.locator('[data-syll-level="rhyme"]')).to_be_visible()
                self.assertEqual(outside, [])
            finally:
                context.close()
