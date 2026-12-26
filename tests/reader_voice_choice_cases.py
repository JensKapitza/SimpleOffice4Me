"""Voice-choice regression cases using the private Reader route fixture."""
from __future__ import annotations

import os
import re
import unittest

from bs4 import BeautifulSoup

from app import app


class ReaderVoiceChoiceCases:
    def test_reader_voice_choices_use_localized_names_but_keep_the_original_codes(self):
        pdf = self.document("voice-choice.pdf", self.pdf())
        text = self.document("voice-choice.txt", b"Local test text")
        paths = (f"/documents/reader/{pdf['document_id']}", f"/documents/reader/{text['document_id']}/text")
        for language, labels in (
            ("de", ("App-Standard", "🇩🇪 Deutsch · Deutsch", "🇬🇧 English · Englisch")),
            ("en", ("App default", "🇩🇪 Deutsch · German", "🇬🇧 English · English")),
        ):
            with self.client.session_transaction() as state:
                state["simpleoffice_language"] = language
            for path in paths:
                with self.subTest(path=path, language=language):
                    response = self.client.get(path)
                    self.assertEqual(200, response.status_code)
                    page = BeautifulSoup(response.data, "html.parser")
                    self.assertEqual(language, page.html["lang"])
                    select = page.select_one("[data-speech-language]")
                    self.assertEqual("true", select["data-no-help"])
                    self.assertEqual("reader-voice-language-note", select["aria-describedby"])
                    self.assertIn("not the interface language" if language == "en" else "nicht die Sprache der Oberfläche",
                                  page.select_one("#reader-voice-language-note").get_text(strip=True))
                    options = select.select("option")
                    self.assertEqual(["", "de", "en"], [opt["value"] for opt in options])
                    self.assertEqual(list(labels), [opt.get_text(strip=True) for opt in options])
                    self.assertFalse(any(opt.has_attr("selected") for opt in options))
                    self.assertTrue(all(opt["translate"] == "no" for opt in options[1:]))
        self.assertEqual([], self.spoken)

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_READER_VOICE_BROWSER") == "1", "requires Chromium")
    def test_voice_language_select_is_keyboard_accessible_without_changing_ui_language(self):
        from threading import Thread

        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        documents = [
            (self.document("voice-demo.txt", b"Local test text"), "/text"),
            (self.document("voice-demo.pdf", self.pdf()), ""),
        ]
        cookie_name = app.config.get("SESSION_COOKIE_NAME", "session")
        with make_server("127.0.0.1", 0, app, threaded=True) as server, sync_playwright() as pw:
            origin = f"http://127.0.0.1:{server.server_port}"
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with pw.chromium.launch() as browser:
                    for language, label, action, expected, voice_label, message in (
                        ("de", "Vorlesesprache", "Vorlesen", "en", "🇬🇧 English · Englisch", "Die gewählte Stimme"),
                        ("en", "Voice language", "Read aloud", "de", "🇩🇪 Deutsch · German", "The selected voice"),
                    ):
                        with self.client.session_transaction() as state:
                            state["simpleoffice_language"] = language
                        session_cookie = self.client.get_cookie(cookie_name)
                        for width in (390, 1280):
                            with self.subTest(width=width, language=language), browser.new_context(
                                viewport={"width": width, "height": 900}, service_workers="block",
                            ) as context:
                                context.add_cookies([{"name": cookie_name, "value": session_cookie.value, "url": origin}])
                                context.route("**/*", lambda route: route.continue_()
                                              if route.request.url.startswith(origin + "/") else route.abort())
                                page = context.new_page()
                                calls = []
                                for doc, suffix in documents:
                                    def mock_speech(route):
                                        calls.append(route.request.post_data_json)
                                        route.fulfill(status=503, json={"error": "piper_unavailable"})

                                    speech_url = origin + self.route(doc)
                                    page.route(speech_url, mock_speech)
                                    try:
                                        url = origin + f"/documents/reader/{doc['document_id']}{suffix}"
                                        self.assertEqual(200, page.goto(url).status)
                                        panel = page.locator("[data-reader-read-aloud]")
                                        select = panel.locator("select[data-speech-language]")
                                        expect(select).to_have_accessible_name(re.compile(re.escape(label)))
                                        expect(select).to_have_value("")
                                        start = panel.get_by_role("button", name=action, exact=True)
                                        expect(start).to_be_enabled()
                                        self.assertTrue(select.evaluate(
                                            "node => node.getBoundingClientRect().right <= document.documentElement.clientWidth"
                                        ))
                                        before = len(calls)
                                        select.focus()
                                        select.press("ArrowDown")
                                        if expected == "en":
                                            select.press("ArrowDown")
                                        expect(select).to_have_value(expected)
                                        expect(select.locator("option:checked")).to_have_text(voice_label)
                                        self.assertEqual(before, len(calls))
                                        select.press("Tab")
                                        expect(start).to_be_focused()
                                        start.press("Enter")
                                        expect(panel.locator("[data-speech-status]")).to_contain_text(message)
                                        self.assertEqual(before + 1, len(calls))
                                        self.assertEqual(expected, calls[-1]["voice_language"])
                                        expect(page).to_have_url(url)
                                        expect(page.locator("html")).to_have_attribute("lang", language)
                                    finally:
                                        page.unroute(speech_url, mock_speech)
            finally:
                server.shutdown()
                thread.join(timeout=5)
