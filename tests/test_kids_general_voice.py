"""One explicit local Kids voice selection, without changing Reader or Mail."""
from pathlib import Path
import os
import tempfile
import wave
from bs4 import BeautifulSoup
from unittest import skipUnless
from unittest.mock import patch

from app import app, kids_piper_assets, optional_local_setup
from app.settings_store import SettingsStore
from tests.http_api_fixture import PublicHttpTestCase

SETUP = "/setup/optional"
SELECT = SETUP + "/kids-general-voice"
SPEECH = "/kids/lernen/sprache"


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
                                ctx.add_cookies([{"name":cookie_name,"value":cookie.value,"url":origin}])
                                ctx.route("**/*",lambda route:route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
                                page=ctx.new_page()
                                self.assertEqual(page.goto(origin+SETUP+"#kids-general-voice").status,200)
                                expect(page.locator("html")).to_have_attribute("lang",lang)
                                card=page.locator("#kids-general-voice")
                                button=card.get_by_role("button",name=select_label)
                                button.focus()
                                expect(button).to_be_focused()
                                self.assertTrue(button.evaluate("""e => {
                                    const r=e.getBoundingClientRect();
                                    return r.left>=0 && r.right<=innerWidth+1 && r.width>0;
                                }"""))
                                page.keyboard.press("Enter")
                                restore=card.get_by_role("button",name=restore_label)
                                expect(restore).to_be_visible()
                                self.assertEqual(SettingsStore(self.root).settings()["media"]["piper_kids_choice"],"thorsten-scratch")
                                restore.focus()
                                page.keyboard.press("Enter")
                                expect(card.get_by_role("button",name=select_label)).to_be_visible()
                                self.assertEqual(SettingsStore(self.root).settings()["media"]["piper_kids_choice"],"")
                    browser.close()
            finally:
                server.shutdown()
                thread.join(timeout=5)
        self.assertEqual(self.calls,[])
