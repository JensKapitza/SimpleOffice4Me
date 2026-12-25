import logging
import os
import shutil
import subprocess
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from bs4 import BeautifulSoup
from pypdf import PdfReader
from werkzeug.security import generate_password_hash

from app import app
from app import admin_lists
from app import app_config_store
from app import db as database
from app.settings_store import SettingsStore
from app.applogging import SecretRedactionFilter, redact
from app.printershare_store import PrinterDiscoveryResult, PrinterShareStore


class AdminSecurityTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js required for frontend regression tests")
    def test_osm_region_frontend(self):
        script = Path(__file__).with_name("osm_region_frontend.test.cjs")
        result = subprocess.run(
            [shutil.which("node"), "--test", str(script)],
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.saved = {key: app.config.get(key) for key in ("DATABASE", "DOCUMENT_ROOT", "TESTING", "PROPAGATE_EXCEPTIONS")}
        app.config.update(
            TESTING=True, DATABASE=str(Path(self.temp.name) / "auth.sqlite"),
            DOCUMENT_ROOT=str(Path(self.temp.name) / "documents"),
        )
        store_patcher = patch.object(
            app_config_store, "settings_path",
            return_value=Path(self.temp.name) / "app-config.json",
        )
        store_patcher.start()
        self.addCleanup(store_patcher.stop)
        with app.app_context():
            database.ensure_auth_database()
            db = database.get_db()
            db.execute(
                "INSERT INTO user(username,password,is_admin,created_at,updated_at) VALUES (?,?,1,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                ("owner", generate_password_hash("owner-password")),
            )
            db.execute(
                "INSERT INTO user(username,password,is_admin,created_at,updated_at) VALUES (?,?,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                ("worker", generate_password_hash("worker-password")),
            )
            db.commit()
            self.worker_id = db.execute("SELECT id FROM user WHERE username='worker'").fetchone()[0]
        self.admin = app.test_client()
        self.worker = app.test_client()
        self.admin.post("/auth/login", data={"username": "owner", "password": "owner-password"})
        self.worker.post("/auth/login", data={"username": "worker", "password": "worker-password"})
        # Suite asserts German page content: pin both sessions to German
        # (app default for new sessions is English).
        for client in (self.admin, self.worker):
            with client.session_transaction() as session:
                session["simpleoffice_language"] = "de"

    def tearDown(self):
        app.config.update(self.saved)
        self.temp.cleanup()

    def update_worker(self, **overrides):
        data = {"feature_" + key: "1" for key in ("documents", "calendar", "contacts", "mail", "webdav", "sync", "projects", "datalogger")}
        data.update(overrides)
        return self.admin.post(f"/admin/users/{self.worker_id}", data=data)

    def test_administrator_can_disable_account_and_invalidate_session(self):
        response = self.update_worker(is_disabled="1")
        self.assertEqual(302, response.status_code)
        denied = self.worker.get("/documents/")
        self.assertEqual(302, denied.status_code)
        self.assertIn("/auth/login", denied.headers["Location"])
        # The denied request invalidates the worker session (including the
        # language pin from setUp): pin German again before the login attempt.
        with self.worker.session_transaction() as session:
            session["simpleoffice_language"] = "de"
        login = self.worker.post("/auth/login", data={"username": "worker", "password": "worker-password"})
        self.assertIn("gesperrt", login.get_data(as_text=True))

    def test_feature_denial_returns_403_but_admin_always_has_access(self):
        self.update_worker(feature_documents=None)
        self.worker.post("/auth/login", data={"username": "worker", "password": "worker-password"})
        self.assertEqual(403, self.worker.get("/documents/").status_code)
        self.assertEqual(200, self.admin.get("/documents/").status_code)

    def test_communication_navigation_is_hidden_without_communication_features(self):
        self.update_worker(feature_mail=None, feature_calendar=None, feature_contacts=None)
        self.worker.post("/auth/login", data={"username": "worker", "password": "worker-password"})
        body = self.worker.get("/documents/").get_data(as_text=True)
        self.assertNotIn('id="nav-communication"', body)
        self.assertNotIn('href="/documents/mail/reader"', body)
        self.assertNotIn('href="/documents/calendar"', body)
        self.assertNotIn('href="/documents/contacts"', body)

        self.update_worker(feature_mail="1")
        self.worker.post("/auth/login", data={"username": "worker", "password": "worker-password"})
        body = self.worker.get("/documents/").get_data(as_text=True)
        self.assertIn('id="nav-communication"', body)
        self.assertIn('href="/documents/mail/reader"', body)

    def test_projects_feature_gates_task_blueprint_and_navigation(self):
        self.update_worker()
        self.worker.post("/auth/login", data={"username": "worker", "password": "worker-password"})
        self.assertEqual(200, self.worker.get("/tasks/").status_code)
        self.assertEqual(
            302,
            self.worker.post("/tasks/", data={"title": "Erlaubte Aufgabe"}).status_code,
        )

        self.update_worker(feature_projects=None)
        self.worker.post("/auth/login", data={"username": "worker", "password": "worker-password"})
        self.assertEqual(403, self.worker.get("/tasks/").status_code)
        blocked_mutations = (
            ("/tasks/", {"title": "Gesperrte Aufgabe"}),
            ("/tasks/missing/move", {"status": "completed"}),
            ("/tasks/missing/subtasks", {"title": "Gesperrte Unteraufgabe"}),
            ("/tasks/missing/complete-occurrence", {}),
            ("/tasks/missing/update", {"title": "Gesperrte Änderung"}),
        )
        for path, data in blocked_mutations:
            with self.subTest(path=path):
                self.assertEqual(403, self.worker.post(path, data=data).status_code)
        navigation = self.worker.get("/documents/")
        self.assertEqual(200, navigation.status_code)
        self.assertNotIn('href="/tasks/"', navigation.get_data(as_text=True))

        with app.app_context():
            db = database.get_db()
            owner_id = db.execute(
                "SELECT id FROM user WHERE username='owner'"
            ).fetchone()[0]
            db.execute(
                """INSERT INTO user_permission(user_id, feature, enabled, updated_at)
                   VALUES (?, 'projects', 0, CURRENT_TIMESTAMP)
                   ON CONFLICT(user_id, feature)
                   DO UPDATE SET enabled=0, updated_at=CURRENT_TIMESTAMP""",
                (owner_id,),
            )
            db.commit()
        self.assertEqual(200, self.admin.get("/tasks/").status_code)
        self.assertIn('href="/tasks/"', self.admin.get("/documents/").get_data(as_text=True))

    def test_user_admin_filters_explains_and_updates_profile_without_session_reset(self):
        page = self.admin.get("/admin/users?q=worker&status=active")
        body = page.get_data(as_text=True)
        self.assertEqual(200, page.status_code)
        self.assertIn("So funktioniert die Rechteverwaltung", body)
        self.assertIn("Erlaubte Anwendungsbereiche", body)
        self.assertIn("worker", body)
        with app.app_context():
            before = database.get_db().execute("SELECT auth_version FROM user WHERE id=?", (self.worker_id,)).fetchone()[0]
        response = self.update_worker(display_name="Fachkraft", email="worker@example.test")
        self.assertEqual(302, response.status_code)
        with app.app_context():
            row = database.get_db().execute("SELECT display_name,email,auth_version FROM user WHERE id=?", (self.worker_id,)).fetchone()
        self.assertEqual("Fachkraft", row["display_name"])
        self.assertEqual("worker@example.test", row["email"])
        self.assertEqual(before, row["auth_version"])

    def test_non_admin_cannot_read_administration(self):
        self.assertEqual(403, self.worker.get("/admin/users").status_code)
        self.assertEqual(403, self.worker.get("/admin/logs").status_code)
        self.assertEqual(403, self.worker.get("/admin/osm-addresses").status_code)
        self.assertEqual(403, self.worker.get("/admin/inventory").status_code)

    def test_runtime_inventory_is_admin_only_and_refreshable(self):
        sample = {
            "collected_at": "2026-08-29T14:00:00Z",
            "system": {"python": "3.14.0", "python_implementation": "CPython", "os": "Linux", "process_id": 123, "machine": "x86_64"},
            "application": {"version": "0.1.0", "sqlite": "3.50", "wsgi": "Waitress", "environment": "production", "document_root": "/srv/documents", "database": "/srv/app.sqlite", "upload_limit_mib": 512, "mcp_enabled": True, "webdav_clamav": True},
            "modules": [{"name": "documents", "url_prefix": "–", "routes": 20}],
            "packages": [{"name": "Flask", "version": "3.1.3", "status": "available"}],
            "tools": [
                {"label_de": "Ghostscript / PDF-A", "label_en": "Ghostscript / PDF-A", "command": "gs", "status": "available", "version": "10.05"},
                {"label_de": "FFprobe", "label_en": "FFprobe", "command": "ffprobe", "status": "error", "version": ""},
                {"label_de": "FFplay", "label_en": "FFplay", "command": "ffplay", "status": "not_required", "version": ""},
            ],
            "host_management": {
                "platform": {"kind": "unknown", "system": "Linux", "release": "test", "machine": "x86_64"},
                "document_usage_display": {"used": "1 GiB", "total": "2 GiB", "free": "1 GiB"},
                "document_usage": {"used_percent": 50},
                "health_checks": [],
                "blocks": [],
                "network": {"devices": []},
                "cockpit_parity": [],
                "qnap_parity": [],
            },
        }
        with patch("app.admin.runtime_inventory", return_value=sample):
            page = self.admin.get("/admin/inventory")
        body = page.get_data(as_text=True)
        self.assertEqual(200, page.status_code)
        self.assertIn("System- und Laufzeitinventar", body)
        self.assertIn("Ghostscript / PDF-A", body)
        self.assertIn("3.1.3", body)
        self.assertIn("Host- und Speicherverwaltung", body)
        page = BeautifulSoup(body, "html.parser")
        tools = {row.find("td").get_text(strip=True): row
                 for row in page.select("tr") if row.find("td")}
        self.assertIn("Versionsprüfung bestanden", tools["Ghostscript / PDF-A"].get_text(" ", strip=True))
        self.assertIn("Versionsprüfung fehlgeschlagen", tools["FFprobe"].get_text(" ", strip=True))
        self.assertEqual("–", tools["FFprobe"].select("td")[-1].get_text(strip=True))
        self.assertIn("nicht benötigt", tools["FFplay"].get_text(" ", strip=True))
        self.assertIn("Eine Versionsprüfung ist keine Funktionsprüfung", body)
        with patch("app.admin.clear_runtime_inventory") as clear:
            refreshed = self.admin.post("/admin/inventory/refresh")
            self.assertEqual(302, refreshed.status_code)
        clear.assert_called_once_with()

    def test_osm_index_service_is_managed_only_in_administration(self):
        page = self.admin.get("/admin/osm-addresses")
        body = page.get_data(as_text=True)
        self.assertEqual(200, page.status_code)
        self.assertIn("Lokaler OpenStreetMap-Adressindex", body)
        self.assertIn("/admin/osm-addresses/build", body)
        self.assertIn("Indexinhalt prüfen", body)
        self.assertEqual(404, self.admin.get("/documents/contacts/osm-index/region-info.json").status_code)
        self.assertEqual(404, self.admin.post("/documents/contacts/osm-index/build").status_code)

        with patch("app.admin.LocalAddressIndex.downloaded_source", return_value=Path(self.temp.name) / "germany.osm.pbf"), \
             patch("app.admin.start_osm_index_worker") as start:
            response = self.admin.post("/admin/osm-addresses/build", data={"action": "reindex"})
        self.assertEqual(302, response.status_code)
        self.assertIn("/admin/osm-addresses", response.headers["Location"])
        start.assert_called_once_with(app.config["DOCUMENT_ROOT"], force=True)

        with patch("app.admin.LocalAddressIndex.downloaded_source", return_value=Path(self.temp.name) / "germany.osm.pbf"), \
             patch("app.admin.start_osm_index_worker") as start:
            response = self.admin.post(
                "/admin/osm-addresses/build",
                data={"action": "reindex_city", "city": "Duisburg"},
            )
        self.assertEqual(302, response.status_code)
        start.assert_called_once_with(app.config["DOCUMENT_ROOT"], force=True, city="Duisburg")

        with patch("app.admin.start_osm_download_worker") as download:
            response = self.admin.post(
                "/admin/osm-addresses/build",
                data={"action": "download", "region": "germany"},
            )
        self.assertEqual(302, response.status_code)
        download.assert_called_once_with(app.config["DOCUMENT_ROOT"], "germany")

        with patch("app.admin.start_osm_download_worker") as download, \
             patch("app.admin.start_osm_index_worker") as reindex:
            response = self.admin.post(
                "/admin/osm-addresses/build",
                data={"action": "erase", "region": "germany"},
            )
        self.assertEqual(302, response.status_code)
        download.assert_not_called()
        reindex.assert_not_called()

        status = self.admin.get("/admin/osm-addresses/status.json")
        self.assertEqual(200, status.status_code)
        self.assertIn("database_path", status.get_json())
        report = self.admin.post("/admin/osm-addresses/check")
        self.assertEqual(200, report.status_code)
        self.assertIn("osm-diagnostic-report", report.get_data(as_text=True))
        self.assertEqual(403, self.worker.post("/admin/osm-addresses/check").status_code)

    def test_osm_initial_progress_preserves_unknown_and_known_zero(self):
        for downloaded, value, label in ((None, None, "Fortschritt unbekannt"), (0, "0.0", "0.0%")):
            with self.subTest(downloaded=downloaded), patch("app.admin.LocalAddressIndex.status", return_value={
                "state": "retrying", "expected_bytes": 1000, "expected_size": "1000 B",
                "downloaded_bytes": downloaded,
            }):
                response = self.admin.get("/admin/osm-addresses")
                self.assertEqual(200, response.status_code)
                page = BeautifulSoup(response.data, "html.parser")
                bar = page.select_one("#osm-progress-bar")
                self.assertIsNotNone(bar)
                self.assertEqual(value, bar.get("value"))
                self.assertEqual(label, page.select_one("#osm-progress-label").get_text(strip=True))

    def test_osm_diagnostics_available_when_no_index_is_ready(self):
        from app.osm_address import LocalAddressIndex

        index = LocalAddressIndex(app.config["DOCUMENT_ROOT"])
        self.assertFalse(index.db_path.exists())
        page = self.admin.get("/admin/osm-addresses")
        self.assertEqual(200, page.status_code)
        self.assertRegex(page.get_data(as_text=True),
                         r'<button type="submit" class="btn btn-outline-primary">Indexinhalt prüfen</button>')
        report = self.admin.post("/admin/osm-addresses/check")
        self.assertEqual(200, report.status_code)
        self.assertIn("Es gibt noch keinen veröffentlichten Adressindex.", report.get_data(as_text=True))
        self.assertFalse(index.db_path.exists())

    def test_clamav_server_actions_require_explicit_security_admin_allowlist(self):
        # Application administrator alone is deliberately insufficient. Server
        # actions are a separate privilege configured through the security-admin
        # allowlist and enforced both in the UI and on POST endpoints.
        admin_lists.save({"security_admins": ""})
        with patch.dict(os.environ, {}, clear=False):
            page = self.admin.get("/documents/security")
            body = page.get_data(as_text=True)
            self.assertEqual(200, page.status_code)
            self.assertNotIn("Verwaltete Dateien jetzt scannen", body)
            self.assertIn("ausschließlich für konfigurierte Sicherheitsadministratoren", body)
            self.assertEqual(403, self.admin.post("/documents/security/scan-now").status_code)

            worker_page = self.worker.get("/documents/security")
            self.assertEqual(200, worker_page.status_code)
            self.assertNotIn("Verwaltete Dateien jetzt scannen", worker_page.get_data(as_text=True))
            self.assertEqual(403, self.worker.post("/documents/security/scan-now").status_code)

        admin_lists.save({"security_admins": "owner"})
        SettingsStore(app.config["DOCUMENT_ROOT"]).save(
            {"integrations": {"scanner_choice": "clamav"}}, "admin-security-test",
        )
        with patch("app.documents.AttachmentSecurity.scan_documents", return_value={
                 "clean": 0, "infected": 0, "errors": 0, "skipped": 0,
             }), \
             patch("app.attachment_security.ClamAV.status",
                   return_value={"state": "available", "engine": "clamscan", "version": "x"}):
            page = self.admin.get("/documents/security")
            body = page.get_data(as_text=True)
            self.assertEqual(200, page.status_code)
            self.assertIn("Verwaltete Dateien jetzt scannen", body)
            self.assertNotIn("ausschließlich für konfigurierte Sicherheitsadministratoren", body)
            self.assertEqual(302, self.admin.post("/documents/security/scan-now").status_code)

        admin_lists.save({"security_admins": "owner"})
        SettingsStore(app.config["DOCUMENT_ROOT"]).save(
            {"integrations": {"scanner_choice": "clamav"}}, "admin-security-test",
        )
        with patch("app.attachment_security.ClamAV.status",
                   return_value={"state": "unavailable", "engine": "", "version": "missing"}):
            page = self.admin.get("/documents/security")
            self.assertEqual(200, page.status_code)
            self.assertNotIn("Verwaltete Dateien jetzt scannen", page.get_data(as_text=True))

    def test_multiple_administrators_are_supported(self):
        self.update_worker(is_admin="1")
        with app.app_context():
            row = database.get_db().execute("SELECT is_admin FROM user WHERE id = ?", (self.worker_id,)).fetchone()
        self.assertEqual(1, row["is_admin"])
        self.worker.post("/auth/login", data={"username": "worker", "password": "worker-password"})
        self.assertEqual(200, self.worker.get("/admin/users").status_code)

    def test_printer_management_is_admin_only_and_forced_choice_applies_to_print_api(self):
        standard = {
            "printer_id": "a" * 24, "name": "Standard", "driver": "Test",
            "port": "TEST:", "is_default": True, "kind": "normal", "backend": "test",
        }
        other = {**standard, "printer_id": "b" * 24, "name": "Other", "is_default": False}
        with patch(
            "app.printershare_store.discover_printer_inventory",
            return_value=PrinterDiscoveryResult([standard, other]),
        ):
            self.assertEqual(403, self.worker.get("/admin/settings/printers").status_code)
            self.assertEqual(403, self.worker.get("/library/printer/discover").status_code)
            self.assertEqual(
                403,
                self.worker.post("/library/printer/settings", data={"uri": "tcp://192.168.1.50:9100"}).status_code,
            )
            page = self.admin.get("/admin/settings/printers")
            self.assertEqual(200, page.status_code)
            self.assertIn("Benutzerzuweisungen".encode("utf-8"), page.data)
            saved = self.admin.post("/admin/settings/printers/worker", data={
                "standard_mode": "forced",
                "standard_printer_id": standard["printer_id"],
                "label_mode": "none",
                "label_printer_id": "",
            })
            self.assertEqual(302, saved.status_code)
            store = PrinterShareStore(app.config["DOCUMENT_ROOT"], app.config["SECRET_KEY"])
            self.assertEqual(
                standard["printer_id"],
                store.resolve_user_printer("worker", "standard")["printer_id"],
            )
            preference_change = self.worker.post("/printershare/preferences", data={
                "standard_printer_id": other["printer_id"],
                "label_printer_id": "",
            })
            self.assertEqual(302, preference_change.status_code)
            self.assertEqual(
                standard["printer_id"],
                store.resolve_user_printer("worker", "standard")["printer_id"],
            )
            with self.worker.session_transaction() as state:
                csrf_token = state.get("_csrf_token", "")
            with patch("app.printershare_store.discover_printer_inventory", return_value=PrinterDiscoveryResult([standard, other])), \
                 patch("app.printershare_store.spool_payload") as spool:
                response = self.worker.post(
                    "/printershare/jobs",
                    data=b"sample print payload",
                    content_type="application/pdf",
                    headers={
                        "X-CSRF-Token": csrf_token,
                        "X-SimpleOffice-Printer": other["printer_id"],
                        "X-SimpleOffice-Printer-Role": "standard",
                    },
                )
            self.assertEqual(400, response.status_code)
            spool.assert_not_called()

    def test_printer_page_lists_enabled_and_disabled_cups_queues(self):
        enabled = {
            "printer_id": "c" * 24, "name": "Office_CUPS", "driver": "CUPS",
            "port": "", "is_default": True, "is_enabled": True,
            "kind": "normal", "backend": "cups",
        }
        disabled = {
            "printer_id": "d" * 24, "name": "Label_CUPS", "driver": "CUPS",
            "port": "", "is_default": False, "is_enabled": False,
            "kind": "label", "backend": "cups",
        }
        with patch(
            "app.printershare_store.discover_printer_inventory",
            return_value=PrinterDiscoveryResult([enabled, disabled]),
        ):
            body = self.admin.get("/admin/settings/printers").get_data(as_text=True)

        self.assertIn("Office_CUPS", body)
        self.assertIn("Label_CUPS", body)
        self.assertIn("CUPS-Warteschlange deaktiviert", body)

    def test_printer_page_shows_cups_access_issue_without_raw_details(self):
        with patch(
            "app.printershare_store.discover_printer_inventory",
            return_value=PrinterDiscoveryResult([], "access_denied"),
        ):
            body = self.admin.get("/admin/settings/printers").get_data(as_text=True)

        self.assertIn("Der Zugriff auf CUPS wurde verweigert", body)
        self.assertNotIn("/run/cups/cups.sock", body)

    def test_printer_device_failure_does_not_reflect_os_secrets(self):
        secret = "smb://admin:secret-password@printer/share"
        with patch("app.printershare_store.PrinterShareStore.set_printer", side_effect=OSError(secret)):
            response = self.admin.post(
                "/admin/settings/printers/devices/" + "a" * 24,
                data={"kind": "normal", "label": "Office"},
                follow_redirects=True,
            )
        self.assertEqual(200, response.status_code)
        self.assertNotIn(secret, response.get_data(as_text=True))
        self.assertIn("Druckerprofil konnte nicht gespeichert werden", response.get_data(as_text=True))

    def test_printershare_failure_paths_hide_sensitive_exception_messages(self):
        secret = "smb://admin:secret-password@printer/share"
        cases = (
            ("/printershare/jobs/job-1/retry", "retry", "Druckauftrag konnte nicht erneut"),
            ("/printershare/jobs/job-1/delete-copy", "delete_retained", "Druckdatei konnte nicht gelöscht"),
        )
        for endpoint, method, expected in cases:
            with self.subTest(endpoint=endpoint):
                with patch.object(PrinterShareStore, method, side_effect=ValueError(secret)):
                    response = self.admin.post(endpoint, follow_redirects=True)
                body = response.get_data(as_text=True)
                self.assertEqual(200, response.status_code)
                self.assertNotIn(secret, body)
                self.assertIn(expected, body)

        with patch.object(PrinterShareStore, "update_settings", side_effect=ValueError(secret)):
            response = self.admin.post("/printershare/admin/settings", data={
                "ttl_hours": "24", "max_job_mib": "64",
            }, follow_redirects=True)
        self.assertEqual(200, response.status_code)
        self.assertNotIn(secret, response.get_data(as_text=True))
        self.assertIn("PrinterShare-Einstellungen konnten nicht gespeichert werden", response.get_data(as_text=True))

    def test_printer_test_failure_hides_sensitive_validation_error(self):
        secret = "ipp://admin:secret-password@printer.example/queue"
        printer = {
            "printer_id": "e" * 24, "name": "Office", "driver": "Test",
            "port": "TEST:", "is_default": True, "kind": "normal", "backend": "cups",
            "label": "Office Printer", "federation_shared": False,
        }
        with patch("app.printershare_store.discover_printer_inventory", return_value=PrinterDiscoveryResult([printer])), \
             patch("app.printershare.spool_payload", side_effect=ValueError(secret)):
            response = self.admin.post(
                f"/printershare/admin/printers/{printer['printer_id']}/test",
                follow_redirects=True,
            )
        self.assertEqual(200, response.status_code)
        self.assertNotIn(secret, response.get_data(as_text=True))
        self.assertIn("Testauftrag konnte nicht an das Drucksystem übergeben werden", response.get_data(as_text=True))

    def test_brother_printer_uri_rejects_credentials_and_is_not_reflected(self):
        response = self.admin.post(
            "/admin/settings/printers/brother",
            data={
                "uri": "tcp://operator:secret@192.168.1.50:9100",
                "model": "QL-820NWB", "label": "62", "font_name": "DejaVuSans",
                "font_size": "56", "color": "black", "align": "center",
            },
            follow_redirects=True,
        )

        self.assertEqual(200, response.status_code)
        self.assertIn("Zugangsdaten".encode("utf-8"), response.data)
        self.assertNotIn(b"secret", response.data)

    def test_printer_policy_validation_error_hides_sensitive_details(self):
        secret = "ipp://operator:synthetic-credential@printer.example/queue"
        with patch.object(
            PrinterShareStore, "set_user_printer_policies", side_effect=ValueError(secret),
        ):
            response = self.admin.post(
                "/admin/settings/printers/owner",
                data={"standard_mode": "none", "label_mode": "none"},
                follow_redirects=True,
            )
        self.assertEqual(200, response.status_code)
        self.assertNotIn(secret, response.get_data(as_text=True))
        self.assertIn("Druckerrichtlinie konnte nicht gespeichert werden", response.get_data(as_text=True))

    def test_brother_profile_save_error_hides_transport_credentials(self):
        secret = "printer transport error: internal connection details"
        with patch.object(PrinterShareStore, "set_brother_profile", side_effect=OSError(secret)):
            response = self.admin.post(
                "/admin/settings/printers/brother",
                data={
                    "uri": "tcp://192.168.1.50:9100",
                    "model": "QL-820NWB", "label": "62",
                    "font_name": "DejaVuSans", "font_size": "56",
                    "color": "black", "align": "center",
                },
                follow_redirects=True,
            )
        self.assertEqual(200, response.status_code)
        self.assertNotIn(secret, response.get_data(as_text=True))
        self.assertNotIn("internal connection details", response.get_data(as_text=True))
        self.assertIn("Brother-Drucker konnte nicht gespeichert werden", response.get_data(as_text=True))

    def test_printer_test_page_is_admin_only_and_spools_ephemerally(self):
        printer = {
            "printer_id": "c" * 24, "name": "Office", "driver": "Test",
            "port": "TEST:", "is_default": True, "kind": "normal", "backend": "cups",
            "label": "Office Printer", "federation_shared": False,
        }
        target = f"/printershare/admin/printers/{printer['printer_id']}/test"
        with patch("app.printershare_store.discover_printer_inventory", return_value=PrinterDiscoveryResult([printer])):
            self.assertEqual(403, self.worker.post(target).status_code)
            with patch("app.printershare.spool_payload") as spool:
                response = self.admin.post(target)

        self.assertEqual(302, response.status_code)
        spool.assert_called_once()
        self.assertEqual(printer["printer_id"], spool.call_args.args[0]["printer_id"])
        self.assertEqual("application/pdf", spool.call_args.kwargs["content_type"])
        self.assertEqual("simpleoffice-druckertest.pdf", spool.call_args.kwargs["filename"])
        page = PdfReader(BytesIO(spool.call_args.args[1])).pages[0]
        self.assertIn("SimpleOffice4Me Druckertest", page.extract_text())
        with patch("app.printershare_store.discover_printer_inventory", return_value=PrinterDiscoveryResult([printer])), \
             patch("app.printershare.spool_payload", side_effect=subprocess.TimeoutExpired(["lp"], 180)):
            timed_out = self.admin.post(target, follow_redirects=True)
        self.assertIn("Testauftrag konnte nicht an das Drucksystem übergeben werden", timed_out.get_data(as_text=True))

    def test_windows_pdf_virtual_printer_downloads_without_spool(self):
        printer = {
            "printer_id": "f" * 24, "name": "Microsoft Print to PDF",
            "driver": "Microsoft Print To PDF", "port": "PORTPROMPT:",
            "is_default": False, "kind": "normal", "backend": "windows",
            "label": "PDF export", "federation_shared": False,
        }
        target = f"/printershare/admin/printers/{printer['printer_id']}/test"
        with patch("app.printershare_store.discover_printer_inventory", return_value=PrinterDiscoveryResult([printer])), \
             patch("app.printershare.spool_payload") as spool:
            response = self.admin.post(target)
        self.assertEqual(200, response.status_code)
        self.assertEqual("application/pdf", response.mimetype)
        self.assertIn("attachment", response.headers["Content-Disposition"])
        self.assertIn("simpleoffice-druckertest.pdf", response.headers["Content-Disposition"])
        self.assertIn("SimpleOffice4Me Druckertest", PdfReader(BytesIO(response.data)).pages[0].extract_text())
        spool.assert_not_called()

    def test_portprompt_on_non_pdf_device_still_spools(self):
        printer = {
            "printer_id": "e" * 24, "name": "Physical Windows printer",
            "driver": "Physical", "port": "PORTPROMPT:",
            "is_default": False, "kind": "normal", "backend": "windows",
            "label": "Office", "federation_shared": False,
        }
        target = f"/printershare/admin/printers/{printer['printer_id']}/test"
        with patch("app.printershare_store.discover_printer_inventory", return_value=PrinterDiscoveryResult([printer])), \
             patch("app.printershare.spool_payload") as spool:
            response = self.admin.post(target)
        self.assertEqual(302, response.status_code)
        spool.assert_called_once()

    def test_generic_test_page_rejects_raw_printer_without_spooling(self):
        printer = {
            "printer_id": "d" * 24, "name": "RAW labeler", "driver": "ZPL",
            "port": "TEST:", "is_default": False, "kind": "raw", "backend": "cups",
            "label": "RAW labeler", "federation_shared": False,
        }
        target = f"/printershare/admin/printers/{printer['printer_id']}/test"
        with patch("app.printershare_store.discover_printer_inventory", return_value=PrinterDiscoveryResult([printer])), \
             patch("app.printershare.spool_payload") as spool:
            response = self.admin.post(target, follow_redirects=True)

        self.assertIn("gerätespezifischen Testauftrag", response.get_data(as_text=True))
        spool.assert_not_called()

    def test_self_lockout_is_rejected_and_audit_is_recorded(self):
        with app.app_context():
            owner_id = database.get_db().execute("SELECT id FROM user WHERE username='owner'").fetchone()[0]
        response = self.admin.post(f"/admin/users/{owner_id}", data={"is_disabled": "1"}, follow_redirects=True)
        self.assertIn("nicht gesperrt", response.get_data(as_text=True))
        self.update_worker(is_disabled="1")
        with app.app_context():
            event = database.get_db().execute("SELECT action FROM security_event WHERE action='user_access_updated'").fetchone()
        self.assertIsNotNone(event)

    def test_exception_record_contains_correlation_not_secret_or_message(self):
        app.config["PROPAGATE_EXCEPTIONS"] = False
        with app.test_request_context("/documents/example?token=top-secret", method="GET"):
            from flask import g
            g.request_id = "safe-request-id"
            response, status = __import__("app", fromlist=["unhandled_application_error"]).unhandled_application_error(
                RuntimeError("password=hunter2 token=abc")
            )
            self.assertEqual(500, status)
            row = database.get_db().execute("SELECT * FROM application_error").fetchone()
            self.assertEqual("safe-request-id", row["request_id"])
            self.assertEqual("/documents/example", row["path"])
            self.assertNotIn("hunter2", " ".join(str(value) for value in row))

    def test_jinja_error_context_includes_template_line_and_variable(self):
        import traceback
        from jinja2 import UndefinedError
        from app import _jinja_error_context

        frames = [traceback.FrameSummary("/srv/simpleoffice/templates/documents/objects.html", 17, "top-level template code")]
        self.assertEqual(
            ("documents/objects.html", 17, "invoice"),
            _jinja_error_context(UndefinedError("'dict object' has no attribute 'invoice'"), frames),
        )

    def test_logging_filter_removes_common_credentials(self):
        value = redact("Authorization: Bearer abc password=hunter2 token=xyz /?code=secret")
        for secret in ("abc", "hunter2", "xyz", "secret"):
            self.assertNotIn(secret, value)
        record = logging.LogRecord("test", logging.ERROR, __file__, 1, "api_key=private", (), None)
        self.assertTrue(SecretRedactionFilter().filter(record))
        self.assertNotIn("private", record.getMessage())


if __name__ == "__main__":
    unittest.main()
