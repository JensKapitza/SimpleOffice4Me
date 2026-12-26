"""Dashboard links to existing Piper installation status without side effects."""
import json
import os
from pathlib import Path
import time
from unittest import skipUnless
from unittest.mock import patch

from bs4 import BeautifulSoup
from app import app, optional_local_setup as optional
from tests.http_api_fixture import PublicHttpTestCase

SETUP = "/setup/optional"
DASHBOARD = "/documents/dashboard"


def document(response):
    return BeautifulSoup(response.data, "html.parser")


class PiperDashboardStatusTests(PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        self.root = Path(app.config["DOCUMENT_ROOT"])

    def action(self, client, name, **form):
        form["_csrf_token"] = self._csrf_headers(client, SETUP)["X-CSRF-Token"]
        return client.post(SETUP + name, data=form)

    def test_dashboard_shows_piper_job_without_confusing_engine_or_voice(self):
        member = app.test_client()
        self._register(self.client, "piper-dashboard-family")
        self._login(member, "piper-dashboard-family")
        self.assertEqual(303, self.action(member, "/preference", action="skip").status_code)
        path = optional._job_file(self.root)
        path.parent.mkdir(parents=True, exist_ok=True)
        for language, state, expected, label in (
            ("de", "queued", "queued", "Piper-Einrichtung"),
            ("de", "downloading", "downloading", "Piper-Einrichtung"),
            ("en", "cancelling", "cancelling", "Piper setup"),
            ("en", "cancelled", "cancelled", "Piper setup"),
            ("de", "failed", "failed", "Piper-Einrichtung"),
            ("en", "ready", "failed", "Piper setup"),
        ):
            with self.subTest(language=language,state=state):
                path.write_text(json.dumps({"piper-engine": {"state":state, "started":time.time(),
                    "id":"private-job-id", "progress":{"file":"/private/server/path"}}}))
                with member.session_transaction() as session:
                    session["simpleoffice_language"] = language
                with patch.object(optional, "piper_engine_available", return_value=False), \
                     patch.object(optional._WORKERS, "submit", side_effect=AssertionError("GET must not schedule")):
                    view = member.get(DASHBOARD)
                self.assertEqual(200,view.status_code)
                card = document(view).select_one("#optional-setup-dashboard")
                summary = card.select_one("#dashboard-piper-install")
                self.assertIsNotNone(summary)
                self.assertIn(label,summary.get_text(" ",strip=True))
                self.assertEqual(expected,summary.select_one("[data-optional-status]")["data-optional-status"])
                self.assertEqual(SETUP+"#piper-engine",summary.select_one("a")["href"])
                self.assertIsNone(summary.select_one("form"))
                self.assertNotIn("private-job-id",card.get_text(" ",strip=True))
                self.assertNotIn("/private/server/path",card.get_text(" ",strip=True))
        path.write_text(json.dumps({"piper-engine": {"state":"downloading", "started":time.time()}}))
        with patch.object(optional, "piper_engine_available", return_value=False):
            normal_card = document(self.client.get(DASHBOARD)).select_one("#optional-setup-dashboard")
            self.assertIsNone(normal_card.select_one('[data-optional-status="engine-missing"]'))
            self.assertIsNotNone(normal_card.select_one('#dashboard-piper-install [data-optional-status="downloading"]'))
        with patch.object(optional, "piper_engine_available", return_value=True):
            view = member.get(DASHBOARD)
            self.assertIsNone(document(view).select_one("#dashboard-piper-install"))

    @skipUnless(os.environ.get("SIMPLEOFFICE_PIPER_SETUP_BROWSER") == "1", "Requires Chromium")
    def test_dashboard_piper_status_keyboard_mobile_and_desktop(self):
        from threading import Thread
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        member = app.test_client()
        self._register(self.client, "piper-browser-member")
        self._login(member, "piper-browser-member")
        self.assertEqual(self.action(member, "/preference", action="skip").status_code,303)
        path = optional._job_file(self.root)
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(json.dumps({"piper-engine":{"state":"downloading","started":time.time()}}))
        before = path.read_bytes()
        cookie_name=app.config.get("SESSION_COOKIE_NAME","session")
        with patch.object(optional,"piper_engine_available",return_value=False), \
             patch.object(optional,"resolve_command",return_value=None), \
             patch.object(optional,"queue",side_effect=AssertionError("GET must not queue")), \
             make_server("127.0.0.1",0,app,threaded=True) as server:
            origin = f"http://127.0.0.1:{server.server_port}"
            thread=Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                with sync_playwright() as pw:
                    browser=pw.chromium.launch()
                    for lang,label in (("de","Piper-Einrichtung prüfen"),("en","Check Piper setup")):
                        with member.session_transaction() as state:
                            state["simpleoffice_language"]=lang
                        cookie=member.get_cookie(cookie_name)
                        for width in (390,1280):
                            with self.subTest(width=width,lang=lang), browser.new_context(viewport={"width":width,"height":850}) as ctx:
                                ctx.add_cookies([{"name":cookie_name,"value":cookie.value,"url":origin}])
                                ctx.route("**/*",lambda route: route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
                                page=ctx.new_page()
                                self.assertEqual(page.goto(origin+DASHBOARD).status,200)
                                expect(page.locator("html")).to_have_attribute("lang",lang)
                                summary=page.locator("#dashboard-piper-install")
                                expect(summary.locator("[data-optional-status]")).to_have_attribute("data-optional-status","downloading")
                                link=summary.get_by_role("link",name=label)
                                expect(link).to_be_visible()
                                link.focus()
                                expect(link).to_be_focused()
                                self.assertTrue(link.evaluate("""e => {
                                    const r=e.getBoundingClientRect();
                                    return r.left>=0 && r.right<=innerWidth+1 && r.width>0;
                                }"""))
                                page.keyboard.press("Enter")
                                expect(page).to_have_url(origin+SETUP+"#piper-engine")
                                engine=page.locator("#piper-engine")
                                expect(engine).to_be_visible()
                                expect(engine.locator('form[action$="/install"]')).to_have_count(0)
                    browser.close()
            finally:
                server.shutdown()
                thread.join(timeout=5)
        self.assertEqual(before,path.read_bytes())
