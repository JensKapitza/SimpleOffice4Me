"""Owner-bound inactive recurring request drafts over ordinary HTTP; no dispatch."""
import json
import os
import unittest
from datetime import datetime
from unittest.mock import patch
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from app import app, db
from app.agent_schedule_drafts import make_values
from tests.http_api_fixture import PublicHttpTestCase


PATH = "/chat/agent-schedules"
PROFILES = "/chat/agents"
VALUES = {"title": "Synthetic <draft>", "prompt": "Synthetic <request>", "recurrence": "daily",
          "every_minutes": "10", "local_time": "08:00", "timezone": "Europe/Berlin"}


class AgentScheduleDraftHttpTests(PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        for target in ("app.contextflow.provider_transport.request_json", "app.v3_jobs.JobStore.enqueue",
                       "app.v3_automation.AutomationStore.create", "app.v3_automation.AutomationStore.update",
                       "app.v3_automation.AutomationStore.set_enabled", "app.chat_agent_first_turn.manual_reply",
                       "app.chat_store.ChatStore.create_room",
                       "app.chat_store.ChatStore.add_message"):
            probe = patch(target, side_effect=AssertionError("schedule drafts must not activate or dispatch"))
            self.addCleanup(probe.stop)
            probe.start()
        self.profile = self.create_profile(self.client, "Own synthetic profile")

    def create_profile(self, client, name):
        response = client.post(PROFILES, data={"name": name, "role": "assistant", "provider": "local", "model": ""},
                               headers=self._csrf_headers(client, PROFILES))
        self.assertEqual(303, response.status_code)
        page = BeautifulSoup(client.get(PROFILES).data, "html.parser")
        return urlsplit(page.select_one("[data-agent-edit]")["href"]).path.rsplit("/", 1)[-1]

    def page(self, client=None, path=PATH):
        response = (client or self.client).get(path)
        self.assertEqual(200, response.status_code)
        self.assertEqual("private, no-store", response.headers["Cache-Control"])
        self.assertEqual("no-referrer", response.headers["Referrer-Policy"])
        return BeautifulSoup(response.data, "html.parser")

    def post(self, path=PATH, data=None, client=None, status=303):
        client = client or self.client
        response = client.post(path, data=data or {}, headers=self._csrf_headers(client, PATH))
        self.assertEqual(status, response.status_code)
        return response

    def create(self, client=None, profile=None):
        client = client or self.client
        self.post(data={**VALUES, "profile_id": profile or self.profile}, client=client)
        row = self.page(client).select_one("[data-schedule-draft]")
        return PATH + "/" + row["data-schedule-draft"]

    def test_once_draft_validates_future_utc_and_roundtrips_edit(self):
        values = {**VALUES, "profile_id": self.profile, "recurrence": "once"}
        for invalid in ("", "2000-01-01T10:00", "2099-02-30T10:00", "2099-01-02T10:00Z"):
            response = self.post(data={**values, "run_at": invalid}, status=400)
            form = BeautifulSoup(response.data, "html.parser")
            self.assertEqual("true", form.select_one("#schedule-run-at")["aria-invalid"])
            self.assertIsNone(self.page().select_one("[data-schedule-draft]"))
        self.post(data={**values, "run_at": "2099-01-02T10:00"})
        row = self.page().select_one("[data-schedule-draft]")
        self.assertIn("2099-01-02 10:00 UTC", row.select_one("[data-schedule-recurrence]").get_text())
        edit = PATH + "/" + row["data-schedule-draft"]
        self.assertEqual("2099-01-02T10:00", self.page(path=edit).select_one("#schedule-run-at")["value"])
        self.post(edit, {**values, "run_at": "2099-01-03T11:00", "revision": "1"})
        with app.app_context():
            saved = db.get_db().execute("SELECT trigger_json,state,revision FROM private_agent_schedule_draft").fetchone()
            self.assertEqual({"type": "schedule", "name": "agents.recurring_request",
                              "recurrence": "once", "run_at": "2099-01-03T11:00:00+00:00"},
                             json.loads(saved["trigger_json"]))
            self.assertEqual(("draft", 2), (saved["state"], saved["revision"]))

    def test_once_deadline_rechecked_before_create_and_edit_write(self):
        # Model a validated form waiting for the owner write lock until its
        # selected instant has elapsed. The actual SQLite write uses live UTC.
        values = {**VALUES, "profile_id": self.profile, "recurrence": "once",
                  "run_at": "2000-01-02T10:00"}
        validated_at = datetime.fromisoformat("2000-01-02T09:59:59+00:00")

        def validated(*fields):
            return make_values(*fields, now=validated_at)

        with patch("app.chat_agent_schedules.make_values", side_effect=validated):
            response = self.post(data=values, status=400)
        self.assertEqual("true", BeautifulSoup(response.data, "html.parser").select_one("#schedule-run-at")["aria-invalid"])
        self.assertFalse(self.page().select("[data-schedule-draft]"))
        edit = self.create()
        with app.app_context():
            before = dict(db.get_db().execute("SELECT * FROM private_agent_schedule_draft").fetchone())
        with patch("app.chat_agent_schedules.make_values", side_effect=validated):
            response = self.post(edit, {**values, "revision": "1"}, status=400)
        self.assertEqual("true", BeautifulSoup(response.data, "html.parser").select_one("#schedule-run-at")["aria-invalid"])
        with app.app_context():
            self.assertEqual(before, dict(db.get_db().execute("SELECT * FROM private_agent_schedule_draft").fetchone()))
        self.post(edit, {**values, "revision": "1", "run_at": "2099-01-03T11:00"})

    def test_store_rejects_malformed_triggers_before_create_or_update(self):
        from app.agent_schedule_drafts import create_schedule, update_schedule

        values = make_values(self.profile, "Synthetic", "Request", "daily",
                             "10", "08:00", "UTC")
        good = values[3]
        common = {"type": "schedule", "name": good["name"]}
        invalid = (
            None, [], {}, {**good, "local_time": "25:00"},
            {**common, "recurrence": "interval", "every_minutes": True,
             "anchor_at": "2099-01-01T10:00:00+00:00"},
            {**good, "recurrence": "weekly", "weekday": False},
            {**common, "recurrence": "once", "run_at": "2099-01-01T10:00:00+00:00",
             "extra": 1},
        )
        with app.app_context():
            conn = db.get_db()
            owner = conn.execute("SELECT id,auth_version FROM user WHERE username='owner'").fetchone()
            args = (owner["id"], owner["auth_version"])
            for trigger in invalid:
                with self.subTest(create=trigger):
                    with self.assertRaises(ValueError):
                        create_schedule(conn, *args, (*values[:3], trigger))
                    self.assertFalse(conn.in_transaction)
                    self.assertEqual(0, conn.execute(
                        "SELECT count(*) FROM private_agent_schedule_draft").fetchone()[0])
            draft_id = create_schedule(conn, *args, values)
            before = dict(conn.execute("SELECT * FROM private_agent_schedule_draft").fetchone())
            for trigger in invalid:
                with self.subTest(update=trigger):
                    with self.assertRaises(ValueError):
                        update_schedule(conn, *args, draft_id, 1, (*values[:3], trigger))
                    self.assertFalse(conn.in_transaction)
                    self.assertEqual(before, dict(conn.execute(
                        "SELECT * FROM private_agent_schedule_draft").fetchone()))
            update_schedule(conn, *args, draft_id, 1, values)
            self.assertEqual(2, conn.execute(
                "SELECT revision FROM private_agent_schedule_draft").fetchone()[0])

    def test_store_rejects_malformed_content_without_changing_draft(self):
        from app.agent_schedule_drafts import create_schedule, update_schedule

        values = make_values(self.profile, "Synthetic", "Request", "daily",
                             "10", "08:00", "UTC")
        invalid = (
            ("   ", "Request"), ("bad\x01title", "Request"), (42, "Request"),
            ("bad\ud800", "Request"), ("Synthetic", " \n\t "), ("Synthetic", "a\x00b"),
            ("Synthetic", 42), ("Synthetic", "\ud800"), ("Synthetic", "é" * 2049),
        )
        with app.app_context():
            conn = db.get_db()
            owner = conn.execute("SELECT id,auth_version FROM user WHERE username='owner'").fetchone()
            args = (owner["id"], owner["auth_version"])
            for index, (title, prompt) in enumerate(invalid):
                with self.subTest(create=index):
                    with self.assertRaises(ValueError):
                        create_schedule(conn, *args, (self.profile, title, prompt, values[3]))
                    self.assertFalse(conn.in_transaction)
                    self.assertEqual(0, conn.execute(
                        "SELECT count(*) FROM private_agent_schedule_draft").fetchone()[0])
            draft_id = create_schedule(conn, *args, values)
            before = dict(conn.execute("SELECT * FROM private_agent_schedule_draft").fetchone())
            for index, (title, prompt) in enumerate(invalid):
                with self.subTest(update=index):
                    with self.assertRaises(ValueError):
                        update_schedule(conn, *args, draft_id, 1, (self.profile, title, prompt, values[3]))
                    self.assertFalse(conn.in_transaction)
                    self.assertEqual(before, dict(conn.execute(
                        "SELECT * FROM private_agent_schedule_draft").fetchone()))
            prompt = "  Text\nwith indentation\t  "
            update_schedule(conn, *args, draft_id, 1, (self.profile, "  New  ", prompt, values[3]))
            self.assertEqual(("New", prompt, 2), tuple(conn.execute(
                "SELECT title,prompt,revision FROM private_agent_schedule_draft").fetchone()))
            second = create_schedule(conn, *args, (self.profile, "  Second  ", prompt, values[3]))
            self.assertEqual(("Second", prompt, 1), tuple(conn.execute(
                "SELECT title,prompt,revision FROM private_agent_schedule_draft WHERE draft_id=?",
                (second,)).fetchone()))

    def test_schedule_draft_lifecycle_and_revision_no_execution(self):
        self.assertEqual(PATH, urlsplit(self.page(path=PROFILES).select_one(
            "[data-agent-schedules-link]")["href"]).path)
        with self.client.session_transaction() as state:
            state["simpleoffice_language"] = "de"
        edit = self.create()
        row = self.page().select_one("[data-schedule-draft]")
        self.assertEqual("Inaktiver Entwurf", row.select_one("[data-schedule-state]").get_text(strip=True))
        self.assertIn("Täglich 08:00 (Europe/Berlin)", row.get_text(" ", strip=True))
        self.assertIn("Nächste Ausführung: keine", row.get_text(" ", strip=True))
        self.assertNotIn(VALUES["prompt"], self.page().get_text(" ", strip=True))
        self.assertEqual(VALUES["prompt"], self.page(path=edit).select_one("textarea[name=prompt]").get_text())
        self.post(edit, {**VALUES, "profile_id": self.profile, "recurrence": "interval",
                         "every_minutes": "15", "revision": "1"})
        self.post(edit + "/pause", {"revision": "2"})
        self.post(edit + "/resume", {"revision": "2"}, status=409)
        self.post(edit + "/resume", {"revision": "3"})
        with self.client.session_transaction() as state:
            state["simpleoffice_language"] = "en"
        row = self.page().select_one("[data-schedule-draft]")
        self.assertIn("Every 15 minutes (UTC)", row.get_text(" ", strip=True))
        self.assertEqual("Inactive draft", row.select_one("[data-schedule-state]").get_text(strip=True))
        self.assertIn("Next execution: none", row.get_text(" ", strip=True))
        self.post(edit + "/stop", {"revision": "4"})
        self.assertIsNone(self.page(path=edit).select_one("[data-schedule-draft-form]"))
        self.post(edit + "/resume", {"revision": "5"}, status=409)
        self.post(edit + "/delete", {"revision": "5"}, status=400)
        self.post(edit + "/delete", {"revision": "5", "confirm_delete": "1"})
        self.assertEqual(404, self.client.get(edit).status_code)
        self.assertFalse(self.page().select("[data-schedule-draft]"))

    def test_weekly_draft_roundtrip_and_validation_without_activation(self):
        values = {**VALUES, "profile_id": self.profile, "recurrence": "weekly"}
        for weekday in ("", "0", "8", "01", "1.0", "true"):
            rejected = self.post(data={**values, "weekday": weekday}, status=400)
            form = BeautifulSoup(rejected.data, "html.parser")
            self.assertEqual("true", form.select_one("#schedule-weekday")["aria-invalid"])
            self.assertEqual("weekly", form.select_one("#schedule-recurrence option[selected]")["value"])
            self.assertFalse(self.page().select("[data-schedule-draft]"))
        self.post(data=values, status=400)
        for lang, day in (("de", "Mittwoch"), ("en", "Wednesday")):
            with self.client.session_transaction() as state:
                state["simpleoffice_language"] = lang
            self.assertEqual(day, self.page().select_one("#schedule-weekday option[value='3']").get_text())
        self.post(data={**values, "weekday": "3"})
        row = self.page().select_one("[data-schedule-draft]")
        self.assertIn("Wednesday 08:00 (Europe/Berlin)", row.select_one("[data-schedule-recurrence]").get_text())
        self.assertIn("Next execution: none", row.get_text(" ", strip=True))
        edit = PATH + "/" + row["data-schedule-draft"]
        self.assertEqual("3", self.page(path=edit).select_one("#schedule-weekday option[selected]")["value"])
        self.post(edit, {**values, "weekday": "7", "revision": "1"})
        with app.app_context():
            saved = dict(db.get_db().execute("SELECT * FROM private_agent_schedule_draft").fetchone())
        self.assertEqual(7, json.loads(saved["trigger_json"])["weekday"])
        self.assertEqual(("draft", 2), (saved["state"], saved["revision"]))
        rejected = self.post(edit, {**values, "weekday": "7", "revision": "2", "local_time": "25:00"}, status=400)
        form = BeautifulSoup(rejected.data, "html.parser")
        self.assertEqual("true", form.select_one("#schedule-time")["aria-invalid"])
        self.assertEqual("7", form.select_one("#schedule-weekday option[selected]")["value"])

    def test_localized_required_profile_and_polite_status_on_actual_form(self):
        for lang, hint in (("de", "Profil auswählen"), ("en", "Choose a profile")):
            with self.subTest(lang=lang):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = lang
                page = self.page()
                select = page.select_one("select[name=profile_id]")
                self.assertTrue(select.has_attr("required"))
                self.assertEqual("Agent profile" if lang == "en" else "Agentenprofil",
                                 page.select_one("label[for=schedule-profile]").get_text(strip=True))
                first = select.find("option", recursive=False)
                self.assertEqual("", first["value"])
                self.assertEqual(hint, first.get_text(strip=True))
                self.assertTrue(first.has_attr("disabled"))
                self.assertTrue(first.has_attr("selected"))
                banner = page.select_one("[data-schedule-inactive]")
                self.assertEqual("status", banner["role"])
                self.assertEqual("polite", banner["aria-live"])
                self.post(data={**VALUES, "profile_id": ""}, status=400)
                self.assertFalse(self.page().select("[data-schedule-draft]"))
        edit = self.create()
        for lang in ("de", "en"):
            with self.client.session_transaction() as state:
                state["simpleoffice_language"] = lang
            for alert in self.page().select(".alert-info"):
                self.assertEqual("status", alert["role"])
                self.assertEqual("polite", alert["aria-live"])
            select = self.page(path=edit).select_one("select[name=profile_id]")
            first = select.find("option", recursive=False)
            self.assertEqual("", first["value"])
            self.assertTrue(first.has_attr("disabled"))
            self.assertFalse(first.has_attr("selected"))
            self.assertEqual([self.profile], [item["value"] for item in select.select("option[selected]")])
            self.post(edit, {**VALUES, "profile_id": "", "revision": "1"}, status=400)
        self.assertEqual(1, len(self.page().select("[data-schedule-draft]")))

    def test_invalid_requests_csrf_and_foreign_accounts(self):
        data = {**VALUES, "profile_id": self.profile}
        self.assertEqual(403, self.client.post(PATH, data=data).status_code)
        for changes in ({"timezone": "../bad"}, {"local_time": "25:00"}, {"recurrence": "interval", "every_minutes": "0"},
                        {"enabled": "1"}, {"prompt": "x" * 4097}):
            self.post(data={**data, **changes}, status=400)
        self.assertFalse(self.page().select("[data-schedule-draft]"))
        edit = self.create()
        other = app.test_client()
        self._register(self.client, "OtherScheduleOwner")
        self._login(other, "OtherScheduleOwner")
        foreign_profile = self.create_profile(other, "Foreign synthetic profile")
        self.assertEqual(404, other.get(edit).status_code)
        self.post(edit + "/stop", {"revision": "1"}, other, status=404)
        self.post(data={**data, "profile_id": foreign_profile}, status=404)
        foreign = self.create(other, foreign_profile)
        self.assertEqual(404, self.client.get(foreign).status_code)  # site admin
        self.assertNotIn(foreign_profile, str(self.page()))
        self.post(foreign + "/delete", {"revision": "1", "confirm_delete": "1"}, status=404)

    def test_invalid_schedule_keeps_safe_values_for_correct_one_field_retry(self):
        values = {**VALUES, "profile_id": self.profile, "title": "Retry synthetic title", "prompt": "Synthetic <draft> request",
                  "local_time": "17:25", "timezone": "Not/A_Zone", "every_minutes": "23"}
        for lang in ("de", "en"):
            with self.client.session_transaction() as state:
                state["simpleoffice_language"] = lang
            rejected = self.post(data=values, status=400)
            dom = BeautifulSoup(rejected.data, "html.parser")
            form = dom.select_one("[data-schedule-draft-form]")
            self.assertEqual(self.profile, form.select_one("select[name=profile_id] option[selected]")["value"])
            self.assertEqual(values["prompt"], form.select_one("textarea[name=prompt]").get_text())
            for key in ("title", "local_time", "timezone", "every_minutes"):
                self.assertEqual(values[key], form.select_one(f"input[name={key}]")["value"])
            self.assertEqual("daily", form.select_one("select[name=recurrence] option[selected]")["value"])
            self.assertEqual("true", form.select_one("#schedule-zone")["aria-invalid"])
            self.assertIn("Invalid time zone" if lang == "en" else "Ungültige Zeitzone",
                          dom.select_one("#schedule-validation-error").get_text())
            self.assertFalse(self.page().select("[data-schedule-draft]"))
            valid_mode = self.page().select_one("#schedule-recurrence")
            self.assertTrue(valid_mode.has_attr("required"))
            first = valid_mode.find("option", recursive=False)
            self.assertEqual("", first["value"])
            self.assertTrue(first.has_attr("disabled"))
            self.assertFalse(first.has_attr("selected"))
            self.assertEqual("daily", valid_mode.select_one("option[selected]")["value"])
            wrong_mode = self.post(data={**values, "timezone": "Europe/Berlin", "recurrence": "wrong"}, status=400)
            wrong_select = BeautifulSoup(wrong_mode.data, "html.parser").select_one("#schedule-recurrence")
            self.assertEqual("", wrong_select.select_one("option[selected]")["value"])
            self.assertEqual("true", wrong_select["aria-invalid"])
        self.post(data={**values, "timezone": "Europe/Berlin"})
        with app.app_context():
            saved = dict(db.get_db().execute("SELECT * FROM private_agent_schedule_draft").fetchone())
        self.assertEqual((self.profile, values["title"], values["prompt"]), (saved["profile_id"], saved["title"], saved["prompt"]))
        self.assertEqual("17:25", json.loads(saved["trigger_json"])["local_time"])
        edit = PATH + "/" + saved["draft_id"]
        change = {**values, "title": "Exact second title", "timezone": "Europe/Paris", "revision": "1",
                  "recurrence": "interval", "every_minutes": "0"}
        rejected = self.post(edit, change, status=400)
        form = BeautifulSoup(rejected.data, "html.parser").select_one("[data-schedule-draft-form]")
        self.assertEqual("interval", form.select_one("select[name=recurrence] option[selected]")["value"])
        self.assertEqual("0", form.select_one("#schedule-minutes")["value"])
        self.assertEqual("true", form.select_one("#schedule-minutes")["aria-invalid"])
        self.assertEqual(change["title"], form.select_one("#schedule-title")["value"])
        self.assertEqual(change["timezone"], form.select_one("#schedule-zone")["value"])
        self.post(edit, {**change, "every_minutes": "23"})
        with app.app_context():
            updated = dict(db.get_db().execute("SELECT * FROM private_agent_schedule_draft").fetchone())
        self.assertEqual(23, json.loads(updated["trigger_json"])["every_minutes"])
        self.assertEqual(change["title"], updated["title"])
        self.assertEqual(2, updated["revision"])
        stale = self.post(edit, change, status=409)
        self.assertEqual(b"", stale.data)
        with app.app_context():
            self.assertEqual(updated, dict(db.get_db().execute("SELECT * FROM private_agent_schedule_draft").fetchone()))

    def test_recovery_of_invalid_profile_does_not_echo_unapproved_prompt(self):
        other = app.test_client()
        self._register(self.client, "OtherRecoveryOwner")
        self._login(other, "OtherRecoveryOwner")
        foreign_profile = self.create_profile(other, "Foreign synthetic profile")
        result = self.post(data={**VALUES, "profile_id": foreign_profile, "prompt": "Synthetic rejected prompt marker",
                                 "timezone": "Not/A_Zone"}, status=400)
        form = BeautifulSoup(result.data, "html.parser").select_one("[data-schedule-draft-form]")
        self.assertEqual("", form.select_one("select[name=profile_id] option[selected]")["value"])
        self.assertEqual("", form.select_one("textarea[name=prompt]").get_text())
        self.assertEqual("true", form.select_one("#schedule-profile")["aria-invalid"])
        self.assertNotIn(foreign_profile.encode(), result.data)
        self.assertNotIn(b"Synthetic rejected prompt marker", result.data)

    def test_profile_removal_retires_draft_and_export_identity_cannot_view(self):
        edit = self.create()
        self.assertEqual(303, self.client.post(PROFILES + "/" + self.profile + "/remove",
                         data={"confirm_remove": "1"}, headers=self._csrf_headers(self.client, PROFILES)).status_code)
        row = self.page().select_one("[data-schedule-draft]")
        self.assertIn(row.select_one("[data-schedule-state]").get_text(strip=True), {"Gestoppt", "Stopped"})
        self.post(edit + "/resume", {"revision": "2"}, status=409)
        with app.app_context():
            record = db.get_db().execute("SELECT state,profile_id,prompt FROM private_agent_schedule_draft").fetchone()
            self.assertEqual(("stopped", None, VALUES["prompt"]), tuple(record))
        with self.client.session_transaction() as state:
            state["web_export_read_only"] = True
        self.assertEqual(403, self.client.get(PATH).status_code)
        self.assertEqual(403, self.client.get(edit).status_code)

    def test_pre_csrf_schedule_forms_are_bounded_and_only_urlencoded(self):
        # The existing shared guard MUST reject these before global CSRF accesses
        # request.form, even if the request has no token and belongs to no account.
        edit = self.create()
        for path, cap in ((PATH, 16 * 1024), (edit, 16 * 1024), (edit + "/pause", 4096)):
            with self.subTest(path=path):
                with patch.object(app.request_class, "_load_form_data",
                                  side_effect=AssertionError("rejected body must not be parsed")):
                    for data, content_type, headers, expected in (
                        (b"payload=" + b"x" * cap, "application/x-www-form-urlencoded", {}, 413),
                        (b"{}", "application/json", {}, 415),
                        (b"fake", "multipart/form-data; boundary=fixture", {}, 415),
                        (b"revision=1", "application/x-www-form-urlencoded", {"Transfer-Encoding": "chunked"}, 413),
                    ):
                        response = self.client.post(path, data=data, content_type=content_type, headers=headers)
                        self.assertEqual(expected, response.status_code)
                        self.assertEqual("private, no-store", response.headers["Cache-Control"])
                    from werkzeug.test import EnvironBuilder
                    from werkzeug.wrappers import Request
                    # Missing WSGI key, not an empty value (Werkzeug interprets
                    # an empty/invalid CONTENT_LENGTH as zero).
                    builder = EnvironBuilder(path=path, method="POST", data=b"x=1",
                                             content_type="application/x-www-form-urlencoded")
                    try:
                        environ = builder.get_environ()
                        del environ["CONTENT_LENGTH"]
                        response = self.client.open(Request(environ))
                    finally:
                        builder.close()
                    self.assertEqual(411, response.status_code)
                    self.assertEqual(400, self.client.post(path + "?enabled=1", data=b"x=1",
                                                         content_type="application/x-www-form-urlencoded").status_code)
        # The same pre-existing guard covers private profile/first-turn forms.
        # Rejection may be audited, but must never trigger the form parser there either.
        for path, cap in ((PROFILES, 4096), (PROFILES + "/" + self.profile, 4096),
                          (PROFILES + "/" + self.profile + "/remove", 4096),
                          (PROFILES + "/" + self.profile + "/local-turn", 16 * 1024)):
            with self.subTest(path=path), patch.object(app.request_class, "_load_form_data",
                                                       side_effect=AssertionError("rejected body must not be parsed")):
                response = self.client.post(path, data=b"private-marker=" + b"x" * cap,
                                            content_type="application/x-www-form-urlencoded")
                self.assertEqual(413, response.status_code)
        with app.app_context():
            conn = db.get_db()
            row = conn.execute("SELECT state,revision,prompt FROM private_agent_schedule_draft").fetchone()
            self.assertEqual(("draft", 1, VALUES["prompt"]), tuple(row))
            names = {"chat.agent_schedule_drafts", "chat.agent_schedule_edit", "chat.agent_schedule_action",
                     "chat.agent_profiles", "chat.agent_profile_edit", "chat.agent_profile_remove",
                     "chat.agent_local_first_turn"}
            entries = [json.loads(row["detail"]) for row in conn.execute(
                "SELECT detail FROM security_event ORDER BY id DESC")]
            rejected = [entry for entry in entries if entry.get("endpoint") in names and entry.get("status", 0) >= 400]
            self.assertEqual(names, {entry["endpoint"] for entry in rejected})
            self.assertTrue(all(entry["form_fields"] == [] and entry["file_fields"] == [] for entry in rejected))
            self.assertTrue(all("private-marker" not in json.dumps(entry) and "payload" not in entry["form_fields"]
                                for entry in rejected))
        # Worst-case ordinary URL percent encoding of valid UTF-8 prompt bytes
        # and a full unicode title is still under the bounded raw form size.
        prompt = "😀" * 1024
        title = "😀" * 120
        self.post(data={**VALUES, "profile_id": self.profile, "prompt": prompt, "title": title})
        rows = self.page().select("[data-schedule-draft]")
        self.assertEqual(2, len(rows))
        exact = next(row for row in rows if title in row.get_text(" ", strip=True))
        path = urlsplit(exact.select_one("[data-schedule-edit]")["href"]).path
        self.assertEqual(prompt, self.page(path=path).select_one("textarea[name=prompt]").get_text())
        self.post(data={**VALUES, "profile_id": self.profile, "prompt": prompt + "x"}, status=400)
        self.assertEqual(2, len(self.page().select("[data-schedule-draft]")))

    def test_owner_revocation_during_render_and_actual_account_cascade(self):
        from flask import render_template
        from app.agent_profile_drafts import create_draft
        from app.agent_schedule_drafts import create_schedule, make_values
        from app.password_security import hash_password

        edit = self.create()

        def revoke(*args, **kwargs):
            html = render_template(*args, **kwargs)
            conn = db.get_db()
            conn.execute("UPDATE user SET is_disabled=1,auth_version=auth_version+1 WHERE username='owner'")
            conn.commit()
            return html

        with patch("app.chat_agent_schedules.render_template", side_effect=revoke):
            denied = self.client.get(edit)
        self.assertEqual(403, denied.status_code)
        self.assertEqual(b"", denied.data)
        self.assertEqual("private, no-store", denied.headers["Cache-Control"])
        with app.app_context():
            conn = db.get_db()
            conn.execute("UPDATE user SET is_disabled=0,auth_version=auth_version+1 WHERE username='owner'")
            conn.commit()
        self.assertEqual(302, self.client.get(edit).status_code)
        self._login(self.client, "owner")
        self.assertEqual(VALUES["prompt"], self.page(path=edit).select_one("textarea[name=prompt]").get_text())
        self.assertIsNone(self.page(path=edit).select_one("[data-web-export-toolbar]"))
        with app.app_context():
            conn = db.get_db()
            owner = int(conn.execute("INSERT INTO user(username,password) VALUES (?,?)",
                ("discardable-schedule-fixture", hash_password("test-only-api-password"))).lastrowid)
            conn.commit()
            profile = create_draft(conn, owner, 1, ("Temporary profile", "qa", "local", ""))
            private_id = create_schedule(conn, owner, 1, make_values(
                profile, VALUES["title"], VALUES["prompt"], "daily", "10", "08:00", "Europe/Berlin",
            ))
            conn.execute("DELETE FROM user WHERE id=?", (owner,))
            conn.commit()
            self.assertIsNone(conn.execute("SELECT 1 FROM private_agent_schedule_draft WHERE draft_id=?", (private_id,)).fetchone())
            self.assertIsNone(conn.execute("SELECT 1 FROM agent_profile_draft WHERE profile_id=?", (profile,)).fetchone())

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_AGENT_SCHEDULE_BROWSER") == "1", "prepared Chromium runner")
    def test_de_en_schedule_form_keyboard_390_1280_inactive_lifecycle(self):
        import threading
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        def walk(page, control):
            for _ in range(120):
                page.keyboard.press("Tab")
                if control.evaluate("element => element === document.activeElement"):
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
                        for width in (390, 1280):
                            for lang in ("de", "en"):
                                with self.subTest(width=width, lang=lang):
                                    en = lang == "en"
                                    with self.client.session_transaction() as state:
                                        state["simpleoffice_language"] = lang
                                    name = app.config.get("SESSION_COOKIE_NAME", "session")
                                    cookie = self.client.get_cookie(name)
                                    with browser.new_context(viewport={"width": width, "height": 850},
                                                             is_mobile=width == 390, has_touch=width == 390,
                                                             service_workers="block") as context:
                                        context.route("**/*", lambda route: route.continue_()
                                                      if route.request.url.startswith(origin + "/") else route.abort())
                                        context.add_cookies([{"name": name, "value": cookie.value, "url": origin}])
                                        page = context.new_page()
                                        page.goto(origin + PROFILES)
                                        walk(page, page.locator("[data-agent-schedules-link]"))
                                        page.keyboard.press("Enter")
                                        expect(page).to_have_url(origin + PATH)
                                        expect(page.locator("html")).to_have_attribute("lang", lang)
                                        banner = page.locator("[data-schedule-inactive]")
                                        expect(banner).to_contain_text("No request is sent" if en else "keine Anfrage gesendet")
                                        form = page.locator("[data-schedule-draft-form]")
                                        expect(form).to_be_visible()
                                        profile = form.locator("select[name=profile_id]")
                                        label = form.locator("label[for=schedule-profile]")
                                        help_marker = label.locator(".so-field-help")
                                        required_marker = label.locator(".so-required-marker")
                                        # Shared UI helpers append visible, independently meaningful ? and *.
                                        # Wait for both, then check the exact translated label text without their text.
                                        expect(label).to_be_visible()
                                        expect(help_marker).to_be_visible()
                                        expect(help_marker).to_have_text("?")
                                        expect(help_marker).to_have_attribute("role", "button")
                                        expect(help_marker).to_have_attribute("tabindex", "0")
                                        expect(help_marker).to_have_attribute(
                                            "aria-label", "Help: Agent profile: choose the desired option."
                                            if en else "Hilfe: Agentenprofil: gewünschte Option auswählen.")
                                        expect(required_marker).to_be_visible()
                                        expect(required_marker).to_have_text("*")
                                        expect(required_marker).to_have_attribute("aria-hidden", "true")
                                        self.assertEqual("Agent profile" if en else "Agentenprofil", label.evaluate(
                                            """el => [...el.childNodes].filter(n => n.nodeType === Node.TEXT_NODE)
                                                .map(n => n.textContent).join("").trim()"""))
                                        self.assertTrue(profile.evaluate(
                                            "el => el.required && el.labels.length === 1 && el.labels[0].control === el"))
                                        self.assertIn(help_marker.get_attribute("id"),
                                                      profile.get_attribute("aria-describedby").split())
                                        walk(page, profile)
                                        expect(form.locator("select[name=profile_id]")).to_have_value("")
                                        page.keyboard.press("ArrowDown")
                                        expect(form.locator("select[name=profile_id]")).to_have_value(self.profile)
                                        title = f"Keyboard fixture {width} {lang}"
                                        walk(page, form.locator("input[name=title]"))
                                        page.keyboard.type(title)
                                        walk(page, form.locator("textarea[name=prompt]"))
                                        page.keyboard.type("Synthetic private request")
                                        expect(form.locator("input[name=local_time]")).to_have_value("08:00")
                                        expect(form.locator("input[name=timezone]")).to_have_value("Europe/Berlin")
                                        walk(page, form.locator("input[name=local_time]"))
                                        form.locator("input[name=local_time]").fill("17:25")
                                        walk(page, form.locator("input[name=timezone]"))
                                        page.keyboard.press("Control+A")
                                        page.keyboard.type("Wrong/Zone")
                                        walk(page, form.get_by_role("button", name="Save inactive draft" if en else "Inaktiven Entwurf speichern"))
                                        page.keyboard.press("Enter")
                                        expect(form.locator("#schedule-zone")).to_have_attribute("aria-invalid", "true")
                                        expect(page.locator("#schedule-validation-error")).to_contain_text("Invalid time zone" if en else "Ungültige Zeitzone")
                                        expect(form.locator("#schedule-profile")).to_have_value(self.profile)
                                        expect(form.locator("#schedule-title")).to_have_value(title)
                                        expect(form.locator("#schedule-prompt")).to_have_value("Synthetic private request")
                                        expect(form.locator("#schedule-time")).to_have_value("17:25")
                                        expect(form.locator("#schedule-zone")).to_have_value("Wrong/Zone")
                                        row = page.locator("[data-schedule-draft]").filter(has_text=title)
                                        expect(row).to_have_count(0)
                                        walk(page, form.locator("#schedule-zone"))
                                        page.keyboard.press("Control+A")
                                        page.keyboard.type("Europe/Berlin")
                                        walk(page, form.get_by_role("button", name="Save inactive draft" if en else "Inaktiven Entwurf speichern"))
                                        page.keyboard.press("Enter")
                                        expect(row.locator("[data-schedule-recurrence]")).to_contain_text("17:25")
                                        expect(row.locator("[data-schedule-state]")).to_have_text("Inactive draft" if en else "Inaktiver Entwurf")
                                        expect(row.locator("[data-schedule-next]")).to_contain_text("Next execution: none" if en else "Nächste Ausführung: keine")
                                        self.assertTrue(page.locator("main").evaluate("el => el.scrollWidth <= el.clientWidth + 1"))
                                        walk(page, row.locator("[data-schedule-action=pause]"))
                                        page.keyboard.press("Enter")
                                        expect(row.locator("[data-schedule-state]")).to_have_text("Paused draft" if en else "Pausierter Entwurf")
                                        walk(page, row.locator("[data-schedule-action=resume]"))
                                        page.keyboard.press("Enter")
                                        expect(row.locator("[data-schedule-state]")).to_have_text("Inactive draft" if en else "Inaktiver Entwurf")
                                        walk(page, row.locator("[data-schedule-edit]"))
                                        page.keyboard.press("Enter")
                                        expect(form.locator("textarea[name=prompt]")).to_have_value("Synthetic private request")
                                        recurrence = form.locator("select[name=recurrence]")
                                        walk(page, recurrence)
                                        page.keyboard.press("ArrowDown")
                                        expect(recurrence).to_have_value("interval")
                                        walk(page, form.get_by_role("button", name="Save inactive draft" if en else "Inaktiven Entwurf speichern"))
                                        page.keyboard.press("Enter")
                                        expect(row.locator("[data-schedule-recurrence]")).to_contain_text("Every 10 minutes" if en else "Alle 10 Minuten")
                                        walk(page, row.locator("[data-schedule-action=stop]"))
                                        page.keyboard.press("Enter")
                                        expect(row.locator("[data-schedule-state]")).to_have_text("Stopped" if en else "Gestoppt")
                                        expect(row.locator("[data-schedule-action=resume]")).to_have_count(0)
                                        confirm = row.locator("input[name=confirm_delete]")
                                        walk(page, confirm)
                                        page.keyboard.press("Space")
                                        expect(confirm).to_be_checked()
                                        walk(page, row.locator("[data-schedule-action=delete]"))
                                        page.keyboard.press("Enter")
                                        expect(row).to_have_count(0)
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                worker.join(timeout=5)
