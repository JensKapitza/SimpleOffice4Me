"""Private provider-independent profile drafts through the real Chat entry."""
from __future__ import annotations

import os
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from app import app, db, vision_config
from tests.http_api_fixture import PublicHttpTestCase

PATH = "/chat/agents"
PROFILE = {"name": "Entwicklung <synthetic>", "role": "development", "provider": "openai", "model": "Test-Model"}


class AgentProfileDraftTests(PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        # Never inspect real device configuration or initiate a service call.
        fixture = {**vision_config.DEFAULTS, "provider": "openai", "openai_model": "not-agent-global-model"}
        p = patch.object(vision_config, "settings", return_value=fixture)
        self.addCleanup(p.stop)
        p.start()
        for path in ("app.contextflow.provider_transport.request_json", "app.contextflow.openai_provider.OpenAIVisionProvider._post_chat", "app.contextflow.vision.ml_status", "app.vision_admin.ml_status", "app.chat_store.ChatStore.create_room", "app.chat_store.ChatStore.add_message", "app.v3_jobs.JobStore.enqueue"):
            probe = patch(path, side_effect=AssertionError("draft profiles must not contact a model or probe"))
            self.addCleanup(probe.stop)
            probe.start()

    def csrf(self, client=None):
        return self._csrf_headers(client or self.client, PATH)

    def page(self, client=None, path=PATH):
        result = (client or self.client).get(path)
        self.assertEqual(200, result.status_code)
        self.assertEqual("private, no-store", result.headers["Cache-Control"])
        return BeautifulSoup(result.data, "html.parser")

    def create(self, client=None, **changes):
        client = client or self.client
        response = client.post(PATH, data={**PROFILE, **changes}, headers=self.csrf(client))
        self.assertEqual(303, response.status_code)
        self.assertEqual("private, no-store", response.headers["Cache-Control"])
        return self.page(client).select_one("[data-agent-profile] [data-agent-edit]")["href"]

    def test_from_chat_save_reopen_edit_remove_and_no_connection_claim(self):
        with self.client.session_transaction() as state:
            state["simpleoffice_language"] = "de"
        start = self.client.get("/chat/")
        self.assertEqual(200, start.status_code)
        link = BeautifulSoup(start.data, "html.parser").select_one("[data-agent-profiles-entry]")
        self.assertEqual(PATH, urlsplit(link["href"]).path)
        initial = self.page(path=link["href"])
        self.assertIsNotNone(initial.select_one("[data-agent-setup-link]"))
        self.assertEqual("/admin/mini-services/vision", initial.select_one("[data-agent-setup-link]")["href"])
        self.assertIn("Keine automatisch ausgeführten Anfragen", initial.get_text(" ", strip=True))
        edit = self.create()
        self.assertTrue(edit.startswith(PATH + "/"))
        self.assertNotEqual(PATH, edit)
        page = self.page()
        row = page.select_one("[data-agent-profile]")
        self.assertEqual(PROFILE["name"], row.select_one("[data-agent-name]").get_text(strip=True))
        self.assertEqual("Entwurf – nicht verbunden", row.select_one("[data-agent-status]").get_text(strip=True))
        self.assertIn("OpenAI / ChatGPT-Modelle", row.get_text(" ", strip=True))
        self.assertIn("Test-Model", row.get_text(" ", strip=True))
        self.assertNotIn("not-agent-global-model", row.get_text(" ", strip=True))
        self.assertNotIn("<synthetic>", str(row))
        edit_form = self.page(path=edit).select_one("[data-agent-profile-form]")
        self.assertEqual(PROFILE["name"], edit_form.select_one("input[name=name]")["value"])
        update = self.client.post(edit, data={**PROFILE, "revision": edit_form.select_one("input[name=revision]")["value"], "provider": "meta", "role": "qa", "name": "Muse fixture", "model": ""}, headers=self.csrf())
        self.assertEqual(303, update.status_code)
        self.assertEqual(edit, self.page().select_one("[data-agent-edit]")["href"])
        with self.client.session_transaction() as state:
            state["simpleoffice_language"] = "en"
        row = self.page().select_one("[data-agent-profile]")
        self.assertEqual("Draft – not connected", row.select_one("[data-agent-status]").get_text(strip=True))
        self.assertIn("Muse Spark", row.get_text(" ", strip=True))
        self.assertIn("Quality assurance", row.get_text(" ", strip=True))
        self.assertIn("synthetic demo only", row.get_text(" ", strip=True))
        remove_form = self.page(path=edit).select_one("[data-agent-remove-form]")
        remove = remove_form["action"]
        revision = remove_form.select_one("input[name=revision]")["value"]
        headers = self.csrf()
        self.assertEqual(415, self.client.post(remove, data={}, headers=headers).status_code)
        self.assertEqual(400, self.client.post(remove, data={"_csrf_token":headers["X-CSRF-Token"]}, headers=headers, content_type="application/x-www-form-urlencoded").status_code)
        self.assertIsNotNone(self.page().select_one("[data-agent-profile]"))
        self.assertEqual(405, self.client.get(remove).status_code)
        self.assertEqual(303, self.client.post(remove, data={"confirm_remove": "1", "revision": revision}, headers=self.csrf()).status_code)
        self.assertIsNone(self.page().select_one("[data-agent-profile]"))
        self.assertEqual(404, self.client.get(edit).status_code)

    def test_required_profile_selects_have_localized_placeholder_and_keep_edit_value(self):
        for lang, role_hint, provider_hint in (
            ("de", "Rolle auswählen", "Anbieter auswählen"),
            ("en", "Choose a role", "Choose a provider"),
        ):
            with self.subTest(lang=lang):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = lang
                for field, hint in (("role", role_hint), ("provider", provider_hint)):
                    select = self.page().select_one(f"select[name={field}]")
                    self.assertTrue(select.has_attr("required"))
                    first = select.find("option", recursive=False)
                    self.assertEqual("", first["value"])
                    self.assertEqual(hint, first.get_text(strip=True))
                    self.assertTrue(first.has_attr("disabled"))
                    self.assertTrue(first.has_attr("selected"))
                    response = self.client.post(PATH, data={**PROFILE, field: ""}, headers=self.csrf())
                    self.assertEqual(400, response.status_code)
                self.assertIsNone(self.page().select_one("[data-agent-profile]"))
        edit = self.create()
        for lang in ("de", "en"):
            with self.client.session_transaction() as state:
                state["simpleoffice_language"] = lang
            for field in ("role", "provider"):
                form = self.page(path=edit)
                select = form.select_one(f"select[name={field}]")
                first = select.find("option", recursive=False)
                self.assertEqual("", first["value"])
                self.assertTrue(first.has_attr("disabled"))
                self.assertFalse(first.has_attr("selected"))
                self.assertEqual([PROFILE[field]], [option["value"] for option in select.select("option[selected]")])
                self.assertEqual(400, self.client.post(edit, data={**PROFILE, field: "", "revision": form.select_one("input[name=revision]")["value"]},
                                                       headers=self.csrf()).status_code)
        self.assertEqual(1, len(self.page().select("[data-agent-profile]")))

    def test_stale_profile_edit_cannot_overwrite_newer_model_or_provider(self):
        edit = self.create()
        for lang in ("de", "en"):
            with self.subTest(lang=lang):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = lang
                first = self.page(path=edit).select_one("input[name=revision]")["value"]
                second = self.page(path=edit).select_one("input[name=revision]")["value"]
                self.assertEqual(first, second)
                newer = {**PROFILE, "name": f"Newer {lang}", "provider": "compatible",
                         "model": f"model-{lang}", "revision": first}
                self.assertEqual(303, self.client.post(edit, data=newer, headers=self.csrf()).status_code)
                self.assertEqual(400, self.client.post(edit, data=PROFILE, headers=self.csrf()).status_code)
                response = self.client.post(edit, data={**PROFILE, "revision": second}, headers=self.csrf())
                self.assertEqual(409, response.status_code)
                self.assertEqual("private, no-store", response.headers["Cache-Control"])
                page = BeautifulSoup(response.data, "html.parser")
                self.assertIn("changed since" if lang == "en" else "seit dem Öffnen geändert",
                              page.select_one("main [role=alert]").get_text(" ", strip=True))
                self.assertEqual(newer["model"], page.select_one("input[name=model]")["value"])
                self.assertEqual("compatible", page.select_one("select[name=provider] option[selected]")["value"])
                current = page.select_one("input[name=revision]")["value"]
                self.assertNotEqual(second, current)
                self.assertIn(newer["model"], self.page().select_one("[data-agent-profile]").get_text(" ", strip=True))
                self.assertEqual(303, self.client.post(edit, data={**PROFILE, "revision": current},
                                                       headers=self.csrf()).status_code)

    def test_stale_invalid_edit_reports_conflict_before_field_validation(self):
        edit = self.create()
        for lang in ("de", "en"):
            with self.subTest(lang=lang):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = lang
                stale = self.page(path=edit).select_one("input[name=revision]")["value"]
                newer = {**PROFILE, "name": f"Current {lang}", "provider": "compatible",
                         "model": f"new-{lang}", "revision": stale}
                self.assertEqual(303, self.client.post(edit, data=newer, headers=self.csrf()).status_code)
                for invalid in ({"name": ""}, {"role": "invalid"}, {"model": "bad?model"}):
                    with self.subTest(invalid=invalid):
                        response = self.client.post(edit, data={**PROFILE, **invalid, "revision": stale},
                                                    headers=self.csrf())
                        self.assertEqual(409, response.status_code)
                        self.assertEqual("private, no-store", response.headers["Cache-Control"])
                        page = BeautifulSoup(response.data, "html.parser")
                        self.assertEqual(newer["model"], page.select_one("input[name=model]")["value"])
                        current = page.select_one("input[name=revision]")["value"]
                        self.assertNotEqual(stale, current)
                        self.assertEqual(400, self.client.post(edit, data={**newer, **invalid, "revision": current},
                                                               headers=self.csrf()).status_code)
                        self.assertIn(newer["model"], self.page().select_one("[data-agent-profile]").get_text(" ", strip=True))
                self.assertEqual(303, self.client.post(edit, data={**PROFILE, "revision": current},
                                                       headers=self.csrf()).status_code)

    def test_stale_removal_requires_review_and_fresh_confirmation(self):
        edit = self.create()
        remove = edit + "/remove"
        for lang in ("de", "en"):
            with self.subTest(lang=lang):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = lang
                page = self.page(path=edit)
                stale = page.select_one("[data-agent-remove-form] input[name=revision]")["value"]
                newer = {**PROFILE, "model": f"new-{lang}", "revision": stale}
                self.assertEqual(303, self.client.post(edit, data=newer, headers=self.csrf()).status_code)
                self.assertEqual(400, self.client.post(remove, data={"confirm_remove": "1"}, headers=self.csrf()).status_code)
                response = self.client.post(remove, data={"confirm_remove": "1", "revision": stale}, headers=self.csrf())
                self.assertEqual(409, response.status_code)
                self.assertEqual("private, no-store", response.headers["Cache-Control"])
                result = BeautifulSoup(response.data, "html.parser")
                self.assertEqual(newer["model"], result.select_one("input[name=model]")["value"])
                form = result.select_one("[data-agent-remove-form]")
                self.assertFalse(form.select_one("input[name=confirm_remove]").has_attr("checked"))
                self.assertNotEqual(stale, form.select_one("input[name=revision]")["value"])
                self.assertIsNotNone(self.page().select_one("[data-agent-profile]"))
        revision = self.page(path=edit).select_one("[data-agent-remove-form] input[name=revision]")["value"]
        self.assertEqual(303, self.client.post(remove, data={"confirm_remove": "1", "revision": revision},
                                              headers=self.csrf()).status_code)
        self.assertEqual(404, self.client.get(edit).status_code)

    def test_foreign_admin_and_ordinary_user_denied_and_identity_survives_rename(self):
        own = self.create()
        other = app.test_client()
        self._register(self.client, "OtherAgentOwner")
        self._login(other, "OtherAgentOwner")
        self.assertIsNone(self.page(other).select_one("[data-agent-setup-link]"))
        self.assertIsNone(self.page(other).select_one("[data-agent-profile]"))
        self.assertEqual(404, other.get(own).status_code)
        self.assertEqual(404, other.post(own, data=PROFILE, headers=self.csrf(other)).status_code)
        self.assertEqual(404, other.post(own + "/remove", data={"confirm_remove": "1"}, headers=self.csrf(other)).status_code)
        foreign = self.create(other, name="Other private name")
        self.assertEqual(404, self.client.get(foreign).status_code)  # owner is site admin
        self.assertEqual(404, self.client.post(foreign, data=PROFILE, headers=self.csrf()).status_code)
        self.assertEqual(404, self.client.post(foreign + "/remove", data={"confirm_remove": "1"}, headers=self.csrf()).status_code)
        self.assertEqual(404, self.client.get(own.upper()).status_code)
        self.assertNotIn("Other private name", self.page().get_text(" ", strip=True))
        with app.app_context():
            conn = db.get_db()
            conn.execute("UPDATE user SET username='RenamedAgentOwner' WHERE username='owner'")
            conn.commit()
        self.assertEqual(own, self.page().select_one("[data-agent-edit]")["href"])
        with app.app_context():
            conn = db.get_db()
            conn.execute("UPDATE user SET is_disabled=1 WHERE username='RenamedAgentOwner'")
            conn.commit()
        self.assertEqual(302, self.client.get(PATH).status_code)
        self.assertEqual(302, self.client.get(own).status_code)
        self.assertEqual(302, app.test_client().get(PATH).status_code)

    def test_rejects_bad_fields_duplicate_keys_csrf_and_credential_injection(self):
        from werkzeug.datastructures import MultiDict
        for changes in ({"provider": "anything"}, {"role": "root"}, {"name": ""}, {"model": "https://bad?secret=1"}, {"owner_id": "2"}, {"active": "1"}, {"api_key": "SYNTHETIC-NEVER-SAVE"}):
            with self.subTest(changes=changes):
                result = self.client.post(PATH, data={**PROFILE, **changes}, headers=self.csrf())
                self.assertEqual(400, result.status_code)
                self.assertNotIn(b"SYNTHETIC-NEVER-SAVE", result.data)
                self.assertIsNone(self.page().select_one("[data-agent-profile]"))
        multi = MultiDict([*PROFILE.items(), ("provider", "local")])
        self.assertEqual(400, self.client.post(PATH, data=multi, headers=self.csrf()).status_code)
        self.assertEqual(403, self.client.post(PATH, data=PROFILE).status_code)
        self.create()
        self.assertEqual(400, self.client.post(PATH, data=PROFILE, headers=self.csrf()).status_code)
        self.assertEqual(1, len(self.page().select("[data-agent-profile]")))
        with app.app_context():
            conn = db.get_db()
            columns = {row[1] for row in conn.execute("PRAGMA table_info(agent_profile_draft)")}
            self.assertEqual({"profile_id", "owner_id", "name", "role", "provider", "model"}, columns)
            self.assertFalse(any("key" in item or "secret" in item for item in columns))

    def test_profile_ingress_limit_before_csrf_and_no_web_export(self):
        from io import BytesIO
        edit = self.create()
        for path in (PATH, edit, edit + "/remove"):
            with self.subTest(path=path):
                file = self.client.post(path, data={"file": (BytesIO(b"fixture"), "file.txt")}, content_type="multipart/form-data")
                self.assertEqual(415, file.status_code)  # no CSRF intentionally
                self.assertEqual(413, self.client.post(path, data="name="+"x"*4096, content_type="application/x-www-form-urlencoded").status_code)
                self.assertEqual(400, self.client.post(path+"?ignored=1", data=PROFILE, headers=self.csrf()).status_code)
        self.assertEqual(1, len(self.page().select("[data-agent-profile]")))
        with self.client.session_transaction() as state:
            state["web_export_read_only"] = True
        for path in (PATH, edit):
            forbidden = self.client.get(path)
            self.assertEqual(403, forbidden.status_code)
            self.assertNotIn(PROFILE["name"].encode(), forbidden.data)
            self.assertEqual("private, no-store", forbidden.headers["Cache-Control"])
        self.assertEqual(200, self.client.get("/chat/?ordinary=1").status_code)
        with self.client.session_transaction() as state:
            state.pop("web_export_read_only", None)
        self.assertEqual(edit, self.page().select_one("[data-agent-edit]")["href"])

    def test_limit_owner_session_revalidation_and_additive_schema(self):
        from app.agent_profile_drafts import create_draft, list_drafts, MAX_PROFILES
        with app.app_context():
            conn = db.get_db()
            owner = conn.execute("SELECT id,auth_version FROM user WHERE username='owner'").fetchone()
            args = (owner["id"], owner["auth_version"])
            ids = [create_draft(conn, *args, (f"Synthetic draft {i}", "qa", "local", ""))
                   for i in range(MAX_PROFILES)]
            db.ensure_auth_database()
            self.assertEqual(["owner_id", "profile_id"], [row[2] for row in conn.execute("PRAGMA index_info(agent_profile_draft_owner_ref)")])
            self.assertTrue(any(row[1] == "agent_profile_draft_owner_ref" and row[2] for row in conn.execute("PRAGMA index_list(agent_profile_draft)")))
            self.assertEqual(set(ids), {row["profile_id"] for row in list_drafts(conn, args[0])})
            with self.assertRaises(ValueError):
                create_draft(conn, *args, ("Beyond limit", "qa", "local", ""))
            conn.execute("UPDATE user SET auth_version=auth_version+1 WHERE id=?", (args[0],))
            conn.commit()
            from app.agent_profile_drafts import update_draft, remove_draft
            with self.assertRaises(PermissionError):
                update_draft(conn, *args, ids[0], ("Revoked", "qa", "local", ""))
            with self.assertRaises(PermissionError):
                remove_draft(conn, *args, ids[0])
            self.assertEqual(MAX_PROFILES, len(list_drafts(conn, args[0])))
            self.assertFalse(conn.in_transaction)

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_AGENT_PROFILE_BROWSER") == "1", "prepared Chromium runner")
    def test_de_en_chat_entry_and_profile_keyboard_at_390_1280(self):
        import threading
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server
        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            origin = f"http://127.0.0.1:{server.server_port}"
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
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
                                    entry = page.locator("[data-agent-profiles-entry]")
                                    for _ in range(120):
                                        page.keyboard.press("Tab")
                                        if entry.evaluate("el => el === document.activeElement"):
                                            break
                                    expect(entry).to_be_focused()
                                    page.keyboard.press("Enter")
                                    page.wait_for_url("**/chat/agents")
                                    form = page.locator("[data-agent-profile-form]")
                                    expect(form).to_be_visible()
                                    field = form.locator("input[name=name]")
                                    for _ in range(120):
                                        page.keyboard.press("Tab")
                                        if field.evaluate("el => el === document.activeElement"):
                                            break
                                    expect(field).to_be_focused()
                                    field.fill(f"Keyboard fixture {lang}")
                                    def tab_to(control):
                                        # The existing global field-help button is a real
                                        # additional Tab stop before each input when enabled.
                                        for _ in range(4):
                                            page.keyboard.press("Tab")
                                            if control.evaluate("el => el === document.activeElement"):
                                                break
                                        expect(control).to_be_focused()
                                    role = form.locator("select[name=role]")
                                    provider = form.locator("select[name=provider]")
                                    tab_to(role)
                                    expect(role).to_have_value("")
                                    page.keyboard.press("ArrowDown")
                                    page.keyboard.press("ArrowDown")
                                    expect(role).to_have_value("development")
                                    tab_to(provider)
                                    expect(provider).to_have_value("")
                                    page.keyboard.press("ArrowDown")
                                    page.keyboard.press("ArrowDown")
                                    expect(provider).to_have_value("openai")
                                    tab_to(form.locator("input[name=model]"))
                                    page.keyboard.type("Test-Model")
                                    tab_to(form.get_by_role("button", name=("Entwurf speichern" if lang == "de" else "Save draft")))
                                    page.keyboard.press("Enter")
                                    row = page.locator("[data-agent-profile]").filter(has_text=f"Keyboard fixture {lang}")
                                    expect(row.locator("[data-agent-status]")).to_have_text("Entwurf – nicht verbunden" if lang == "de" else "Draft – not connected")
                                    self.assertTrue(row.evaluate("el => el.scrollWidth <= el.clientWidth + 1"))
                                    expect(row).to_contain_text("Entwicklung" if lang == "de" else "Development")
                                    expect(row).to_contain_text("OpenAI / ChatGPT-Modelle" if lang == "de" else "OpenAI / ChatGPT models")
                                    def walk_to(control):
                                        for _ in range(120):
                                            page.keyboard.press("Tab")
                                            if control.evaluate("el => el === document.activeElement"):
                                                break
                                        expect(control).to_be_focused()
                                    edit_link = row.locator("[data-agent-edit]")
                                    walk_to(edit_link)
                                    page.keyboard.press("Enter")
                                    edit_field = page.locator("[data-agent-profile-form] input[name=name]")
                                    expect(edit_field).to_have_value(f"Keyboard fixture {lang}")
                                    walk_to(edit_field)
                                    page.keyboard.press("Control+a")
                                    page.keyboard.type(f"Edited fixture {lang}")
                                    save = page.locator("[data-agent-profile-form] button[type=submit]")
                                    walk_to(save)
                                    page.keyboard.press("Enter")
                                    changed = page.locator("[data-agent-profile]").filter(has_text=f"Edited fixture {lang}")
                                    expect(changed).to_be_visible()
                                    walk_to(changed.locator("[data-agent-edit]"))
                                    page.keyboard.press("Enter")
                                    removal = page.locator("[data-agent-remove-form]")
                                    confirm = removal.locator("input[name=confirm_remove]")
                                    expect(confirm).not_to_be_checked()
                                    walk_to(confirm)
                                    page.keyboard.press("Space")
                                    expect(confirm).to_be_checked()
                                    walk_to(removal.locator("button[type=submit]"))
                                    page.keyboard.press("Enter")
                                    expect(page.locator("[data-agent-profile]").filter(has_text=f"Edited fixture {lang}")).to_have_count(0)
                                finally:
                                    context.close()
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join(timeout=5)
