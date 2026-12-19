"""Admin and locality contracts for the finance browser setting."""
from __future__ import annotations

import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from werkzeug.security import generate_password_hash

from app import app, db as database
from app.settings_store import SettingsStore


class FinanceAdminSettingsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.config = {
            key: app.config.get(key)
            for key in (
                "DATABASE", "DOCUMENT_ROOT", "SECRET_KEY", "TESTING",
                "TEST_CSRF_PROTECTION",
            )
        }
        app.config.update(
            DATABASE=str(self.root / "auth.sqlite3"),
            DOCUMENT_ROOT=str(self.root),
            SECRET_KEY="finance-admin-settings-test",
            TESTING=True,
            TEST_CSRF_PROTECTION=False,
        )
        with app.app_context():
            database.ensure_auth_database()
            db = database.get_db()
            for username, is_admin in (("finance-admin", 1), ("finance-user", 0)):
                db.execute(
                    "INSERT INTO user(username,password,is_admin,created_at,updated_at) "
                    "VALUES(?,?,?,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                    (username, generate_password_hash(username), is_admin),
                )
            db.commit()

        self.admin = app.test_client()
        self.user = app.test_client()
        self.admin.post(
            "/auth/login",
            data={"username": "finance-admin", "password": "finance-admin"},
        )
        self.user.post(
            "/auth/login",
            data={"username": "finance-user", "password": "finance-user"},
        )
        for client, token in ((self.admin, "a" * 40), (self.user, "u" * 40)):
            with client.session_transaction() as session:
                session["_csrf_token"] = token
        app.config["TEST_CSRF_PROTECTION"] = True

    def tearDown(self):
        app.config.update(self.config)
        self.temp.cleanup()

    def post_setting(
        self, client, value, *, token="a" * 40, remote_addr="127.0.0.1",
        timeout_seconds=None, import_limit_mib=None, staging_ttl_hours=None,
    ):
        data = {"enabled": value}
        if timeout_seconds is not None:
            data["timeout_seconds"] = timeout_seconds
        if import_limit_mib is not None:
            data["import_limit_mib"] = import_limit_mib
        if staging_ttl_hours is not None:
            data["staging_ttl_hours"] = staging_ttl_hours
        return client.post(
            "/documents/business/bookkeeping/finances/settings/bank-browser",
            data=data,
            headers={"X-CSRF-Token": token},
            environ_overrides={"REMOTE_ADDR": remote_addr},
        )

    def test_default_admin_setting_is_audited_and_persists(self):
        store = SettingsStore(self.root)
        self.assertIs(store.settings()["finance"]["bank_browser_enabled"], True)
        self.assertEqual(300, store.settings()["finance"]["bank_browser_timeout_seconds"])
        self.assertEqual(25 * 1024 * 1024, store.settings()["finance"]["statement_import_limit_bytes"])
        self.assertEqual(24 * 60 * 60, store.settings()["finance"]["statement_staging_ttl_seconds"])

        response = self.post_setting(self.admin, "0")

        self.assertEqual(302, response.status_code)
        persisted = SettingsStore(self.root).settings()
        self.assertIs(persisted["finance"]["bank_browser_enabled"], False)
        with app.app_context():
            row = database.get_db().execute(
                "SELECT actor_name, action, target_type, target_id, detail "
                "FROM security_event WHERE action=?",
                ("finance_bank_browser_setting_updated",),
            ).fetchone()
        self.assertEqual("finance-admin", row["actor_name"])
        self.assertEqual("settings", row["target_type"])
        self.assertEqual("finance", row["target_id"])
        self.assertIs(json.loads(row["detail"])["enabled"], False)

    def test_admin_settings_switch_language_without_changing_values_or_rights(self):
        from bs4 import BeautifulSoup

        settings = SettingsStore(self.root).settings()["finance"]
        url = "/documents/business/bookkeeping/finances"
        settings_path = url + "/settings/bank-browser"
        expected = {
            "en": ("Export timeout (seconds)", "Import limit (MiB)", "Preview retention (hours)",
                   "Reset to defaults", "Takes effect on the next export."),
            "de": ("Zeitlimit pro Export (Sekunden)", "Importlimit (MiB)", "Vorschau-Aufbewahrung (Stunden)",
                   "Auf Standardwerte zurücksetzen", "Gilt ab dem nächsten Export."),
        }
        for language, labels in expected.items():
            with self.subTest(language=language):
                with self.admin.session_transaction() as state:
                    state["simpleoffice_language"] = language
                response = self.admin.get(url)
                self.assertEqual(200, response.status_code)
                page = BeautifulSoup(response.data, "html.parser")
                panel = page.select_one("#banking-einstellungen")
                self.assertIsNotNone(panel)
                form = panel.select_one("form")
                self.assertEqual(settings_path, form["action"])
                strings = panel.get_text(" ", strip=True)
                for label in labels:
                    self.assertIn(label, strings)
                self.assertNotIn(expected["de" if language == "en" else "en"][0], strings)
                for name, value, low, high in (
                    ("timeout_seconds", "300", "30", "1800"),
                    ("import_limit_mib", "25", "1", "25"),
                    ("staging_ttl_hours", "24", "1", "168"),
                ):
                    field = form.select_one(f'input[name="{name}"]')
                    self.assertEqual((value, low, high), (field["value"], field["min"], field["max"]))
                self.assertEqual("1", form.select_one("button[name=reset]")["value"])
                self.assertNotIn(b'id="banking-einstellungen"', self.user.get(url).data)
        self.assertEqual(settings, SettingsStore(self.root).settings()["finance"])

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_FINANCE_ADMIN_BROWSER") == "1", "Chromium admin gate")
    def test_mobile_localized_bank_settings_keyboard_flow(self):
        from playwright.sync_api import expect, sync_playwright
        from tests.test_inventory_work_hub_browser import app_origin

        executable = os.environ.get("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH") or None
        with app_origin(drain_requests=True) as origin, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=executable)
            try:
                for language, title, labels in (
                    ("en", "Finance and banking settings", ("Export timeout (seconds)", "Import limit (MiB)",
                                                           "Preview retention (hours)", "Save settings")),
                    ("de", "Einstellungen · Finanzen & Banking", ("Zeitlimit pro Export (Sekunden)", "Importlimit (MiB)",
                                                                 "Vorschau-Aufbewahrung (Stunden)", "Einstellungen speichern")),
                ):
                    with self.subTest(language=language):
                        with self.admin.session_transaction() as state:
                            state["simpleoffice_language"] = language
                        name = app.config.get("SESSION_COOKIE_NAME", "session")
                        cookie = self.admin.get_cookie(name)
                        context = browser.new_context(viewport={"width": 390, "height": 850})
                        try:
                            context.add_cookies([{"name": name, "value": cookie.value, "url": origin}])
                            page = context.new_page()
                            page.goto(origin + "/documents/business/bookkeeping/finances")
                            panel = page.locator("#banking-einstellungen")
                            expect(panel.get_by_text(title, exact=True)).to_be_visible()
                            self.assertLessEqual(panel.evaluate("el => el.scrollWidth"), 390)
                            start = panel.get_by_role("combobox")
                            start.focus()
                            for label in labels[:3]:
                                page.keyboard.press("Tab")
                                if page.locator(".so-field-help:focus").count():
                                    page.keyboard.press("Tab")
                                expect(panel.get_by_role("spinbutton", name=label)).to_be_focused()
                            page.keyboard.press("Tab")
                            expect(panel.get_by_role("button", name=labels[3], exact=True)).to_be_focused()
                        finally:
                            context.close()
            finally:
                browser.close()

    def test_browser_timeout_setting_is_persistent_bounded_and_used_for_export(self):
        updated = self.post_setting(self.admin, "1", timeout_seconds="900")
        self.assertEqual(302, updated.status_code)
        self.assertEqual(
            900,
            SettingsStore(self.root).settings()["finance"]["bank_browser_timeout_seconds"],
        )

        page = self.admin.get("/documents/business/bookkeeping/finances")
        self.assertEqual(200, page.status_code)
        self.assertIn('id="bank-browser-timeout"', page.get_data(as_text=True))
        self.assertIn('value="900"', page.get_data(as_text=True))

        for invalid in ("29", "1801", "1.5", "1e2", "9" * 5000):
            with self.subTest(timeout=invalid):
                self.assertEqual(
                    400,
                    self.post_setting(self.admin, "1", timeout_seconds=invalid).status_code,
                )
        self.assertEqual(
            900,
            SettingsStore(self.root).settings()["finance"]["bank_browser_timeout_seconds"],
        )
        with app.app_context():
            row = database.get_db().execute(
                "SELECT detail FROM security_event WHERE action=?",
                ("finance_bank_browser_setting_updated",),
            ).fetchone()
        self.assertEqual(900, json.loads(row["detail"])["timeout_seconds"])

        with patch("app.finance_web.capture_santander_statement", side_effect=TimeoutError) as capture:
            response = self.admin.post(
                "/documents/business/bookkeeping/finances/bank-browser/santander",
                data={"timeout_seconds": "30"},
                headers={"X-CSRF-Token": "a" * 40},
                environ_overrides={"REMOTE_ADDR": "127.0.0.1"},
            )
        self.assertEqual(302, response.status_code)
        capture.assert_called_once_with(timeout_seconds=900)

    def test_import_limit_and_staging_ttl_are_persisted_enforced_and_bounded(self):
        response = self.post_setting(
            self.admin,
            "1",
            timeout_seconds="900",
            import_limit_mib="3",
            staging_ttl_hours="48",
        )
        self.assertEqual(302, response.status_code)
        persisted = SettingsStore(self.root).settings()["finance"]
        self.assertEqual(3 * 1024 * 1024, persisted["statement_import_limit_bytes"])
        self.assertEqual(48 * 60 * 60, persisted["statement_staging_ttl_seconds"])
        with app.app_context():
            audit_row = database.get_db().execute(
                "SELECT detail FROM security_event WHERE action=?",
                ("finance_bank_browser_setting_updated",),
            ).fetchone()
        audit_detail = json.loads(audit_row["detail"])
        self.assertEqual(3 * 1024 * 1024, audit_detail["import_limit_bytes"])
        self.assertEqual(48 * 60 * 60, audit_detail["staging_ttl_seconds"])

        page = self.admin.get("/documents/business/bookkeeping/finances")
        body = page.get_data(as_text=True)
        self.assertIn('value="3" min="1" max="25"', body)
        self.assertIn('value="48" min="1" max="168"', body)
        self.assertIn('name="reset" value="1"', body)
        self.assertIn('name="reset" value="1"', body)

        invalid_updates = (
            {"import_limit_mib": "0"},
            {"import_limit_mib": "26"},
            {"import_limit_mib": "9" * 5000},
            {"staging_ttl_hours": "0"},
            {"staging_ttl_hours": "169"},
            {"staging_ttl_hours": "1.5"},
        )
        for values in invalid_updates:
            with self.subTest(values=values):
                self.assertEqual(
                    400,
                    self.post_setting(self.admin, "1", timeout_seconds="900", **values).status_code,
                )

        from app.finance_web import _read_stage, _stage_dir, _stage_upload

        with app.app_context():
            with self.assertRaisesRegex(ValueError, "3 MiB"):
                _stage_upload(b"x" * (3 * 1024 * 1024 + 1), "finance-admin")
            token = _stage_upload(b"statement", "finance-admin")
            stage_path = _stage_dir("finance-admin") / f"{token}.bin"
            expired_at = time.time() - persisted["statement_staging_ttl_seconds"] - 1
            os.utime(stage_path, (expired_at, expired_at))
            with self.assertRaisesRegex(ValueError, "abgelaufen"):
                _read_stage(token, "finance-admin")
            self.assertFalse(stage_path.exists())

        reset = self.admin.post(
            "/documents/business/bookkeeping/finances/settings/bank-browser",
            data={"reset": "1"},
            headers={"X-CSRF-Token": "a" * 40},
        )
        self.assertEqual(302, reset.status_code)
        defaults = SettingsStore(self.root).settings()["finance"]
        self.assertEqual(300, defaults["bank_browser_timeout_seconds"])
        self.assertEqual(25 * 1024 * 1024, defaults["statement_import_limit_bytes"])
        self.assertEqual(24 * 60 * 60, defaults["statement_staging_ttl_seconds"])
        reset_page = self.admin.get("/documents/business/bookkeeping/finances")
        reset_body = reset_page.get_data(as_text=True)
        self.assertIn('value="300" min="30" max="1800"', reset_body)
        self.assertIn('value="25" min="1" max="25"', reset_body)
        self.assertIn('value="24" min="1" max="168"', reset_body)

    def test_statement_upload_limit_message_uses_configured_limit_and_language(self):
        self.post_setting(
            self.admin, "1", timeout_seconds="900", import_limit_mib="3",
        )
        response = self.admin.post(
            "/documents/business/bookkeeping/finances/statements/preview",
            data={"statement": (io.BytesIO(b"x" * (3 * 1024 * 1024 + 1)), "large.csv")},
            headers={"X-CSRF-Token": "a" * 40},
            environ_overrides={"REMOTE_ADDR": "127.0.0.1"},
        )
        self.assertEqual(302, response.status_code)
        with self.admin.session_transaction() as session:
            messages = [message for _category, message in session.get("_flashes", [])]
        self.assertIn("Bank statement is larger than 3 MiB.", messages)

    def test_non_admin_missing_csrf_and_invalid_values_are_rejected(self):
        self.assertEqual(403, self.post_setting(self.user, "0", token="u" * 40).status_code)
        self.assertEqual(403, self.admin.post(
            "/documents/business/bookkeeping/finances/settings/bank-browser",
            data={"enabled": "0"},
        ).status_code)
        self.assertEqual(400, self.post_setting(self.admin, "true").status_code)
        self.assertIs(
            SettingsStore(self.root).settings()["finance"]["bank_browser_enabled"],
            True,
        )

    def test_bank_browser_is_available_only_to_loopback_clients(self):
        from app.finance_web import _local_bank_browser_enabled

        with app.test_request_context(
            "/finances", environ_overrides={"REMOTE_ADDR": "127.0.0.1"},
        ):
            self.assertTrue(_local_bank_browser_enabled())
        with app.test_request_context(
            "/finances", environ_overrides={"REMOTE_ADDR": "192.0.2.10"},
        ):
            self.assertFalse(_local_bank_browser_enabled())
        with app.test_request_context(
            "/finances",
            base_url="https://office.example",
            environ_overrides={"REMOTE_ADDR": "127.0.0.1"},
        ):
            self.assertFalse(_local_bank_browser_enabled())

        with patch("app.finance_web.capture_santander_statement") as capture:
            response = self.admin.post(
                "/documents/business/bookkeeping/finances/bank-browser/santander",
                headers={"X-CSRF-Token": "a" * 40},
                environ_overrides={"REMOTE_ADDR": "192.0.2.10"},
            )
        self.assertEqual(403, response.status_code)
        capture.assert_not_called()

    def test_non_admin_cannot_start_local_bank_browser(self):
        with patch("app.finance_web.capture_santander_statement") as capture:
            response = self.user.post(
                "/documents/business/bookkeeping/finances/bank-browser/santander",
                headers={"X-CSRF-Token": "u" * 40},
                environ_overrides={"REMOTE_ADDR": "127.0.0.1"},
            )
        self.assertEqual(403, response.status_code)
        capture.assert_not_called()

    def test_invalid_browser_export_is_not_staged(self):
        from app.finance_browser_download import CapturedStatement

        with (
            patch("app.finance_web.capture_santander_statement", return_value=CapturedStatement(
                "invalid.csv", b"not a valid bank statement",
            )),
            patch("app.finance_web.FinanceStatementImporter.preview", side_effect=ValueError(
                "invalid statement",
            )),
            patch("app.finance_web._stage_upload") as stage,
        ):
            response = self.admin.post(
                "/documents/business/bookkeeping/finances/bank-browser/santander",
                headers={"X-CSRF-Token": "a" * 40},
                environ_overrides={"REMOTE_ADDR": "127.0.0.1"},
            )
        self.assertEqual(302, response.status_code)
        stage.assert_not_called()

    def test_settings_store_rejects_non_boolean_finance_values(self):
        with self.assertRaisesRegex(ValueError, "bank browser setting"):
            SettingsStore(self.root).save(
                {"finance": {"bank_browser_enabled": "0"}}, "finance-admin",
            )
        with self.assertRaisesRegex(ValueError, "bank browser timeout"):
            SettingsStore(self.root).save(
                {"finance": {"bank_browser_timeout_seconds": True}}, "finance-admin",
            )
        with self.assertRaisesRegex(ValueError, "finance import limit"):
            SettingsStore(self.root).save(
                {"finance": {"statement_import_limit_bytes": 26 * 1024 * 1024}}, "finance-admin",
            )
        with self.assertRaisesRegex(ValueError, "finance staging TTL"):
            SettingsStore(self.root).save(
                {"finance": {"statement_staging_ttl_seconds": 59}}, "finance-admin",
            )

    def test_finance_partial_save_preserves_browser_and_fints_settings(self):
        store = SettingsStore(self.root)
        store.save({"finance": {
            "fints_product_id": "jury-demo-product",
            "bank_browser_timeout_seconds": 900,
        }}, "finance-admin")
        self.assertEqual(
            "jury-demo-product", store.settings()["finance"]["fints_product_id"],
        )
        store.save({"finance": {"bank_browser_enabled": False}}, "finance-admin")
        values = store.settings()["finance"]
        self.assertFalse(values["bank_browser_enabled"])
        self.assertEqual("jury-demo-product", values["fints_product_id"])
        self.assertEqual(900, values["bank_browser_timeout_seconds"])

    def test_invalid_persisted_finance_field_does_not_reset_valid_values(self):
        store = SettingsStore(self.root)
        store.path.parent.mkdir(parents=True, exist_ok=True)
        store.path.write_text(json.dumps({"finance": {
            "bank_browser_enabled": False,
            "bank_browser_timeout_seconds": 900,
            "statement_import_limit_bytes": 0,
            "statement_staging_ttl_seconds": 7200,
            "fints_product_id": "existing-product",
        }}), encoding="utf-8")
        values = store.settings()["finance"]
        self.assertFalse(values["bank_browser_enabled"])
        self.assertEqual(900, values["bank_browser_timeout_seconds"])
        self.assertEqual(25 * 1024 * 1024, values["statement_import_limit_bytes"])
        self.assertEqual(7200, values["statement_staging_ttl_seconds"])
        self.assertEqual("existing-product", values["fints_product_id"])

        store.save({"finance": {"fints_product_id": "updated-product"}}, "finance-admin")
        values = store.settings()["finance"]
        self.assertEqual(900, values["bank_browser_timeout_seconds"])
        self.assertEqual(7200, values["statement_staging_ttl_seconds"])
        self.assertEqual("updated-product", values["fints_product_id"])

    def test_legacy_database_setting_is_migrated_without_losing_its_value(self):
        store = SettingsStore(self.root)
        store.path.parent.mkdir(parents=True, exist_ok=True)
        store.path.write_text(
            json.dumps({"finance": {
                "bank_browser_timeout_seconds": 900,
                "statement_import_limit_bytes": 3 * 1024 * 1024,
                "statement_staging_ttl_seconds": 48 * 60 * 60,
            }}),
            encoding="utf-8",
        )
        with app.app_context():
            db = database.get_db()
            db.execute(
                "CREATE TABLE finance_ui_settings (name TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            db.execute(
                "INSERT INTO finance_ui_settings(name,value) VALUES(?,?)",
                ("bank_browser_enabled", "0"),
            )
            db.commit()

        from app.finance_web import _bank_browser_setting

        with app.test_request_context("/finances"):
            self.assertFalse(_bank_browser_setting())
        self.assertIs(
            SettingsStore(self.root).settings()["finance"]["bank_browser_enabled"],
            False,
        )
        migrated = SettingsStore(self.root).settings()["finance"]
        self.assertEqual(900, migrated["bank_browser_timeout_seconds"])
        self.assertEqual(3 * 1024 * 1024, migrated["statement_import_limit_bytes"])
        self.assertEqual(48 * 60 * 60, migrated["statement_staging_ttl_seconds"])


if __name__ == "__main__":
    unittest.main()
