from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from app import app
from app import db as database
from app.companion_agent import CompanionProcessProbeError, install, status
from app.file_lock import exclusive_file_lock
from app.linux_remote_presets import LinuxRemotePresets
from app.password_security import hash_password
from app.remote_app_catalog import RemoteAppCatalog


class RemoteAppCatalogSecurityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.root = base / "documents"
        self.executable = base / "trusted.exe"
        self.executable.write_bytes(b"synthetic executable fixture")
        self.saved = {
            key: app.config.get(key)
            for key in ("DATABASE", "DOCUMENT_ROOT", "TESTING", "TEST_CSRF_PROTECTION")
        }
        app.config.update(
            DATABASE=str(base / "users.sqlite"),
            DOCUMENT_ROOT=str(self.root),
            TESTING=True,
            TEST_CSRF_PROTECTION=False,
        )
        with app.app_context():
            database.ensure_auth_database()
            db = database.get_db()
            cursor = db.execute(
                "INSERT INTO user(username,password,display_name,is_admin,is_disabled,"
                "auth_version,created_at,updated_at) VALUES(?,?,?,0,0,1,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                ("ordinary-user", hash_password("Remote-App-Test-Passphrase-42"), "Ordinary User"),
            )
            self.user_id = cursor.lastrowid
            db.commit()
        self.client = app.test_client()
        response = self.client.post(
            "/auth/login",
            data={"username": "ordinary-user", "password": "Remote-App-Test-Passphrase-42"},
        )
        self.assertIn(response.status_code, {200, 302})

    def tearDown(self) -> None:
        app.config.update(self.saved)
        self.temp.cleanup()

    def _promote_test_admin(self) -> None:
        with app.app_context():
            db = database.get_db()
            db.execute("UPDATE user SET is_admin=1 WHERE id=?", (self.user_id,))
            db.commit()
        self.csrf = "linux-preset-test-token-over-32-characters"
        with self.client.session_transaction() as session:
            session["_csrf_token"] = self.csrf
            session["simpleoffice_language"] = "de"
        app.config["TEST_CSRF_PROTECTION"] = True

    def test_busy_companion_lifecycle_returns_conflict_without_state_changes(self) -> None:
        self._promote_test_admin()
        install(self.root)
        control = self.root / ".simpleoffice-meta"
        state = control / "companion-agent.json"
        before = state.read_bytes()
        with exclusive_file_lock(control / ".companion-agent.lock"):
            for action in ("install", "start", "stop"):
                with self.subTest(action=action):
                    response = self.client.post(
                        f"/admin/remote/agent/{action}", data={"_csrf_token": self.csrf},
                    )
                    self.assertEqual(409, response.status_code)
                    self.assertEqual(before, state.read_bytes())
                    self.assertFalse((control / "companion-agent-stop.json").exists())
            self.assertEqual(200, self.client.get("/admin/remote").status_code)
        self.assertIn(self.client.post(
            "/admin/remote/agent/install", data={"_csrf_token": self.csrf},
        ).status_code, {302, 303})

    def test_unavailable_companion_probe_does_not_clear_or_restart_agent(self) -> None:
        self._promote_test_admin()
        install(self.root)
        control = self.root / ".simpleoffice-meta"
        state = control / "companion-agent.json"
        identity = {"version": 3, "installed": True, "pid": 12345, "instance_token": "synthetic-instance"}
        state.write_text(json.dumps(identity), encoding="utf-8")
        (control / "companion-agent-heartbeat.json").write_text(json.dumps({
            **identity, "heartbeat_at": int(time.time()),
        }), encoding="utf-8")
        before = state.read_bytes()
        with patch("app.companion_agent._pid_alive", side_effect=CompanionProcessProbeError("private probe detail")), patch(
            "app.companion_agent.subprocess.Popen",
        ) as spawn, patch("app.remote_admin.audit") as audit:
            self.assertEqual(503, self.client.get("/admin/remote").status_code)
            for action in ("start", "stop"):
                with self.subTest(action=action):
                    response = self.client.post(f"/admin/remote/agent/{action}", data={"_csrf_token": self.csrf})
                    self.assertEqual(503, response.status_code)
                    self.assertNotIn("private probe detail", response.get_data(as_text=True))
                    self.assertEqual(before, state.read_bytes())
                    self.assertFalse((control / "companion-agent-stop.json").exists())
            self.assertEqual(200, self.client.get("/remote/apps").status_code)
            spawn.assert_not_called()
            audit.assert_called_once_with(
                "remote_agent_started", "service", "companion-agent", outcome="failure",
                detail={"error_type": "CompanionProcessProbeError"},
            )

    def test_android_admin_shows_local_services_not_desktop_process_or_exe_form(self) -> None:
        self._promote_test_admin()
        with patch("app.companion_agent.platform_name", return_value="android"), patch(
            "app.remote_admin._linux_preset_host", return_value=False
        ), patch("app.remote_admin.start") as start_worker, patch(
            "app.remote_admin.install"
        ) as install_worker, patch("app.remote_admin.RemoteAppCatalog.publish") as publish:
            response = self.client.get("/admin/remote")
            self.assertEqual(200, response.status_code)
            self.assertIn(b"data-android-local-status", response.data)
            self.assertIn(b"data-android-local-catalog", response.data)
            self.assertNotIn(b'id="remote-app-executable"', response.data)
            self.assertNotIn(b'action="/admin/remote/agent/start"', response.data)
            for path in ("/admin/remote/agent/start", "/admin/remote/agent/install", "/admin/remote/apps"):
                self.assertEqual(409, self.client.post(path, data={"_csrf_token": self.csrf}).status_code)
            start_worker.assert_not_called()
            install_worker.assert_not_called()
            publish.assert_not_called()
            local = self.client.get("/remote/apps?agent=local")
            self.assertEqual(200, local.status_code)
            self.assertIn(b"data-local-clock", local.data)
        with patch("app.companion_agent.platform_name", return_value="windows"), patch(
            "app.remote_admin._linux_preset_host", return_value=False
        ):
            windows = self.client.get("/admin/remote")
            self.assertIn(b'id="remote-app-executable"', windows.data)
            self.assertNotIn(b"data-android-local-catalog", windows.data)

    def test_linux_worker_report_is_admin_only_and_expires(self) -> None:
        import json
        import time

        with patch("app.remote_admin.configured_worker_diagnosis") as diagnosis:
            self.assertEqual(403, self.client.get("/admin/remote").status_code)
            diagnosis.assert_not_called()
        self._promote_test_admin()
        self.root.mkdir(parents=True, exist_ok=True)
        report = self.root / "worker-test.json"
        report.write_text(json.dumps({
            "schema": 1, "checked_at": int(time.time()), "profiles": {"libreoffice": "missing_program"},
        }), encoding="utf-8")
        LinuxRemotePresets(self.root).change("libreoffice", enabled=True)
        with patch("app.remote_admin._linux_preset_host", return_value=True), patch.dict(
                os.environ, {"SIMPLEOFFICE_LINUX_WORKER_STATUS_FILE": str(report)}):
            fresh = self.client.get("/admin/remote")
            self.assertEqual(200, fresh.status_code)
            self.assertIn(b'data-linux-worker-state="missing_program"', fresh.data)
            self.assertNotIn(str(report).encode(), fresh.data)
            report.write_text(json.dumps({
                "schema": 1, "checked_at": 1, "profiles": {"libreoffice": "missing_program"},
            }), encoding="utf-8")
            expired = self.client.get("/admin/remote")
            self.assertIn(b'data-linux-worker-state="unavailable"', expired.data)
            self.assertIn(b'data-linux-worker-report-state="expired"', expired.data)
            report.write_text("invalid", encoding="utf-8")
            self.assertIn(b'data-linux-worker-report-state="invalid"', self.client.get("/admin/remote").data)
            report.unlink()
            self.assertIn(b'data-linux-worker-report-state="missing"', self.client.get("/admin/remote").data)

    def test_linux_admin_can_activate_and_disable_only_fixed_preset_ids(self) -> None:
        self._promote_test_admin()
        expected = "/admin/remote/linux-profiles/libreoffice"
        with patch("app.remote_admin._linux_preset_host", return_value=True):
            landing = self.client.get("/admin/remote")
            self.assertEqual(200, landing.status_code)
            markup = landing.get_data(as_text=True)
            for name in ("LibreOffice", "Nautilus", "GIMP", "Gedit", "Evince", "Inkscape"):
                self.assertIn(name, markup)
            self.assertIn(expected, markup)
            self.assertFalse((self.root / ".simpleoffice-meta/linux-remote-presets.json").exists())
            self.assertEqual(403, self.client.post(expected, data={"action": "enable"}).status_code)
            for url, data in (
                ("/admin/remote/linux-profiles/bash", {"action": "enable"}),
                (expected, {"action": "enable", "executable": "/usr/bin/sh"}),
                (expected, {"action": "start"}),
            ):
                self.assertEqual(400, self.client.post(url, data={**data, "_csrf_token": self.csrf}).status_code)
            self.assertEqual(303, self.client.post(expected, data={
                "action": "enable", "_csrf_token": self.csrf,
            }).status_code)
            store = LinuxRemotePresets(self.root)
            self.assertEqual(store.enabled(), {"libreoffice"})
            self.assertEqual([], RemoteAppCatalog(self.root).all())
            overview = self.client.get("/admin/remote").get_data(as_text=True)
            self.assertIn("Startdienst noch nicht angebunden", overview)
            self.assertIn("Hier kann keine Anwendung gestartet werden", overview)
            self.assertEqual(303, self.client.post(expected, data={
                "action": "disable", "_csrf_token": self.csrf,
            }).status_code)
            self.assertEqual(store.enabled(), set())

    @unittest.skipUnless(os.getenv("SIMPLEOFFICE_LINUX_PRESETS_BROWSER") == "1", "Linux preset Chromium gate")
    def test_linux_admin_activates_preset_in_mobile_browser(self) -> None:
        from playwright.sync_api import expect, sync_playwright
        from tests.test_inventory_work_hub_browser import app_origin

        self._promote_test_admin()
        expected = "/admin/remote/linux-profiles/gimp"
        report = Path(self.temp.name) / "mobile-worker-fixture.json"
        with (
            patch.dict(os.environ, {"SIMPLEOFFICE_LINUX_WORKER_STATUS_FILE": str(report)}),
            app_origin() as origin,
            sync_playwright() as pw,
        ):
            browser = pw.chromium.launch()
            try:
                page = browser.new_page(viewport={"width": 390, "height": 900}, service_workers="block")
                page.goto(origin + "/auth/login")
                user = page.locator('input[name="username"]')
                user.fill("ordinary-user")
                page.locator('input[name="password"]').fill("Remote-App-Test-Passphrase-42")
                with page.expect_navigation(wait_until="domcontentloaded"):
                    page.locator("form").filter(has=user).locator('button[type="submit"]').click()
                page.goto(origin + "/admin/remote")
                profiles = page.locator("#linux-profiles")
                expect(profiles).to_be_visible()
                gimp = profiles.locator(f'form[action="{expected}"]')
                expect(gimp.locator('input[name="action"]')).to_have_value("enable")
                for width in (320, 390):
                    page.set_viewport_size({"width": width, "height": 900})
                    self.assertLessEqual(profiles.evaluate("el => el.scrollWidth"), width)
                screenshot = os.getenv("SIMPLEOFFICE_LINUX_PRESETS_SCREENSHOTS")
                if screenshot:
                    Path(screenshot).mkdir(parents=True, exist_ok=True)
                    gimp.scroll_into_view_if_needed()
                    page.screenshot(path=str(Path(screenshot) / "01-preset-disabled.png"))
                with page.expect_navigation(wait_until="domcontentloaded"):
                    gimp.get_by_role("button").click()
                expect(page).to_have_url(origin + "/admin/remote#linux-profiles")
                expect(gimp.locator('input[name="action"]')).to_have_value("disable")
                self.assertEqual(LinuxRemotePresets(self.root).enabled(), {"gimp"})
                expect(profiles.locator('[data-linux-worker-report-state="missing"]')).to_be_visible()
                report.write_text(json.dumps({"schema": 1, "checked_at": 1,
                                              "profiles": {"gimp": "missing_program"}}), encoding="utf-8")
                page.reload(wait_until="domcontentloaded")
                expect(profiles.locator('[data-linux-worker-report-state="expired"]')).to_be_visible()
                report.write_text(json.dumps({"schema": 1, "checked_at": int(time.time()),
                                              "profiles": {"gimp": "missing_program"}}), encoding="utf-8")
                page.reload(wait_until="domcontentloaded")
                expect(profiles.locator('[data-linux-worker-state="missing_program"]')).to_be_visible()
                expect(profiles.locator("[data-linux-worker-report-state]")).to_have_count(0)
                self.assertLessEqual(profiles.evaluate("el => el.scrollWidth"), 390)
                gimp.get_by_role("button").focus()
                expect(gimp.get_by_role("button")).to_be_focused()
                if screenshot:
                    gimp.scroll_into_view_if_needed()
                    page.screenshot(path=str(Path(screenshot) / "02-preset-enabled.png"))
                page.reload(wait_until="domcontentloaded")
                expect(gimp.locator('input[name="action"]')).to_have_value("disable")
                with page.expect_navigation(wait_until="domcontentloaded"):
                    gimp.get_by_role("button").click()
                expect(gimp.locator('input[name="action"]')).to_have_value("enable")
            finally:
                browser.close()

    @unittest.skipUnless(os.getenv("SIMPLEOFFICE_SMART_STATUS_BROWSER") == "1", "SMART status Chromium gate")
    def test_smart_snapshot_refresh_in_mobile_and_desktop_browser(self) -> None:
        from datetime import datetime, timezone
        from playwright.sync_api import expect, sync_playwright
        from tests.test_inventory_work_hub_browser import app_origin

        self._promote_test_admin()
        report = Path(self.temp.name) / "smart-browser-fixture.json"
        with (
            patch.dict(os.environ, {"SIMPLEOFFICE_SMART_STATUS_FILE": str(report)}),
            patch("app.local_system_status.time") as clock,
            app_origin(drain_requests=True) as origin,
            sync_playwright() as pw,
        ):
            browser = pw.chromium.launch()
            try:
                for width, language, refresh in ((390, "de", "Status aktualisieren"), (1280, "en", "Refresh status")):
                    with self.subTest(width=width, language=language):
                        with app.app_context():
                            db = database.get_db()
                            db.execute("UPDATE user SET interface_language=? WHERE id=?", (language, self.user_id))
                            db.commit()
                        measured = int(time.time()) - 119
                        clock.time.return_value = measured + 119
                        report.write_text(json.dumps({"schema": 1, "checked_at": measured, "healthy": 0}))
                        context = browser.new_context(viewport={"width": width, "height": 900}, service_workers="block")
                        try:
                            page = context.new_page()
                            page.goto(origin + "/auth/login")
                            user = page.locator('input[name="username"]')
                            user.fill("ordinary-user")
                            page.locator('input[name="password"]').fill("Remote-App-Test-Passphrase-42")
                            with page.expect_navigation(wait_until="domcontentloaded"):
                                page.locator("form").filter(has=user).locator('button[type="submit"]').click()
                            page.goto(origin + "/remote/apps")
                            expect(page.locator("html")).to_have_attribute("lang", language)
                            expect(page.locator('[data-smart-health="0"]')).to_be_visible()
                            utc = datetime.fromtimestamp(measured, timezone.utc).isoformat(timespec="seconds")
                            expect(page.locator("[data-smart-checked-at]")).to_have_text(utc)
                            expect(page.locator("[data-smart-checked-at]")).to_have_attribute("datetime", utc)
                            link = page.get_by_role("link", name=refresh)
                            expect(link).to_be_visible()
                            status = page.locator("[data-smart-status]")
                            self.assertLessEqual(status.evaluate("el => el.scrollWidth"), status.evaluate("el => el.clientWidth"))
                            clock.time.return_value = measured + 120
                            link.focus()
                            with page.expect_navigation(wait_until="domcontentloaded"):
                                link.press("Enter")
                            expect(page.locator('[data-smart-status="unavailable"]')).to_be_visible()
                            expect(page.locator("[data-smart-checked-at]")).to_have_count(0)
                            expect(page.locator("[data-smart-health]")).to_have_count(0)
                        finally:
                            context.close()
            finally:
                browser.close()

    def test_linux_remote_preset_configuration_rejects_non_admin_and_non_linux(self) -> None:
        url = "/admin/remote/linux-profiles/gimp"
        path = self.root / ".simpleoffice-meta/linux-remote-presets.json"
        with patch("app.remote_admin._linux_preset_host", return_value=True):
            self.assertEqual(403, self.client.post(url, data={"action": "enable"}).status_code)
        self._promote_test_admin()
        with patch("app.remote_admin._linux_preset_host", return_value=False):
            self.assertEqual(404, self.client.post(url, data={
                "action": "enable", "_csrf_token": self.csrf,
            }).status_code)
        self.assertFalse(path.exists())

    def test_linux_remote_preset_unknown_stored_data_is_not_overwritten(self) -> None:
        self._promote_test_admin()
        path = self.root / ".simpleoffice-meta/linux-remote-presets.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        invalid = b'{"version": 1, "enabled": ["bash"]}'
        path.write_bytes(invalid)
        with patch("app.remote_admin._linux_preset_host", return_value=True):
            overview = self.client.get("/admin/remote").get_data(as_text=True)
            self.assertIn("Profilkonfiguration ist nicht lesbar", overview)
            response = self.client.post("/admin/remote/linux-profiles/nautilus", data={
                "action": "enable", "_csrf_token": self.csrf,
            })
            self.assertEqual(409, response.status_code)
        self.assertEqual(path.read_bytes(), invalid)

    def test_non_admin_cannot_publish_an_executable_path(self) -> None:
        response = self.client.post(
            "/admin/remote/apps",
            data={"label": "Synthetic App", "executable": str(self.executable)},
        )

        self.assertEqual(403, response.status_code)
        self.assertEqual([], RemoteAppCatalog(self.root).all())

    def test_publication_route_requires_windows_and_preserves_explicit_grants(self) -> None:
        self._promote_test_admin()
        data = {
            "label": "Synthetic App", "executable": str(self.executable),
            "allowed_user_ids": str(self.user_id), "_csrf_token": self.csrf,
        }
        for platform in ("android", "linux", "macos"):
            with self.subTest(platform=platform), patch(
                "app.companion_agent.platform_name", return_value=platform
            ):
                self.assertEqual(409, self.client.post("/admin/remote/apps", data=data).status_code)
                self.assertEqual([], RemoteAppCatalog(self.root).all())

        with patch("app.companion_agent.platform_name", return_value="windows"):
            self.assertIn(self.client.post("/admin/remote/apps", data=data).status_code, {302, 303})
            catalog = RemoteAppCatalog(self.root)
            entries = catalog.all()
            self.assertEqual(1, len(entries))
            self.assertEqual("Synthetic App", entries[0]["label"])
            self.assertEqual([self.user_id], entries[0]["allowed_user_ids"])

    def test_catalog_launch_resolves_only_the_published_unchanged_executable(self) -> None:
        catalog = RemoteAppCatalog(self.root)
        published = catalog.publish(label="Synthetic App", executable=str(self.executable))

        self.assertEqual(str(self.executable.resolve()), catalog.launch_spec(published["app_id"])["executable"])
        self.executable.write_bytes(b"changed executable fixture")
        with self.assertRaisesRegex(ValueError, "muss erneut veröffentlicht werden"):
            catalog.launch_spec(published["app_id"])

    def test_catalog_rejects_shell_and_relative_executable_paths(self) -> None:
        catalog = RemoteAppCatalog(self.root)
        shell = self.root / "cmd.exe"
        shell.parent.mkdir(parents=True, exist_ok=True)
        shell.write_bytes(b"synthetic shell fixture")

        with self.assertRaises(ValueError):
            catalog.publish(label="Shell", executable=str(shell))
        with self.assertRaises(ValueError):
            catalog.publish(label="Relative", executable="trusted.exe")
        self.assertEqual([], catalog.all())

    def test_user_catalog_requires_login_and_has_no_mutation_route(self) -> None:
        anonymous = app.test_client().get("/remote/apps")
        self.assertEqual(302, anonymous.status_code)
        self.assertTrue(anonymous.location.endswith("/auth/login"))
        catalog_routes = list(app.url_map.iter_rules("remote_apps.index"))
        self.assertEqual({"GET", "HEAD", "OPTIONS"}, catalog_routes[0].methods)
        self.assertIn(self.client.post("/remote/apps").status_code, {404, 405})

    def test_catalog_renders_only_explicit_grants_with_safe_display_fields(self) -> None:
        catalog = RemoteAppCatalog(self.root)
        visible = catalog.publish(
            label="Shared <b>Editor</b>", executable=str(self.executable),
            description='<img src="x">', allowed_user_ids=[self.user_id], favorite=True,
        )
        catalog.publish(label="Another account only", executable=str(self.executable), allowed_user_ids=[self.user_id + 500])
        catalog.publish(label="Administration only", executable=str(self.executable))
        disabled = catalog.publish(label="Disabled editor", executable=str(self.executable), allowed_user_ids=[self.user_id])
        catalog.update(disabled["app_id"], enabled=False)
        bad_description = {
            "app_id": "malformed", "label": "Another shared editor", "allowed_user_ids": [self.user_id],
            "description": {"private": "private-malformed-description"},
        }
        data = json.loads(catalog.path.read_text(encoding="utf-8"))
        data["apps"].append(bad_description)
        catalog.path.write_text(json.dumps(data), encoding="utf-8")

        # These query parameters do not affect the signed-in user's access.
        response = self.client.get("/remote/apps", query_string={"user_id": self.user_id + 500, "is_admin": 1})
        self.assertEqual(200, response.status_code)
        self.assertTrue(response.cache_control.private)
        self.assertTrue(response.cache_control.no_store)
        body = response.get_data(as_text=True)
        self.assertIn('href="/remote/apps"', body)
        self.assertIn("Shared &lt;b&gt;Editor&lt;/b&gt;", body)
        self.assertIn("&lt;img src=", body)
        self.assertIn("Another shared editor", body)
        for hidden in ("Another account only", "Administration only", "Disabled editor",
                       str(self.executable), visible["sha256"], visible["app_id"], '<img src="x">',
                       "private-malformed-description"):
            self.assertNotIn(hidden, body)

        catalog.update(visible["app_id"], allowed_user_ids=[])
        catalog.remove("malformed")
        with self.client.session_transaction() as session:
            session["simpleoffice_language"] = "de"
        after_revocation = self.client.get("/remote/apps").get_data(as_text=True)
        self.assertNotIn("Shared &lt;b&gt;Editor", after_revocation)
        self.assertIn("Für dein Konto sind keine Anwendungen freigegeben", after_revocation)

    def test_catalog_handles_all_agent_availability_states(self) -> None:
        RemoteAppCatalog(self.root).publish(
            label="Shared synthetic editor", executable=str(self.executable), allowed_user_ids=[self.user_id],
        )
        active = {"platform": "windows", "installed": True, "running": True, "stop_pending": False,
                  "pid": 93014, "started_at": "hidden-operational-start-time"}
        cases = {
            "active": active,
            "offline": {**active, "running": False},
            "missing": {**active, "installed": False, "running": False},
            "stopping": {**active, "stop_pending": True},
            "unsupported": {**active, "platform": "linux"},
            "unknown": OSError("private runtime probe details"),
        }
        for expected, agent_state in cases.items():
            with self.subTest(expected=expected):
                if isinstance(agent_state, Exception):
                    mocked_status = patch("app.remote_apps.status", side_effect=agent_state)
                else:
                    mocked_status = patch("app.remote_apps.status", return_value=agent_state)
                with mocked_status:
                    response = self.client.get("/remote/apps")
                self.assertEqual(200, response.status_code)
                body = response.get_data(as_text=True)
                self.assertIn(f'data-agent-status="{expected}"', body)
                self.assertIn("Shared synthetic editor", body)
                self.assertNotIn("hidden-operational-start-time", body)
                self.assertNotIn("private runtime probe details", body)

    def test_local_services_without_windows_and_with_permission_revocation(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        agent = {"platform": "linux", "installed": False, "running": False, "stop_pending": False}
        with patch("app.remote_apps.status", return_value=agent):
            response = self.client.get("/remote/apps")
            self.assertEqual(200, response.status_code)
            markup = response.get_data(as_text=True)
            self.assertIn("data-local-clock", markup)
            self.assertIn('data-local-storage-status="available"', markup)
            self.assertIn('data-smart-status="unavailable"', markup)
            self.assertIn('data-local-service="documents"', markup)
            self.assertNotIn("Remote applications require a Windows host.", markup)
            self.assertTrue(response.cache_control.no_store)
            with app.app_context():
                db = database.get_db()
                db.execute(
                    "INSERT INTO user_permission(user_id,feature,enabled,updated_at) "
                    "VALUES(?, 'documents', 0, CURRENT_TIMESTAMP)", (self.user_id,),
                )
                db.commit()
            with patch("app.local_system_status.document_storage_usage", side_effect=AssertionError("denied probe")):
                denied = self.client.get("/remote/apps")
            self.assertEqual(200, denied.status_code)
            body = denied.get_data(as_text=True)
            self.assertIn("data-local-clock", body)
            self.assertIn('data-local-storage-status="denied"', body)
            self.assertNotIn('data-local-service="documents"', body)
            self.assertEqual(403, self.client.get("/documents/").status_code)

    def test_typed_local_catalog_uses_session_permissions_and_no_store(self) -> None:
        endpoint = "/remote/apps/capabilities"
        self.assertEqual(302, app.test_client().get(endpoint).status_code)
        self.root.mkdir(parents=True, exist_ok=True)
        response = self.client.get(endpoint, query_string={"agent": "local", "root": "/untrusted"})
        self.assertEqual(200, response.status_code)
        self.assertTrue(response.cache_control.private)
        self.assertTrue(response.cache_control.no_store)
        payload = response.get_json()
        self.assertEqual("local", payload["source"])
        self.assertEqual(1, payload["version"])
        entries = payload["capabilities"]
        self.assertEqual("available", entries["storage"]["status"])
        self.assertEqual("/documents/", entries["documents"]["href"])
        self.assertNotIn(str(self.root), response.get_data(as_text=True))
        self.assertNotIn("/untrusted", response.get_data(as_text=True))
        self.assertEqual(405, self.client.post(endpoint).status_code)
        with app.app_context():
            db = database.get_db()
            db.execute(
                "INSERT INTO user_permission(user_id,feature,enabled,updated_at) "
                "VALUES(?, 'documents', 0, CURRENT_TIMESTAMP)", (self.user_id,),
            )
            db.commit()
        with patch("app.local_system_status.document_storage_usage", side_effect=AssertionError("denied probe")):
            denied = self.client.get(endpoint, query_string={"user_id": self.user_id + 1, "is_admin": 1})
        self.assertEqual(200, denied.status_code)
        self.assertTrue(denied.cache_control.no_store)
        entries = denied.get_json()["capabilities"]
        self.assertEqual({"kind": "status", "status": "denied"}, entries["storage"])
        self.assertEqual({"kind": "web", "status": "denied"}, entries["documents"])
        self.assertEqual("available", entries["clock"]["status"])
        self.assertEqual(403, self.client.get("/documents/").status_code)

    def test_local_catalog_rejects_wrong_or_ambiguous_agent_before_probe(self) -> None:
        endpoint = "/remote/apps/capabilities"
        for query in ("agent=remote", "agent=", "agent=LOCAL", "agent=local&agent=remote",
                      "agent=remote&agent=local", "agent=local&agent=local",
                      "agent=..%2Fhost", "agent=https%3A%2F%2Fexample.invalid"):
            with self.subTest(query=query), patch("app.remote_apps._local_catalog") as catalog:
                response = self.client.get(endpoint + "?" + query)
                self.assertEqual(404, response.status_code)
                self.assertTrue(response.cache_control.no_store)
                catalog.assert_not_called()
        self.assertEqual(302, app.test_client().get(endpoint + "?agent=remote").status_code)
        self.assertEqual("local", self.client.get(endpoint).get_json()["source"])

    def test_html_catalog_rejects_wrong_agent_without_substituting_local(self) -> None:
        endpoint = "/remote/apps"
        for query in ("agent=peer-fixture", "agent=", "agent=LOCAL",
                      "agent=local&agent=peer-fixture", "agent=local&agent=local"):
            with self.subTest(query=query), patch("app.remote_apps._render_catalog", return_value="unexpected local catalog") as render:
                response = self.client.get(endpoint + "?" + query)
                self.assertEqual(404, response.status_code)
                self.assertTrue(response.cache_control.no_store)
                self.assertNotIn(b"unexpected local catalog", response.data)
                render.assert_not_called()
        for query in ("", "?agent=local"):
            valid = self.client.get(endpoint + query)
            self.assertEqual(200, valid.status_code)
            self.assertIn(b"data-local-clock", valid.data)

    def test_admin_catalog_and_user_view_preserve_distinct_scope(self) -> None:
        catalog = RemoteAppCatalog(self.root)
        catalog.publish(label="Administration only", executable=str(self.executable))
        with app.app_context():
            db = database.get_db()
            db.execute("UPDATE user SET is_admin=1 WHERE id=?", (self.user_id,))
            db.commit()
        self.assertNotIn("Administration only", self.client.get("/remote/apps").get_data(as_text=True))
        self.assertIn("Administration only", self.client.get("/admin/remote").get_data(as_text=True))

    def test_reading_missing_or_malformed_catalog_does_not_grant_access(self) -> None:
        catalog = RemoteAppCatalog(self.root / "absent")
        self.assertEqual([], catalog.visible_for(self.user_id))
        self.assertFalse(catalog.control.exists())
        catalog.control.mkdir(parents=True)
        malformed = {"apps": [None, {"label": "Malformed grant", "allowed_user_ids": str(self.user_id)}]}
        catalog.path.write_text(json.dumps(malformed), encoding="utf-8")
        self.assertEqual([], catalog.visible_for(self.user_id))

    def test_agent_status_read_does_not_create_state(self) -> None:
        root = self.root / "agent-state"
        self.assertFalse(status(root)["installed"])
        self.assertFalse(root.exists())
        self.assertTrue(install(root)["installed"])
        self.assertTrue((root / ".simpleoffice-meta" / "companion-agent.json").is_file())

    def test_catalog_uses_heartbeat_without_running_a_process_probe(self) -> None:
        control = self.root / ".simpleoffice-meta"
        control.mkdir(parents=True, exist_ok=True)
        state = {"installed": True, "pid": 12345, "instance_token": "synthetic-instance"}
        heartbeat_path = control / "companion-agent-heartbeat.json"
        (control / "companion-agent.json").write_text(json.dumps(state), encoding="utf-8")
        with patch("app.companion_agent.platform_name", return_value="windows"), patch(
            "app.companion_agent._pid_alive", side_effect=AssertionError("user view must not probe the process"),
        ):
            for expected, age in (("active", 0), ("offline", 60)):
                with self.subTest(expected=expected):
                    heartbeat = {**state, "heartbeat_at": int(time.time()) - age}
                    heartbeat_path.write_text(json.dumps(heartbeat), encoding="utf-8")
                    body = self.client.get("/remote/apps").get_data(as_text=True)
                    self.assertIn(f'data-agent-status="{expected}"', body)
                    self.assertNotIn("synthetic-instance", body)


    def test_catalog_remains_available_with_malformed_agent_heartbeat(self) -> None:
        control = self.root / ".simpleoffice-meta"
        control.mkdir(parents=True, exist_ok=True)
        state = {"installed": True, "pid": 12345, "instance_token": "synthetic-instance"}
        (control / "companion-agent.json").write_text(json.dumps(state), encoding="utf-8")
        heartbeat = {**state, "heartbeat_at": float("inf")}
        (control / "companion-agent-heartbeat.json").write_text(json.dumps(heartbeat), encoding="utf-8")
        with patch("app.companion_agent.platform_name", return_value="windows"), patch(
            "app.companion_agent._pid_alive", side_effect=AssertionError("invalid heartbeat must not probe"),
        ):
            response = self.client.get("/remote/apps")
        self.assertEqual(200, response.status_code)
        body = response.get_data(as_text=True)
        self.assertIn('data-agent-status="offline"', body)
        self.assertIn("data-local-clock", body)
        self.assertNotIn("synthetic-instance", body)



if __name__ == "__main__":
    unittest.main()
