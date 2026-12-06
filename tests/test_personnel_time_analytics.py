import csv
import io
import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from flask import g

from app import app
from app import db as database
from app import personnel
from app.contact_store import ContactStore
from app.federation_store import FederationStore
from app.personnel_time_analytics import _csv_safe, ensure_schema, run_auto_sync_once, site_statistics, team_statistics


class PersonnelTimeAnalyticsTest(unittest.TestCase):
    def setUp(self):
        # Keep punches in an open month and in the past, regardless of wall clock.
        now = datetime(2026, 9, 18, 18, tzinfo=personnel._personnel_timezone())
        clock = patch("app.personnel._local_now", return_value=now)
        clock.start()
        self.addCleanup(clock.stop)
        stamp_clock = patch("app.personnel_time_insights.datetime", wraps=datetime)
        mocked_datetime = stamp_clock.start()
        mocked_datetime.now.return_value = now.astimezone(timezone.utc)
        self.addCleanup(stamp_clock.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.saved = {key: app.config.get(key) for key in ("DATABASE", "DOCUMENT_ROOT", "TESTING")}
        app.config.update(TESTING=True, DATABASE=str(self.root / "users.sqlite"), DOCUMENT_ROOT=str(self.root / "docs"))
        with app.app_context():
            database.ensure_auth_database()
        self.client = app.test_client()
        self.client.post("/auth/register", data={"username": "jens", "password": "sicheres-passwort"})
        self.client.post("/auth/login", data={"username": "jens", "password": "sicheres-passwort"})
        self.client.get("/personnel")
        with app.app_context():
            db = database.get_db()
            self.user_id = int(db.execute("SELECT id FROM user WHERE username='jens'").fetchone()[0])
            self.employee_id = int(db.execute("SELECT id FROM employee WHERE user_id=?", (self.user_id,)).fetchone()[0])
            ensure_schema()

    def tearDown(self):
        app.config.update(self.saved)
        self.temp.cleanup()

    def _add_employee(self, name="Zweiter Mitarbeiter", email="team@example.test"):
        contact = ContactStore(self.root / "docs").upsert({"display_name": name, "email": email}, "jens")
        self.client.post("/personnel/employees", data={"contact_id": contact["contact_id"]})
        with app.app_context():
            return int(database.get_db().execute("SELECT id FROM employee WHERE contact_id=?", (contact["contact_id"],)).fetchone()[0])

    def _insert_day(self, employee_id, start_hour=8, end_hour=16, *, end_minute=0, source_kind="local", source_peer="",
                    shown=None):
        shown = shown or personnel._local_now().date()
        zone = personnel._personnel_timezone()
        start = datetime.combine(shown, datetime.min.time(), zone).replace(hour=start_hour).astimezone(timezone.utc).isoformat(timespec="seconds")
        end = datetime.combine(shown, datetime.min.time(), zone).replace(hour=end_hour, minute=end_minute).astimezone(timezone.utc).isoformat(timespec="seconds")
        with app.app_context():
            db = database.get_db()
            db.execute(
                "INSERT INTO employee_punch(employee_id,action,occurred_at,recorded_by,source_kind,source_peer,source_ref) VALUES(?,?,?,?,?,?,?)",
                (employee_id, "clock_in", start, self.user_id, source_kind, source_peer, f"{source_peer}:in:{employee_id}" if source_peer else ""),
            )
            db.execute(
                "INSERT INTO employee_punch(employee_id,action,occurred_at,recorded_by,source_kind,source_peer,source_ref) VALUES(?,?,?,?,?,?,?)",
                (employee_id, "clock_out", end, self.user_id, source_kind, source_peer, f"{source_peer}:out:{employee_id}" if source_peer else ""),
            )
            db.commit()
        return shown

    def _mapping(self, peer_id="peer-a", remote_key="remote-1", employee_id=None, auto_sync=0):
        employee_id = employee_id or self.employee_id
        with app.app_context():
            ensure_schema()
            db = database.get_db()
            db.execute(
                """INSERT INTO employee_time_federation_map(
                       peer_id,remote_employee_key,local_employee_id,remote_label,updated_at,updated_by,
                       auto_sync,sync_interval_minutes,sync_window_days,last_attempt_at,last_success_at,last_sync_status,last_sync_error
                   ) VALUES(?,?,?,?,?,?,?,?,?,'','','','')""",
                (peer_id, remote_key, employee_id, "Remote Eins", datetime.now(timezone.utc).isoformat(), self.user_id, auto_sync, 15, 7),
            )
            db.commit()

    def test_analytics_page_contains_team_site_and_auto_sync_sections(self):
        self._insert_day(self.employee_id)
        response = self.client.get(f"/personnel/time-admin/analytics?employee_id={self.employee_id}&period=7d")
        self.assertEqual(200, response.status_code)
        self.assertIn("Teamstatistik".encode(), response.data)
        self.assertIn("Standort-/Quellenstatistik".encode(), response.data)
        self.assertIn("automatische Synchronisation".encode(), response.data)
        self.assertIn("Wochen".encode(), response.data)
        self.assertIn("Monate".encode(), response.data)

    def test_team_and_site_statistics_use_canonical_punches(self):
        second = self._add_employee()
        shown = self._insert_day(self.employee_id, 8, 16)
        self._insert_day(second, 9, 15, source_kind="federation", source_peer="peer-a")
        with app.app_context():
            team = team_statistics(shown, shown)
            sites = {row["source"]: row for row in site_statistics(shown, shown)}
        self.assertEqual(2, team["totals"]["employees"])
        self.assertEqual(14 * 60, team["totals"]["work_minutes"])
        self.assertEqual(8 * 60, sites["local"]["work_minutes"])
        self.assertEqual(6 * 60, sites["peer-a"]["work_minutes"])
        self.assertEqual(1, sites["peer-a"]["employee_count"])

    def test_team_row_and_inline_days_keep_three_distinct_time_values(self):
        day_b = self._insert_day(self.employee_id, 8, 17, end_minute=30)
        day_a = day_b - timedelta(days=1)
        schedule = {
            str(day_a.weekday()): {"hours": 8, "start": "08:00"},
            str(day_b.weekday()): {"hours": 7, "start": "08:00"},
        }
        with app.app_context():
            db = database.get_db()
            db.execute("UPDATE employee SET schedule_json=? WHERE id=?", (json.dumps(schedule), self.employee_id))
            db.execute("INSERT INTO employee_absence(employee_id,kind,starts_on,ends_on,status,requested_at) VALUES(?,?,?,?,?,?)",
                       (self.employee_id, "vacation", day_a.isoformat(), day_a.isoformat(), "approved", day_a.isoformat()))
            personnel._update_flex_day(self.employee_id, day_b, schedule)
            db.commit()
            row = next(item for item in team_statistics(day_a, day_b)["rows"] if item["employee_id"] == self.employee_id)
        self.assertEqual((900, 420, 570, 150), tuple(row[key] for key in ("contract_minutes", "target_minutes", "work_minutes", "balance_minutes")))
        path = f"/personnel/time-admin/analytics/employees/{self.employee_id}/days.json"
        filters = {"period": "custom", "start": day_a.isoformat(), "end": day_b.isoformat()}
        response = self.client.get(path, query_string=filters)
        self.assertEqual(200, response.status_code)
        self.assertIn("no-store", response.headers["Cache-Control"])
        recent, absent = response.get_json()["days"]
        self.assertEqual((420, 420, 570, 150, 120), tuple(recent[k] for k in ("contract", "target", "work", "balance", "flex")))
        self.assertEqual((480, 0, 0, 0, None, True), tuple(absent[k] for k in ("contract", "target", "work", "balance", "flex", "absence")))
        self.assertNotIn("kind", absent)
        with app.app_context():
            self.assertEqual(1, database.get_db().execute(
                "SELECT COUNT(*) FROM employee_flex_day WHERE employee_id=?", (self.employee_id,),
            ).fetchone()[0])
        overview = self.client.get("/personnel/time-admin/analytics", query_string=filters).get_data(as_text=True)
        self.assertIn(path, overview)
        for summary in ("Vertragssoll", "Anwesenheitssoll", "Zeitraumsaldo", "15:00 h", "+2:30 h"):
            self.assertIn(summary, overview)
        self.assertEqual(400, self.client.get(path, query_string={**filters, "end": "not-a-date"}).status_code)
        self.assertEqual(302, app.test_client().get(path, query_string=filters).status_code)
        viewer = app.test_client()
        credentials = {"username": "time-viewer", "password": "unrelated-test-password"}
        approved = self.client.post("/auth/register", data=credentials)
        self.assertEqual(302, approved.status_code)
        viewer.post("/auth/login", data=credentials)
        self.assertEqual(403, viewer.get(path, query_string=filters).status_code)

    def test_schedule_edit_recalculates_past_report_without_rebooking(self):
        from bs4 import BeautifulSoup

        source = personnel._local_now().date() - timedelta(days=4)
        shown = self._insert_day(self.employee_id, shown=source)
        settings = f"/personnel/employees/{self.employee_id}/settings"
        analytics = "/personnel/time-admin/analytics"
        filters = {"period": "custom", "start": shown.isoformat(), "end": shown.isoformat()}
        weekday = str(shown.weekday())
        self.assertEqual(302, self.client.post(settings, data={f"hours_{weekday}": "8"}).status_code)
        with app.app_context():
            staff = database.get_db()
            schedule = json.loads(staff.execute("SELECT schedule_json FROM employee WHERE id=?",
                                                (self.employee_id,)).fetchone()[0])
            personnel._update_flex_day(self.employee_id, shown, schedule)
            staff.commit()

        def report(expected_target, expected_balance, target_csv, balance_csv, target_html, balance_html):
            overview = self.client.get(analytics, query_string=filters)
            self.assertEqual(200, overview.status_code)
            html = BeautifulSoup(overview.data, "html.parser")
            export = html.select_one('a[aria-describedby="personnel-schedule-basis"]')
            self.assertIn("payroll.csv", export["href"])
            self.assertIn(shown.isoformat(), export["href"])
            self.assertTrue(html.select_one("#personnel-schedule-basis").get_text(strip=True))
            row = html.select_one(f'[data-team-employee="{self.employee_id}"]')
            values = [cell.get_text(strip=True) for cell in row.find_all("td", recursive=False)]
            self.assertEqual(["8:00 h", target_html, target_html, balance_html], values[:4])
            daily = self.client.get(f"{analytics}/employees/{self.employee_id}/days.json", query_string=filters)
            self.assertEqual(200, daily.status_code)
            [day] = daily.get_json()["days"]
            self.assertEqual((480, expected_target, expected_balance, 0),
                             tuple(day[key] for key in ("work", "target", "balance", "flex")))
            exported = self.client.get(export["href"])
            self.assertEqual(200, exported.status_code)
            [line] = list(csv.DictReader(io.StringIO(exported.data.decode("utf-8-sig")), delimiter=";"))
            self.assertEqual(("8,00", target_csv, balance_csv),
                             tuple(line[k] for k in ("Ist_Stunden", "Anwesenheits_Soll_Stunden", "Saldo_Stunden")))

        report(480, 0, "8,00", "0,00", "8:00 h", "0:00 h")
        self.assertEqual(302, self.client.post(settings, data={f"hours_{weekday}": "6"}).status_code)
        report(360, 120, "6,00", "2,00", "6:00 h", "+2:00 h")
        with app.app_context():
            staff = database.get_db()
            self.assertEqual(2, staff.execute("SELECT COUNT(*) FROM employee_punch WHERE employee_id=?",
                                              (self.employee_id,)).fetchone()[0])
            row = staff.execute("SELECT planned_minutes,actual_minutes,balance_minutes FROM employee_flex_day "
                                "WHERE employee_id=?", (self.employee_id,)).fetchone()
            self.assertEqual((480, 480, 0), tuple(row))

    @unittest.skipUnless(os.getenv("SIMPLEOFFICE_PERSONNEL_BROWSER") == "1", "Chromium personnel gate")
    def test_team_day_fields_are_configurable_in_browser(self):
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        day = self._insert_day(self.employee_id).isoformat()
        cookie_name = app.config.get("SESSION_COOKIE_NAME", "session")
        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                origin = f"http://127.0.0.1:{server.server_port}"
                overview = f"{origin}/personnel/time-admin/analytics?period=custom&start={day}&end={day}"
                with sync_playwright() as playwright, playwright.chromium.launch() as browser:
                    context = browser.new_context(**playwright.devices["Pixel 7"], service_workers="block")
                    context.add_cookies([{
                        "name": cookie_name, "value": self.client.get_cookie(cookie_name).value, "url": origin,
                    }])
                    page = context.new_page()
                    requests = []
                    page.on("request", lambda req: requests.append(req.method) if "/days.json?" in req.url else None)
                    page.goto(overview)
                    prefs = page.locator("[data-record-fields-panel]")
                    prefs.locator("summary").click()
                    prefs.locator('input[value="contract"]').uncheck()
                    prefs.locator('input[value="pause"]').uncheck()
                    prefs.locator('button[type="submit"]').click()
                    page.reload()
                    self.assertEqual([], requests)
                    panel = page.locator(f'[data-team-employee="{self.employee_id}"] [data-personnel-days]')
                    row = panel.locator("xpath=ancestor::details[1]/summary")
                    with page.expect_response(lambda response: "/days.json?" in response.url) as pending:
                        row.press("Enter")
                    self.assertEqual(200, pending.value.status)
                    panel.locator("[data-days-list] summary").press("Enter")
                    expect(panel.locator('[data-record-field="balance"]')).to_be_visible()
                    expect(panel.locator('[data-record-field="contract"]')).to_be_hidden()
                    expect(panel.locator('[data-record-field="pause"]')).to_be_hidden()
                    prefs.locator("summary").click()
                    expect(prefs.locator('input[value="pause"]')).not_to_be_checked()
                    prefs.locator("[data-record-fields-reset]").click()
                    expect(panel.locator('[data-record-field="contract"]')).to_be_visible()
                    expect(panel.locator('[data-record-field="pause"]')).to_be_visible()
                    self.assertEqual(["GET"], requests)
                    expect(page).to_have_url(overview)
            finally:
                server.shutdown()
                thread.join(timeout=5)

    def test_auto_sync_settings_are_persisted(self):
        self._mapping()
        response = self.client.post(
            "/personnel/time-admin/analytics/autosync/settings",
            data={
                "peer_id": "peer-a",
                "remote_employee_key": "remote-1",
                "employee_id": str(self.employee_id),
                "period": "30d",
                "auto_sync": "1",
                "sync_interval_minutes": "30",
                "sync_window_days": "21",
            },
        )
        self.assertEqual(302, response.status_code)
        with app.app_context():
            row = database.get_db().execute(
                "SELECT * FROM employee_time_federation_map WHERE peer_id='peer-a' AND remote_employee_key='remote-1'"
            ).fetchone()
            self.assertEqual(1, int(row["auto_sync"]))
            self.assertEqual(30, int(row["sync_interval_minutes"]))
            self.assertEqual(21, int(row["sync_window_days"]))

    def test_due_auto_sync_imports_remote_punches_and_records_success(self):
        self._mapping(auto_sync=1)
        with app.app_context():
            FederationStore(self.root / "docs").save_peer(
                "peer-a", "Standort A", "https://peer-a.example.test", "token-a", {}, True
            )
        shown = personnel._local_now().date()
        zone = personnel._personnel_timezone()
        start = datetime.combine(shown, datetime.min.time(), zone).replace(hour=8).astimezone(timezone.utc).isoformat(timespec="seconds")
        end = datetime.combine(shown, datetime.min.time(), zone).replace(hour=16).astimezone(timezone.utc).isoformat(timespec="seconds")

        def fake_json(url, **_kwargs):
            if url.endswith("/capabilities"):
                return {"resource": "personnel_time", "schema": 1}
            return {
                "employee_key": "remote-1",
                "employee_label": "Remote Eins",
                "complete_range": True,
                "events": [
                    {"event_key": "one", "action": "clock_in", "occurred_at": start},
                    {"event_key": "two", "action": "clock_out", "occurred_at": end},
                ],
            }

        with app.app_context(), patch("app.personnel_time_analytics._json_request", side_effect=fake_json):
            self.assertIsNone(getattr(g, "user", None))
            result = run_auto_sync_once()
            self.assertIsNone(getattr(g, "user", None))
            rows = database.get_db().execute(
                "SELECT * FROM employee_punch WHERE employee_id=? AND source_kind='federation' ORDER BY occurred_at",
                (self.employee_id,),
            ).fetchall()
            mapping = database.get_db().execute(
                "SELECT * FROM employee_time_federation_map WHERE peer_id='peer-a' AND remote_employee_key='remote-1'"
            ).fetchone()
            audit_actors = database.get_db().execute(
                "SELECT actor_user_id FROM employee_time_audit WHERE employee_id=? ORDER BY id",
                (self.employee_id,),
            ).fetchall()
        self.assertEqual(1, result["synced"])
        self.assertEqual(2, result["inserted"])
        self.assertEqual(["clock_in", "clock_out"], [row["action"] for row in rows])
        self.assertEqual("success", mapping["last_sync_status"])
        self.assertTrue(mapping["last_success_at"])
        self.assertTrue(audit_actors)
        self.assertTrue(all(int(row["actor_user_id"]) == self.user_id for row in audit_actors))

    def test_csv_safe_prefixes_spreadsheet_formulas(self):
        for value in ("=SUM(1,1)", "+1", "-1", "@A1"):
            self.assertTrue(_csv_safe(value).startswith("'"))
        self.assertEqual("Normaler Name", _csv_safe("Normaler Name"))

    def test_payroll_csv_export_uses_selected_period_and_excel_safe_format(self):
        shown = self._insert_day(self.employee_id, 8, 16)
        response = self.client.get(
            "/personnel/time-admin/analytics/payroll.csv",
            query_string={
                "period": "custom",
                "start": shown.isoformat(),
                "end": shown.isoformat(),
            },
        )
        self.assertEqual(200, response.status_code)
        self.assertEqual("text/csv; charset=utf-8", response.content_type)
        self.assertIn("attachment; filename=", response.headers["Content-Disposition"])
        payload = response.data.decode("utf-8-sig")
        self.assertIn(
            "Mitarbeiter;Von;Bis;Vertrags_Stunden;Abwesenheit_Stunden;Anwesenheits_Soll_Stunden",
            payload,
        )
        self.assertIn(shown.isoformat(), payload)
        self.assertIn("8,00", payload)

    def test_disabled_mapping_is_not_run_automatically(self):
        self._mapping(auto_sync=0)
        with app.app_context():
            result = run_auto_sync_once()
        self.assertEqual(0, result["checked"])
        self.assertEqual(0, result["synced"])


if __name__ == "__main__":
    unittest.main()
