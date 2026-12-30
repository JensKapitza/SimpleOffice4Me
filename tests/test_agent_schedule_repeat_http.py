"""Repeat a stored own request as inactive draft; no model, job or network."""
import json
import os
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from bs4 import BeautifulSoup
from flask import render_template

from app import app, db
from app.agent_profile_drafts import get_draft, remove_draft, update_draft
from app.private_agent_first_turn import before_dispatch, claim_first_turn, finish_first_turn
from tests.http_api_fixture import PublicHttpTestCase

PATH = "/chat/agent-schedules"
PROMPT = "Synthetic request <script>\nZeile zwei & more"
ANSWER = "Synthetic answer: never copied"
FORM = {"title": "Synthetic repeat", "recurrence": "daily", "every_minutes": "10",
        "local_time": "17:25", "timezone": "Europe/Berlin"}


class AgentScheduleRepeatHttpTests(PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        for target in ("app.chat_agent_first_turn.manual_reply", "app.contextflow.provider_transport.request_json",
                       "app.v3_jobs.JobStore.enqueue", "app.v3_automation.AutomationStore.create",
                       "app.v3_automation.AutomationStore.update", "app.v3_automation.AutomationStore.set_enabled"):
            probe = patch(target, side_effect=AssertionError("repeat draft must not dispatch or activate"))
            probe.start()
            self.addCleanup(probe.stop)
        self.profile = self.create_profile("Own repeat fixture")
        with app.app_context():
            conn = db.get_db()
            self.owner = int(conn.execute("SELECT id FROM user WHERE username='owner'").fetchone()[0])
            profile = get_draft(conn, self.owner, self.profile)
            choice = SimpleNamespace(model="Synthetic", target="http://127.0.0.1:1/v1/chat/completions")
            self.thread, claimed = claim_first_turn(conn, self.owner, 1, profile, choice, PROMPT)
            self.assertTrue(claimed)
            self.assertTrue(before_dispatch(conn, self.owner, 1, self.thread, profile, lambda: True))
            finish_first_turn(conn, self.owner, 1, self.thread, profile, lambda: True, ANSWER)
        self.history = "/chat/private-agent/" + self.thread
        self.repeat = PATH + "/repeat/history/" + self.thread

    def create_profile(self, name):
        response = self.client.post("/chat/agents", data={"name": name, "role": "assistant", "provider": "compatible",
                                                         "model": "Synthetic"},
                                    headers=self._csrf_headers(self.client, "/chat/agents"))
        self.assertEqual(303, response.status_code)
        page = BeautifulSoup(self.client.get("/chat/agents").data, "html.parser")
        row = next(r for r in page.select("[data-agent-profile]") if r.select_one("[data-agent-name]").get_text(strip=True) == name)
        return row.select_one("[data-agent-edit]")["href"].rsplit("/", 1)[-1]

    def rows(self):
        with app.app_context():
            return [dict(row) for row in db.get_db().execute("SELECT * FROM private_agent_schedule_draft ORDER BY draft_id")]

    def form(self, url):
        response = self.client.get(url)
        self.assertEqual(200, response.status_code)
        self.assertEqual("private, no-store", response.headers["Cache-Control"])
        self.assertEqual("no-referrer", response.headers["Referrer-Policy"])
        page = BeautifulSoup(response.data, "html.parser")
        form = page.select_one("[data-schedule-draft-form]")
        self.assertEqual(url, form["action"])
        readonly = form.select_one("[data-repeat-prompt]")
        self.assertEqual(PROMPT, readonly.get_text())
        self.assertTrue(readonly.has_attr("readonly"))
        self.assertFalse(readonly.has_attr("name"))
        self.assertIsNone(form.select_one("[name=profile_id]"))
        self.assertEqual("Own repeat fixture", form.select_one("#schedule-repeat-profile")["value"])
        self.assertNotIn(ANSWER.encode(), response.data)
        self.assertIsNone(page.select_one("[data-web-export-toolbar]"))
        return {**FORM, "_csrf_token": form.select_one("[name=_csrf_token]")["value"],
                "binding": form.select_one("[name=binding]")["value"]}

    def test_exact_history_and_task_copy_only_on_explicit_save(self):
        self.assertEqual([], self.rows())
        for lang in ("de", "en"):
            with self.client.session_transaction() as state:
                state["simpleoffice_language"] = lang
            page = BeautifulSoup(self.client.get(self.history).data, "html.parser")
            button = page.select_one("[data-repeat-history]")
            self.assertEqual("Repeat this request" if lang == "en" else "Diese Anfrage wiederholen", button.get_text(strip=True))
            self.assertEqual(self.repeat, button["href"])
            self.assertNotIn("?", button["href"])
            form = self.form(self.repeat)
            self.assertEqual([], self.rows())
        self.assertEqual(403, self.client.post(self.repeat, data={k: v for k, v in form.items() if k != "_csrf_token"}).status_code)
        for override in ({"prompt": "not original"}, {"profile_id": self.profile}, {"enabled": "1"}):
            self.assertEqual(400, self.client.post(self.repeat, data={**form, **override}).status_code)
        self.assertEqual([], self.rows())
        self.assertEqual(303, self.client.post(self.repeat, data=form).status_code)
        original, = self.rows()
        self.assertEqual((self.profile, PROMPT, "draft", 1), tuple(original[k] for k in ("profile_id", "prompt", "state", "revision")))
        self.assertEqual("17:25", json.loads(original["trigger_json"])["local_time"])
        listing = BeautifulSoup(self.client.get(PATH).data, "html.parser")
        copy = listing.select_one("[data-schedule-copy]")["href"]
        self.assertEqual(PATH + "/repeat/draft/" + original["draft_id"], copy)
        copy_form = self.form(copy)
        self.assertEqual([original], self.rows())
        self.assertEqual(303, self.client.post(copy, data={**copy_form, "title": "Copied", "recurrence": "interval", "every_minutes": "15"}).status_code)
        two = self.rows()
        self.assertEqual(2, len(two))
        self.assertIn(original, two)
        new, = [row for row in two if row["draft_id"] != original["draft_id"]]
        self.assertEqual((PROMPT, self.profile, "draft", 1), tuple(new[k] for k in ("prompt", "profile_id", "state", "revision")))
        self.assertEqual(15, json.loads(new["trigger_json"])["every_minutes"])
        with app.app_context():
            turn = db.get_db().execute("SELECT prompt,answer,state FROM private_agent_first_turn WHERE thread_id=?", (self.thread,)).fetchone()
            self.assertEqual((PROMPT, ANSWER, "completed"), tuple(turn))
            events = [json.loads(row[0]) for row in db.get_db().execute("SELECT detail FROM security_event")]
            saved = [event for event in events if event.get("endpoint") == "chat.agent_schedule_repeat" and event.get("status", 0) == 303]
            self.assertEqual(2, len(saved))
            for event in saved:
                self.assertEqual({}, event["route_values"])
                self.assertEqual([], event["form_fields"])
                self.assertEqual([], event["file_fields"])
                for private_value in (PROMPT, ANSWER, self.thread, original["draft_id"], form["binding"]):
                    self.assertNotIn(private_value, json.dumps(event))

    def test_once_repeat_copies_exact_prompt_and_utc_instant_without_activation(self):
        form = {**self.form(self.repeat), "recurrence": "once", "run_at": "2099-01-02T10:00"}
        rejected = self.client.post(self.repeat, data={**form, "run_at": "2000-01-01T00:00"})
        self.assertEqual(400, rejected.status_code)
        self.assertEqual([], self.rows())
        self.assertEqual(303, self.client.post(self.repeat, data=form).status_code)
        original, = self.rows()
        copy = PATH + "/repeat/draft/" + original["draft_id"]
        page = BeautifulSoup(self.client.get(copy).data, "html.parser")
        self.assertEqual("2099-01-02T10:00", page.select_one("#schedule-run-at")["value"])
        self.assertEqual("once", page.select_one("#schedule-recurrence option[selected]")["value"])
        self.assertEqual(303, self.client.post(copy, data={**self.form(copy), "recurrence": "once",
                                                          "run_at": "2099-01-03T11:00"}).status_code)
        copied, = [row for row in self.rows() if row["draft_id"] != original["draft_id"]]
        self.assertEqual((PROMPT, self.profile, "draft"), (copied["prompt"], copied["profile_id"], copied["state"]))
        self.assertEqual("2099-01-03T11:00:00+00:00", json.loads(copied["trigger_json"])["run_at"])
        self.assertIn(original, self.rows())

    def test_weekly_repeat_copies_exact_prompt_and_weekday_without_activation(self):
        form = {**self.form(self.repeat), "recurrence": "weekly", "weekday": "5"}
        invalid = self.client.post(self.repeat, data={**form, "weekday": "8"})
        self.assertEqual(400, invalid.status_code)
        self.assertEqual("true", BeautifulSoup(invalid.data, "html.parser").select_one("#schedule-weekday")["aria-invalid"])
        self.assertEqual([], self.rows())
        self.assertEqual(303, self.client.post(self.repeat, data=form).status_code)
        original, = self.rows()
        self.assertEqual(5, json.loads(original["trigger_json"])["weekday"])
        copy = PATH + "/repeat/draft/" + original["draft_id"]
        page = BeautifulSoup(self.client.get(copy).data, "html.parser")
        self.assertEqual("5", page.select_one("#schedule-weekday option[selected]")["value"])
        self.assertEqual("weekly", page.select_one("#schedule-recurrence option[selected]")["value"])
        self.assertEqual(303, self.client.post(copy, data={**self.form(copy), "recurrence": "weekly",
                                                          "weekday": "5", "title": "Weekly copy"}).status_code)
        self.assertIn(original, self.rows())
        copied, = [row for row in self.rows() if row["draft_id"] != original["draft_id"]]
        self.assertEqual((PROMPT, self.profile, "draft"), (copied["prompt"], copied["profile_id"], copied["state"]))
        self.assertEqual(json.loads(original["trigger_json"]), json.loads(copied["trigger_json"]))

    def test_repeat_validation_recovery_keeps_time_and_binding_without_mutation(self):
        for lang in ("de", "en"):
            with self.client.session_transaction() as state:
                state["simpleoffice_language"] = lang
            submitted = {**self.form(self.repeat), "title": "Exact retry title", "local_time": "19:45",
                         "timezone": "Wrong/Zone", "every_minutes": "31"}
            result = self.client.post(self.repeat, data=submitted)
            self.assertEqual(400, result.status_code)
            dom = BeautifulSoup(result.data, "html.parser")
            form = dom.select_one("[data-schedule-draft-form]")
            for key in ("title", "local_time", "timezone", "every_minutes", "binding"):
                self.assertEqual(submitted[key], form.select_one(f"input[name={key}]")["value"])
            self.assertEqual("daily", form.select_one("select[name=recurrence] option[selected]")["value"])
            self.assertEqual("true", form.select_one("#schedule-zone")["aria-invalid"])
            self.assertEqual(PROMPT, form.select_one("[data-repeat-prompt]").get_text())
            self.assertFalse(form.select_one("[data-repeat-prompt]").has_attr("name"))
            self.assertIsNone(form.select_one("[name=profile_id]"))
            self.assertEqual([], self.rows())
        self.assertEqual(303, self.client.post(self.repeat, data={**submitted, "timezone": "Europe/Paris"}).status_code)
        saved, = self.rows()
        self.assertEqual("Exact retry title", saved["title"])
        self.assertEqual("19:45", json.loads(saved["trigger_json"])["local_time"])
        self.assertEqual("Europe/Paris", json.loads(saved["trigger_json"])["timezone"])
        copy = PATH + "/repeat/draft/" + saved["draft_id"]
        copied = {**self.form(copy), "title": "Exact second", "recurrence": "interval", "every_minutes": "0",
                  "local_time": "20:05", "timezone": "Europe/Paris"}
        invalid = self.client.post(copy, data=copied)
        self.assertEqual(400, invalid.status_code)
        page = BeautifulSoup(invalid.data, "html.parser")
        self.assertEqual("interval", page.select_one("select[name=recurrence] option[selected]")["value"])
        self.assertEqual("0", page.select_one("#schedule-minutes")["value"])
        self.assertEqual("true", page.select_one("#schedule-minutes")["aria-invalid"])
        self.assertEqual("Exact second", page.select_one("#schedule-title")["value"])
        self.assertEqual([saved], self.rows())
        self.assertEqual(303, self.client.post(copy, data={**copied, "every_minutes": "31"}).status_code)
        second, = [row for row in self.rows() if row["draft_id"] != saved["draft_id"]]
        self.assertEqual((PROMPT, self.profile, "draft"), (second["prompt"], second["profile_id"], second["state"]))
        self.assertEqual("Exact second", second["title"])
        self.assertEqual(31, json.loads(second["trigger_json"])["every_minutes"])
        self.assertIn(saved, self.rows())

    def test_foreign_export_csrf_removed_profile_and_stale_binding(self):
        form = self.form(self.repeat)
        self._register(self.client, "foreign-repeat")
        other = app.test_client()
        self._login(other, "foreign-repeat")
        with app.app_context():
            conn = db.get_db()
            conn.execute("UPDATE user SET is_admin=1 WHERE username='foreign-repeat'")
            conn.commit()
        self.assertEqual(404, other.get(self.repeat).status_code)
        foreign_form = {**form, **{ "_csrf_token": self._csrf_headers(other, PATH)["X-CSRF-Token"]}}
        self.assertEqual(404, other.post(self.repeat, data=foreign_form).status_code)
        self.assertEqual(302, app.test_client().get(self.repeat).status_code)
        self.assertEqual(400, self.client.get(self.repeat + "?prompt=not-allowed").status_code)
        with self.client.session_transaction() as state:
            state["web_export_read_only"] = True
        self.assertEqual(403, self.client.get(self.repeat).status_code)
        with self.client.session_transaction() as state:
            state.pop("web_export_read_only")
        with app.app_context():
            self.assertTrue(update_draft(db.get_db(), self.owner, 1, self.profile,
                                         ("Changed fixture", "assistant", "compatible", "Synthetic")))
        self.assertEqual(409, self.client.post(self.repeat, data=form).status_code)
        with app.app_context():
            self.assertTrue(remove_draft(db.get_db(), self.owner, 1, self.profile))
        self.assertEqual(404, self.client.get(self.repeat).status_code)
        self.assertEqual(404, self.client.post(self.repeat, data=form).status_code)
        self.assertIsNone(BeautifulSoup(self.client.get(self.history).data, "html.parser").select_one("[data-repeat-history]"))
        self.assertEqual([], self.rows())

    def test_revoke_after_render_and_locked_save_revalidation(self):
        form = self.form(self.repeat)
        from app.agent_schedule_drafts import create_schedule

        def remove_before_lock(*args, **kwargs):
            self.assertTrue(remove_draft(args[0], self.owner, 1, self.profile))
            return create_schedule(*args, **kwargs)

        with patch("app.chat_agent_schedules.create_schedule", side_effect=remove_before_lock):
            response = self.client.post(self.repeat, data=form)
        self.assertEqual((409, b""), (response.status_code, response.data))
        self.assertEqual([], self.rows())
        # New fixture profile/history is not needed to test a concurrent revoke:
        # create another own draft through the ordinary explicit schedule route.
        profile = self.create_profile("Revocation fixture")
        self.assertEqual(303, self.client.post(PATH, data={**FORM, "profile_id": profile, "prompt": PROMPT},
                         headers=self._csrf_headers(self.client, PATH)).status_code)
        recorded, = self.rows()
        link = PATH + "/repeat/draft/" + recorded["draft_id"]

        def revoke(*args, **kwargs):
            result = render_template(*args, **kwargs)
            conn = db.get_db()
            conn.execute("UPDATE user SET auth_version=auth_version+1 WHERE id=?", (self.owner,))
            conn.commit()
            return result

        with patch("app.chat_agent_schedules.render_template", side_effect=revoke):
            response = self.client.get(link)
        self.assertEqual((403, b""), (response.status_code, response.data))
        self.assertEqual([recorded], self.rows())

    def test_task_copy_revision_and_foreign_source_are_rechecked(self):
        form = self.form(self.repeat)
        self.assertEqual(303, self.client.post(self.repeat, data=form).status_code)
        original, = self.rows()
        copy = PATH + "/repeat/draft/" + original["draft_id"]
        copied_form = self.form(copy)
        self.assertEqual(400, self.client.post(copy, data={**copied_form, "timezone": "Not/A_Zone"}).status_code)
        self.assertEqual([original], self.rows())
        edit = PATH + "/" + original["draft_id"]
        self.assertEqual(303, self.client.post(edit, data={**FORM, "profile_id": self.profile, "prompt": "New exact request",
                         "revision": "1"}, headers=self._csrf_headers(self.client, PATH)).status_code)
        changed, = self.rows()
        self.assertEqual(2, changed["revision"])
        self.assertEqual(409, self.client.post(copy, data=copied_form).status_code)
        self._register(self.client, "foreign-copy")
        other = app.test_client()
        self._login(other, "foreign-copy")
        with app.app_context():
            conn = db.get_db()
            conn.execute("UPDATE user SET is_admin=1 WHERE username='foreign-copy'")
            conn.commit()
        self.assertEqual(404, other.get(copy).status_code)
        self.assertEqual(404, other.post(copy, data={**copied_form, "_csrf_token": self._csrf_headers(other, PATH)["X-CSRF-Token"]}).status_code)
        self.assertEqual([changed], self.rows())

    def test_private_schedule_renders_do_not_read_unrelated_provider_configuration(self):
        with patch("app.vision_config.effective_settings", side_effect=AssertionError("unrelated config read")) as effective, \
                patch("app.vision_config.secret", side_effect=AssertionError("unrelated secret read")) as secret:
            self.assertEqual(200, self.client.get("/chat/agents").status_code)
            self.assertEqual(200, self.client.get(self.history).status_code)
            self.assertEqual(200, self.client.get(PATH).status_code)
            form = self.form(self.repeat)
            self.assertEqual(400, self.client.post(self.repeat, data={**form, "timezone": "Not/A_Zone"}).status_code)
            self.assertEqual([], self.rows())
            self.assertEqual(303, self.client.post(self.repeat, data=form).status_code)
            draft, = self.rows()
            self.assertEqual(200, self.client.get(PATH + "/" + draft["draft_id"]).status_code)
            self.assertEqual(200, self.client.get(PATH + "/repeat/draft/" + draft["draft_id"]).status_code)
            effective.assert_not_called()
            secret.assert_not_called()
        # Ordinary shared consent remains available, using only synthetic metadata.
        with patch("app.vision_config.effective_settings", return_value={"provider": "local", "ollama_url": "http://127.0.0.1:1", "ollama_model": "Synthetic"}) as effective, \
                patch("app.vision_config.secret", side_effect=AssertionError("no real secret")):
            self.assertEqual(200, self.client.get("/chat/").status_code)
            self.assertTrue(effective.called)

    def test_rejected_envelope_not_parsed_or_audited_with_private_content(self):
        with patch.object(app.request_class, "_load_form_data", side_effect=AssertionError("must not parse")):
            for data, content_type, status in (
                (b"secret=" + b"x" * 4096, "application/x-www-form-urlencoded", 413),
                (b"{}", "application/json", 415),
                (b"fake", "multipart/form-data; boundary=fixture", 415),
            ):
                self.assertEqual(status, self.client.post(self.repeat, data=data, content_type=content_type).status_code)
        with app.app_context():
            entries = [json.loads(row[0]) for row in db.get_db().execute("SELECT detail FROM security_event")]
        rows = [entry for entry in entries if entry.get("endpoint") == "chat.agent_schedule_repeat"]
        self.assertEqual({413, 415}, {entry["status"] for entry in rows})
        for row in rows:
            self.assertEqual({}, row["route_values"])
            self.assertEqual([], row["form_fields"])
            self.assertEqual([], row["file_fields"])
            self.assertNotIn(self.thread, json.dumps(row))
        self.assertEqual([], self.rows())

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_AGENT_LOCAL_BROWSER") == "1", "prepared Chromium runner")
    def test_repeat_history_keyboard_390_1280(self):
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        def walk(page, control):
            for _ in range(120):
                page.keyboard.press("Tab")
                if control.evaluate("el => el === document.activeElement"):
                    break
            expect(control).to_be_focused()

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
                                context = browser.new_context(viewport={"width": width, "height": 850},
                                                              is_mobile=width == 390, has_touch=width == 390,
                                                              service_workers="block")
                                try:
                                    context.route("**/*", lambda route: route.continue_()
                                                  if route.request.url.startswith(origin + "/") else route.abort())
                                    context.add_cookies([{"name": name, "value": cookie.value, "url": origin}])
                                    page = context.new_page()
                                    page.goto(origin + self.history)
                                    repeat = page.locator("[data-repeat-history]")
                                    expect(repeat).to_have_text("Diese Anfrage wiederholen" if lang == "de" else "Repeat this request")
                                    before = len(self.rows())
                                    walk(page, repeat)
                                    page.keyboard.press("Enter")
                                    expect(page.locator("[data-repeat-prompt]")).to_have_value(PROMPT)
                                    self.assertEqual(before, len(self.rows()))
                                    title = page.locator("#schedule-title")
                                    walk(page, title)
                                    title.fill("Keyboard fixture " + lang)
                                    walk(page, page.locator("#schedule-time"))
                                    page.locator("#schedule-time").fill("09:15")
                                    walk(page, page.locator("#schedule-zone"))
                                    page.keyboard.press("Control+A")
                                    page.keyboard.type("Wrong/Zone")
                                    walk(page, page.locator("[data-schedule-draft-form] button[type=submit]"))
                                    page.keyboard.press("Enter")
                                    expect(page.locator("#schedule-zone")).to_have_attribute("aria-invalid", "true")
                                    expect(page.locator("#schedule-validation-error")).to_contain_text("Ungültige Zeitzone" if lang == "de" else "Invalid time zone")
                                    expect(page.locator("#schedule-title")).to_have_value("Keyboard fixture " + lang)
                                    expect(page.locator("#schedule-time")).to_have_value("09:15")
                                    expect(page.locator("#schedule-zone")).to_have_value("Wrong/Zone")
                                    expect(page.locator("[data-repeat-prompt]")).to_have_value(PROMPT)
                                    self.assertEqual(before, len(self.rows()))
                                    walk(page, page.locator("#schedule-zone"))
                                    page.keyboard.press("Control+A")
                                    page.keyboard.type("Europe/Berlin")
                                    walk(page, page.locator("[data-schedule-draft-form] button[type=submit]"))
                                    page.keyboard.press("Enter")
                                    row = page.locator("[data-schedule-draft]").filter(has_text="Keyboard fixture " + lang)
                                    expect(row).to_be_visible()
                                    expect(row.locator("[data-schedule-recurrence]")).to_contain_text("09:15")
                                    self.assertEqual(before + 1, len(self.rows()))
                                    self.assertTrue(page.locator("#main-content").evaluate("el => el.scrollWidth <= el.clientWidth + 1"))
                                    walk(page, row.locator("[data-schedule-copy]"))
                                    page.keyboard.press("Enter")
                                    expect(page.locator("[data-repeat-prompt]")).to_have_value(PROMPT)
                                    self.assertEqual(before + 1, len(self.rows()))
                                    self.assertTrue(page.locator("#main-content").evaluate("el => el.scrollWidth <= el.clientWidth + 1"))
                                finally:
                                    context.close()
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                worker.join(timeout=5)
