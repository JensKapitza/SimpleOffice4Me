"""One explicit local Kids voice selection, without changing Reader or Mail."""
from pathlib import Path
import os
import tempfile
import wave
from bs4 import BeautifulSoup
from types import SimpleNamespace
from urllib.parse import parse_qs, urldefrag, urljoin
from unittest import TestCase, skipUnless
from unittest.mock import patch

from app import app, kids_piper_assets, optional_local_setup
from app.settings_store import SettingsStore
from tests.http_api_fixture import PublicHttpTestCase

SETUP = "/setup/optional"
SELECT = SETUP + "/kids-general-voice"
SPEECH = "/kids/lernen/sprache"


def _is_voice_setup_document_response(response, origin, main_frame):
    request = response.request
    return (urldefrag(response.url).url == origin + SETUP
            and request.method == "GET" and request.resource_type == "document"
            and request.is_navigation_request() and request.frame == main_frame)


class KidsVoiceNavigationContractTests(TestCase):
    def test_setup_document_response_with_fragment_and_without_redirect_reference(self):
        origin = "http://127.0.0.1:8123"
        frame = object()
        request = SimpleNamespace(method="GET", resource_type="document",
                                  is_navigation_request=lambda: True, frame=frame,
                                  redirected_from=None)
        for suffix in ("", "#kids-general-voice"):
            response = SimpleNamespace(url=origin + SETUP + suffix, request=request)
            self.assertTrue(_is_voice_setup_document_response(response, origin, frame))
        for url in (origin + SETUP + "?other=1", origin + SELECT, "http://other.test" + SETUP):
            self.assertFalse(_is_voice_setup_document_response(
                SimpleNamespace(url=url, request=request), origin, frame))
        response = SimpleNamespace(url=origin + SETUP, request=request)
        for changed in (
            {"method": "POST"}, {"resource_type": "xhr"},
            {"is_navigation_request": lambda: False}, {"frame": object()},
        ):
            wrong = SimpleNamespace(**(vars(request) | changed))
            self.assertFalse(_is_voice_setup_document_response(
                SimpleNamespace(url=response.url, request=wrong), origin, frame))


class KidsGeneralVoiceTests(PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        self.root = Path(app.config["DOCUMENT_ROOT"])
        self.root.mkdir(parents=True, exist_ok=True)
        self.voice = self.root / "fixture-kids.onnx"
        self.voice.write_bytes(b"fixture")
        Path(str(self.voice) + ".json").write_text("{}")
        self.default = self.root / "fixture-default.onnx"
        self.default.write_bytes(b"fixture")
        Path(str(self.default) + ".json").write_text("{}")
        self.calls = []
        self._guards = (
            patch.object(kids_piper_assets, "installed_model", return_value=str(self.voice)),
            patch.object(kids_piper_assets, "enabled_model", return_value=""),
            patch.object(kids_piper_assets, "install_package", side_effect=AssertionError("no voice download")),
            patch.object(optional_local_setup, "piper_engine_available", return_value=True),
            patch("app.private_read_aloud.resolve_command", return_value="/fixture/piper"),
            patch("app.audio_output_engine.render_tts", side_effect=self.render),
            patch("app.private_read_aloud.render_tts", side_effect=self.render),
        )
        for guard in self._guards:
            guard.start()
            self.addCleanup(guard.stop)
        self.headers = self._csrf_headers(self.client, SETUP)

    def render(self, text, voice, cache_dir, *, model=None, **_kwargs):
        self.calls.append((text, model))
        path = Path(cache_dir) / "fixture.wav"
        with wave.open(str(path), "wb") as audio:
            audio.setparams((1, 2, 22050, 0, "NONE", "not compressed"))
            audio.writeframes(b"\x01\x00" * 100)
        return path

    def choose(self, action):
        return self.client.post(SELECT, data={"_csrf_token": self.headers["X-CSRF-Token"], "action": action})

    def speak(self, language="de-DE"):
        return self.client.post(SPEECH, headers=self.headers, json={
            "text": "Hilfe in der Kinderküche holen.", "lang": language, "purpose": "instructions"})

    def test_select_and_restore_separate_voice_for_general_kids(self):
        self.assertEqual(self.speak().status_code, 503)
        self.assertEqual(self.choose("select").status_code, 303)
        media = SettingsStore(self.root).settings()["media"]
        self.assertEqual(media["piper_kids_choice"], "thorsten-scratch")
        self.assertEqual(media["piper_reader_choice"], "")
        self.assertEqual(media["piper_model"], "")
        response = self.speak()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.calls[-1][1], str(self.voice))
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(self.choose("restore").status_code, 303)
        self.assertEqual(self.speak().status_code, 503)

    def test_explicit_german_choice_preserves_shared_default_and_english(self):
        SettingsStore(self.root).save({"media": {"piper_model": str(self.default),
                                              "piper_model_en": str(self.default)}}, "admin")
        self.assertEqual(self.choose("select").status_code, 303)
        self.assertEqual(self.speak("de-DE").status_code, 200)
        self.assertEqual(self.calls[-1][1], str(self.voice))
        self.assertEqual(self.speak("en-US").status_code, 200)
        self.assertEqual(self.calls[-1][1], str(self.default))
        media = SettingsStore(self.root).settings()["media"]
        self.assertEqual(media["piper_model"], str(self.default))
        self.assertEqual(media["piper_model_en"], str(self.default))
        self.assertEqual(media["piper_reader_choice"], "")
        with patch.object(kids_piper_assets, "installed_model", return_value=""):
            self.assertEqual(self.speak("de-DE").status_code, 503)
        self.assertEqual(self.speak("en-US").status_code, 200)
        self.assertEqual(self.calls[-1][1], str(self.default))

    def test_visible_controls_show_own_scope_without_auto_selection(self):
        for language, heading, label in (
            ("de", "Deutsche Stimme für alle Kids-Spiele", "Geprüfte deutsche Stimme für Kids verwenden"),
            ("en", "German voice for all Kids games", "Use verified German voice for Kids"),
        ):
            with self.subTest(language=language):
                with self.client.session_transaction() as session:
                    session["simpleoffice_language"] = language
                html = BeautifulSoup(self.client.get(SETUP).data, "html.parser")
                self.assertEqual(html.html["lang"], language)
                card = html.select_one("#kids-general-voice")
                self.assertIsNotNone(card)
                self.assertEqual(card.h2.get_text(strip=True), heading)
                self.assertEqual(card.select_one('button[value="select"]').get_text(strip=True), label)
                self.assertIsNone(card.select_one('button[value="restore"]'))
                self.assertEqual(SettingsStore(self.root).settings()["media"]["piper_kids_choice"], "")

    def test_selection_is_admin_only_and_never_uses_unverified_model(self):
        self.assertEqual(self.client.post(SELECT, data={"action": "select"}).status_code, 403)
        self.assertEqual(self.choose("other").status_code, 400)
        member = app.test_client()
        self._register(self.client, "kids-general-member")
        self._login(member, "kids-general-member")
        token = self._csrf_headers(member, SETUP)
        self.assertEqual(member.post(SELECT, data={"_csrf_token": token["X-CSRF-Token"], "action": "select"}).status_code, 403)
        with patch.object(kids_piper_assets, "installed_model", return_value=""):
            self.assertEqual(self.choose("select").status_code, 303)
            self.assertEqual(SettingsStore(self.root).settings()["media"]["piper_kids_choice"], "")
            self.assertEqual(self.speak().status_code, 503)

    def test_rendered_voice_forms_roundtrip_with_explicit_actions(self):
        media_store = SettingsStore(self.root)
        for language in ("de", "en"):
            with self.subTest(language=language):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = language
                for action, expected in (("select", "thorsten-scratch"), ("restore", "")):
                    page = self.client.get(SETUP)
                    self.assertEqual(200, page.status_code)
                    html = BeautifulSoup(page.data, "html.parser")
                    card = html.select_one("#kids-general-voice")
                    button = card.select_one(f'button[value="{action}"]')
                    self.assertIsNotNone(button)
                    self.assertEqual("submit", button["type"])
                    self.assertEqual("action", button["name"])
                    self.assertFalse(button.has_attr("disabled"))
                    form = button.find_parent("form")
                    self.assertEqual(SELECT, form["action"])
                    self.assertEqual("post", form["method"])
                    token = form.select_one('input[name="_csrf_token"]')["value"]
                    response = self.client.post(form["action"], data={
                        button["name"]: button["value"], "_csrf_token": token,
                    })
                    self.assertEqual(303, response.status_code)
                    self.assertEqual(SETUP + "#kids-general-voice", response.location)
                    self.assertEqual(200, self.client.get(response.location).status_code)
                    self.assertEqual(expected, media_store.settings()["media"]["piper_kids_choice"])
                self.assertEqual("", media_store.settings()["media"]["piper_reader_choice"])
        self.assertEqual([], self.calls)

    def _submit_voice_keyboard(self, page, button, origin, action, expect):
        # Do not send Enter into a background tab or a still-loading document.
        page.wait_for_load_state("load")
        page.bring_to_front()
        page.wait_for_function("document.hasFocus() && document.visibilityState === 'visible'")
        expect(button).to_be_visible()
        expect(button).to_be_enabled()
        button.focus()
        expect(button).to_be_focused()
        self.assertTrue(button.evaluate("""e => {
            const r=e.getBoundingClientRect();
            return document.hasFocus() && document.activeElement===e &&
                r.left>=0 && r.right<=innerWidth+1 && r.width>0;
        }"""))
        def is_post(response):
            return response.url == origin + SELECT and response.request.method == "POST"

        def is_setup_document_get(response):
            # Playwright's intercepted navigation may not retain a redirect
            # reference or may include the destination fragment. The actual
            # POST Location, main-frame navigation and final URL are checked.
            return _is_voice_setup_document_response(response, origin, page.main_frame)

        # One real keyboard action; neither a retry nor a form API fallback.
        # Wait for the actual POST response and its own redirected GET, so the
        # next button is never focused in a document still being replaced.
        try:
            with page.expect_response(is_post) as posted, page.expect_response(is_setup_document_get) as returned:
                page.keyboard.press("Enter")
        except Exception as error:
            # Passive bounded diagnostics only; never retry the key or submit.
            try:
                status = button.evaluate("""e => ({
                    focused: document.activeElement === e,
                    documentFocused: document.hasFocus(),
                    visibleDocument: document.visibilityState === 'visible',
                    enabled: !e.disabled,
                    connected: e.isConnected
                })""", timeout=1000)
            except Exception:
                status = {"buttonAvailable": False}
            error.add_note(f"Kids voice keyboard action {action}: {status}")
            raise
        self.assertEqual(303, posted.value.status)
        location = posted.value.headers.get("location")
        self.assertIsNotNone(location)
        self.assertEqual(origin + SETUP + "#kids-general-voice", urljoin(posted.value.url, location))
        self.assertEqual([action], parse_qs(posted.value.request.post_data or "").get("action"))
        self.assertEqual(200, returned.value.status)
        page.wait_for_load_state("load")
        expect(page).to_have_url(origin + SETUP + "#kids-general-voice")

    @skipUnless(os.environ.get("SIMPLEOFFICE_PIPER_SETUP_BROWSER") == "1", "Requires Chromium")
    def test_kids_voice_selection_keyboard_mobile_and_desktop(self):
        from threading import Thread
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        cookie_name=app.config.get("SESSION_COOKIE_NAME","session")
        with patch.object(optional_local_setup,"queue",side_effect=AssertionError("No install action")), \
             make_server("127.0.0.1",0,app,threaded=True) as server:
            origin=f"http://127.0.0.1:{server.server_port}"
            thread=Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                with sync_playwright() as pw:
                    browser=pw.chromium.launch()
                    for lang,select_label,restore_label in (
                        ("de","Geprüfte deutsche Stimme für Kids verwenden","Vorherige Kids-Stimme wiederherstellen"),
                        ("en","Use verified German voice for Kids","Restore previous Kids voice"),
                    ):
                        with self.client.session_transaction() as state:
                            state["simpleoffice_language"]=lang
                        cookie=self.client.get_cookie(cookie_name)
                        for width in (390,1280):
                            with self.subTest(width=width,lang=lang), browser.new_context(viewport={"width":width,"height":850}) as ctx:
                                # Each viewport/language starts from the same
                                # independent fixture even if a prior subtest failed.
                                # The final restore of this case is still mandatory.
                                SettingsStore(self.root).save({"media": {"piper_kids_choice": ""}}, "fixture")
                                self.assertEqual("", SettingsStore(self.root).settings()["media"]["piper_kids_choice"])
                                ctx.add_cookies([{"name":cookie_name,"value":cookie.value,"url":origin}])
                                ctx.route("**/*",lambda route:route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
                                page=ctx.new_page()
                                posted_actions = []
                                def observe_post(request):
                                    if request.url == origin + SELECT and request.method == "POST":
                                        posted_actions.append(True)
                                page.on("request", observe_post)
                                self.assertEqual(page.goto(origin+SETUP+"#kids-general-voice").status,200)
                                expect(page.locator("html")).to_have_attribute("lang",lang)
                                card=page.locator("#kids-general-voice")
                                button=card.get_by_role("button",name=select_label)
                                self.assertEqual([], posted_actions)
                                self._submit_voice_keyboard(page, button, origin, "select", expect)
                                self.assertEqual([True], posted_actions)
                                restore=card.get_by_role("button",name=restore_label)
                                expect(restore).to_be_visible()
                                self.assertEqual(SettingsStore(self.root).settings()["media"]["piper_kids_choice"],"thorsten-scratch")
                                self._submit_voice_keyboard(page, restore, origin, "restore", expect)
                                self.assertEqual([True, True], posted_actions)
                                expect(card.get_by_role("button",name=select_label)).to_be_visible()
                                self.assertEqual(SettingsStore(self.root).settings()["media"]["piper_kids_choice"],"")
                    browser.close()
            finally:
                server.shutdown()
                thread.join(timeout=5)
        self.assertEqual(self.calls,[])
