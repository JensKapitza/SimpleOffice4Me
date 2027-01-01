"""Owner-only private history navigation; synthetic local drafts, no provider."""
import os
import threading
import unittest
from unittest.mock import patch

from bs4 import BeautifulSoup
from flask import render_template

from app import app
from app.agent_profile_drafts import create_draft, remove_draft
from app.db import get_db
from app.password_security import hash_password
from app.private_agent_transcripts import append_owner_draft, create_private_thread
from tests.http_api_fixture import PublicHttpTestCase


class PrivateAgentHistoryListTests(PublicHttpTestCase):
    path = "/chat/private-agent"
    marker = "Synthetic secret draft <img src=x>"
    owner_name = "Synthetic private profile"
    foreign_name = "Foreign synthetic profile"

    def setUp(self):
        super().setUp()
        with app.app_context():
            db = get_db()
            self.owner = int(db.execute("SELECT id FROM user WHERE username='owner'").fetchone()[0])
            self.foreign = int(db.execute("INSERT INTO user(username,password,is_admin) VALUES (?,?,1)",
                                         ("other-history-admin", hash_password("test-only-api-password"))).lastrowid)
            db.commit()
            foreign_profile = create_draft(db, self.foreign, 1, (self.foreign_name, "assistant", "local", ""))
            self.foreign_thread = create_private_thread(db, self.foreign, 1, foreign_profile)
        self.other = app.test_client()
        self._login(self.other, "other-history-admin")

    def create_history(self, name):
        response = self.client.post("/chat/agents", data={"name": name, "role": "assistant", "provider": "local", "model": ""},
                                    headers=self._csrf_headers(self.client, "/chat/agents"))
        self.assertEqual(303, response.status_code)
        with app.app_context():
            db = get_db()
            profile = db.execute("SELECT profile_id FROM agent_profile_draft WHERE owner_id=? AND name=?",
                                 (self.owner, name)).fetchone()[0]
            thread = create_private_thread(db, self.owner, 1, profile)
            append_owner_draft(db, self.owner, 1, thread, self.marker)
        return profile, thread

    def retire_history(self, profile):
        path = "/chat/agents/" + profile + "/remove"
        page = self.client.get("/chat/agents/" + profile)
        revision = BeautifulSoup(page.data, "html.parser").select_one("[data-agent-remove-form] input[name=revision]")["value"]
        response = self.client.post(path, data={"confirm_remove": "1", "revision": revision},
                                    headers=self._csrf_headers(self.client, "/chat/agents/" + profile))
        self.assertEqual(303, response.status_code)

    @patch("app.chat_agent_first_turn.manual_reply", side_effect=AssertionError("history must not call a provider"))
    def test_owner_navigation_retired_history_no_snippets_or_foreign_admin(self, provider):
        profile, thread = self.create_history(self.owner_name)
        _, active = self.create_history("Another synthetic profile")
        for language in ("de", "en"):
            with self.client.session_transaction() as state:
                state["simpleoffice_language"] = language
            chat = BeautifulSoup(self.client.get("/chat/").data, "html.parser")
            profiles = next(a["href"] for a in chat.select("a[href]") if a["href"] == "/chat/agents")
            cards = BeautifulSoup(self.client.get(profiles).data, "html.parser")
            self.assertEqual(self.path, cards.select_one("[data-private-agent-history-list]")["href"])
            for card in cards.select("[data-agent-profile]"):
                link = card.select_one("[data-agent-first-turn]")
                self.assertIn(card.select_one("[data-agent-name]").get_text(strip=True), link["aria-label"])
            result = self.client.get(self.path)
            self.assertEqual(200, result.status_code)
            self.assertEqual("private, no-store", result.headers["Cache-Control"])
            self.assertEqual("no-referrer", result.headers["Referrer-Policy"])
            dom = BeautifulSoup(result.data, "html.parser")
            self.assertEqual({self.path + "/" + thread, self.path + "/" + active},
                             {a["href"] for a in dom.select("[data-private-history-open]")})
            self.assertNotIn(self.marker.encode(), result.data)
            self.assertNotIn(self.foreign_thread.encode(), result.data)
            self.assertNotIn(self.foreign_name.encode(), result.data)
            self.assertIsNone(dom.select_one("[data-web-export-toolbar]"))
        self.retire_history(profile)
        result = self.client.get(self.path)
        dom = BeautifulSoup(result.data, "html.parser")
        retired = dom.select_one("[data-retired-profile]").parent
        self.assertEqual(self.path + "/" + thread, retired.select_one("[data-private-history-open]")["href"])
        self.assertNotIn(self.owner_name.encode(), result.data)
        history = self.client.get(retired.select_one("[data-private-history-open]")["href"])
        self.assertEqual(200, history.status_code)
        self.assertIn("read-only", BeautifulSoup(history.data, "html.parser").get_text(" "))
        self.assertEqual(self.path, BeautifulSoup(history.data, "html.parser").select_one("[data-private-agent-history-list]")["href"])
        other = self.other.get(self.path)
        self.assertIn(self.foreign_thread.encode(), other.data)
        self.assertNotIn(thread.encode(), other.data)
        self.assertNotIn(active.encode(), other.data)
        self.assertEqual(404, self.other.get(self.path + "/" + thread).status_code)
        self.assertEqual(302, app.test_client().get(self.path).status_code)
        self.assertEqual(400, self.client.get(self.path + "?owner=" + str(self.foreign)).status_code)
        self.assertIn(self.client.post(self.path, data={}, headers=self._csrf_headers(self.client, self.path)).status_code, (404, 405))
        with app.app_context():
            db = get_db()
            self.assertEqual(2, db.execute("SELECT COUNT(*) FROM private_agent_thread WHERE owner_id=?", (self.owner,)).fetchone()[0])
            self.assertEqual(2, db.execute("SELECT COUNT(*) FROM private_agent_entry e JOIN private_agent_thread t ON t.thread_id=e.thread_id WHERE t.owner_id=?", (self.owner,)).fetchone()[0])
        with self.client.session_transaction() as state:
            state["web_export_read_only"] = True
        export = self.client.get(self.path)
        self.assertEqual((403, b""), (export.status_code, export.data))
        provider.assert_not_called()

    def test_revocation_and_projection_change_during_render_are_neutral(self):
        profile, thread = self.create_history(self.owner_name)

        def retire(*args, **kwargs):
            html = render_template(*args, **kwargs)
            self.assertTrue(remove_draft(get_db(), self.owner, 1, profile))
            return html

        with patch("app.chat_private_agent.render_template", side_effect=retire):
            response = self.client.get(self.path)
        self.assertEqual((409, b""), (response.status_code, response.data))
        self.assertIn(thread.encode(), self.client.get(self.path).data)

        def revoke(*args, **kwargs):
            html = render_template(*args, **kwargs)
            db = get_db()
            db.execute("UPDATE user SET is_disabled=1,auth_version=auth_version+1 WHERE id=?", (self.owner,))
            db.commit()
            return html

        with patch("app.chat_private_agent.render_template", side_effect=revoke):
            response = self.client.get(self.path)
        self.assertEqual((403, b""), (response.status_code, response.data))
        self.assertEqual("private, no-store", response.headers["Cache-Control"])
        self.assertEqual(302, self.client.get(self.path).status_code)

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_AGENT_LOCAL_BROWSER") == "1", "prepared Chromium runner")
    def test_retired_history_by_keyboard_390_1280(self):
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        profile, thread = self.create_history(self.owner_name)
        self.retire_history(profile)

        def walk(page, control):
            for _ in range(120):
                page.keyboard.press("Tab")
                if control.evaluate("el => el === document.activeElement"):
                    break
            expect(control).to_be_focused()
            page.keyboard.press("Enter")

        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            origin = f"http://127.0.0.1:{server.server_port}"
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(executable_path=os.environ.get("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH") or None)
                    try:
                        for width, lang in ((390, "de"), (1280, "en")):
                            with self.subTest(width=width, lang=lang):
                                with self.client.session_transaction() as state:
                                    state["simpleoffice_language"] = lang
                                name = app.config.get("SESSION_COOKIE_NAME", "session")
                                cookie = self.client.get_cookie(name)
                                context = browser.new_context(viewport={"width": width, "height": 850})
                                try:
                                    context.add_cookies([{"name": name, "value": cookie.value, "url": origin}])
                                    page = context.new_page()
                                    page.goto(origin + "/chat/")
                                    walk(page, page.locator('a[href="/chat/agents"]').first)
                                    walk(page, page.locator("[data-private-agent-history-list]"))
                                    row = page.locator("[data-private-history-row]").filter(has_text=thread)
                                    expect(row.locator("[data-retired-profile]")).to_contain_text("schreibgeschützt" if lang == "de" else "read-only")
                                    self.assertTrue(page.locator("#main-content").evaluate("el => el.scrollWidth <= el.clientWidth + 1"))
                                    walk(page, row.locator("[data-private-history-open]"))
                                    expect(page.locator("[data-private-agent-draft] p")).to_have_text(self.marker)
                                    walk(page, page.locator("[data-private-agent-history-list]"))
                                    expect(page.locator("[data-retired-profile]")).to_be_visible()
                                finally:
                                    context.close()
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                worker.join(timeout=5)
