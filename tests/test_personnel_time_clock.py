import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from app import app
from app import db as database
from app.contact_store import ContactStore


class PersonnelTimeClockTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.saved = {
            key: app.config.get(key)
            for key in ("DATABASE", "DOCUMENT_ROOT", "TESTING", "TEST_CSRF_PROTECTION")
        }
        app.config.update(
            TESTING=True,
            TEST_CSRF_PROTECTION=False,
            DATABASE=str(root / "users.sqlite"),
            DOCUMENT_ROOT=str(root / "docs"),
        )
        with app.app_context():
            database.ensure_auth_database()
        self.client = app.test_client()
        self.client.post("/auth/register", data={"username": "jens", "password": "sicheres-passwort"})
        self.client.post("/auth/login", data={"username": "jens", "password": "sicheres-passwort"})
        self.root = root

    def tearDown(self):
        app.config.update(self.saved)
        self.temp.cleanup()

    def _add_employee(self, name="Mitarbeiter Eins", email="mitarbeiter@example.test"):
        contact = ContactStore(self.root / "docs").upsert({"display_name": name, "email": email}, "jens")
        response = self.client.post("/personnel/employees", data={"contact_id": contact["contact_id"]})
        self.assertEqual(302, response.status_code)
        with app.app_context():
            row = database.get_db().execute(
                "SELECT * FROM employee WHERE contact_id=?", (contact["contact_id"],)
            ).fetchone()
            return int(row["id"])

    def test_admin_gets_own_time_account_and_can_punch_without_manual_employee_enrolment(self):
        response = self.client.get("/personnel")
        self.assertEqual(200, response.status_code)
        self.assertIn(b"Stempeluhr verwalten", response.data)
        with app.app_context():
            db = database.get_db()
            user_id = int(db.execute("SELECT id FROM user WHERE username='jens'").fetchone()[0])
            employee = db.execute("SELECT * FROM employee WHERE user_id=?", (user_id,)).fetchone()
            self.assertIsNotNone(employee)
            employee_id = int(employee["id"])
        response = self.client.post("/personnel/punch/clock_in")
        self.assertEqual(302, response.status_code)
        with app.app_context():
            row = database.get_db().execute(
                "SELECT * FROM employee_punch WHERE employee_id=? ORDER BY id DESC LIMIT 1", (employee_id,)
            ).fetchone()
            self.assertEqual("clock_in", row["action"])

    @patch("app.personnel._local_now", lambda: datetime(2026, 12, 15, 7, 30, tzinfo=ZoneInfo("Europe/Berlin")))
    @patch("app.personnel.utc_now", lambda: "2026-12-15T06:30:00+00:00")
    def test_focused_clock_shows_an_explicit_empty_today_before_first_punch(self):
        path = "/personnel?pwa=clock"
        with self.client.get("/personnel") as setup:
            self.assertEqual(200, setup.status_code)
        with self.client.get(path) as empty:
            self.assertEqual(200, empty.status_code)
            self.assertTrue(empty.cache_control.private and empty.cache_control.no_store)
            self.assertIn(b"Letzte Buchung: heute keine", empty.data)
        with self.client.post("/personnel/punch/clock_in?pwa=clock") as punch:
            self.assertEqual(302, punch.status_code)
        with self.client.get(path) as filled:
            self.assertEqual(200, filled.status_code)
            self.assertRegex(filled.data, rb"Letzte Buchung: <time>\d{2}:\d{2}</time> Uhr")
            self.assertNotIn(b"Letzte Buchung: heute keine", filled.data)

    def test_self_service_guides_user_through_only_valid_next_punches(self):
        response = self.client.get("/personnel")
        self.assertEqual(200, response.status_code)
        self.assertIn(b"Noch nicht eingestempelt", response.data)
        self.assertIn(b"/personnel/punch/clock_in", response.data)
        self.assertNotIn(b"/personnel/punch/break_start", response.data)
        self.assertNotIn(b"/personnel/punch/break_end", response.data)
        self.assertNotIn(b"/personnel/punch/clock_out", response.data)

        self.assertEqual(302, self.client.post("/personnel/punch/clock_in").status_code)
        response = self.client.get("/personnel")
        self.assertIn(b"Arbeitszeit l\xc3\xa4uft", response.data)
        self.assertIn(b"/personnel/punch/break_start", response.data)
        self.assertIn(b"/personnel/punch/clock_out", response.data)
        self.assertNotIn(b"/personnel/punch/clock_in", response.data)
        self.assertNotIn(b"/personnel/punch/break_end", response.data)
        self.assertNotIn(b"Aktueller Status: clock_in", response.data)

        self.assertEqual(302, self.client.post("/personnel/punch/break_start").status_code)
        response = self.client.get("/personnel")
        self.assertIn(b"Pause l\xc3\xa4uft", response.data)
        self.assertIn(b"/personnel/punch/break_end", response.data)
        self.assertNotIn(b"/personnel/punch/break_start", response.data)
        self.assertNotIn(b"/personnel/punch/clock_out", response.data)

        self.assertEqual(302, self.client.post("/personnel/punch/break_end").status_code)
        response = self.client.get("/personnel")
        self.assertIn(b"Arbeitszeit l\xc3\xa4uft wieder", response.data)
        self.assertIn(b"/personnel/punch/break_start", response.data)
        self.assertIn(b"/personnel/punch/clock_out", response.data)
        self.assertNotIn(b"/personnel/punch/break_end", response.data)

    def test_admin_quick_clock_shows_only_valid_next_actions(self):
        self.client.get("/personnel")
        employee_id = self._add_employee("Gefuehrter Mitarbeiter", "guided@example.test")
        response = self.client.get(f"/personnel/time-admin?employee_id={employee_id}")
        self.assertEqual(200, response.status_code)
        self.assertIn(b"Nicht eingestempelt", response.data)
        self.assertIn(f"/{employee_id}/punch/clock_in".encode(), response.data)
        self.assertNotIn(f"/{employee_id}/punch/break_start".encode(), response.data)

        self.assertEqual(302, self.client.post(f"/personnel/time-admin/{employee_id}/punch/clock_in").status_code)
        response = self.client.get(f"/personnel/time-admin?employee_id={employee_id}")
        self.assertIn(b"Arbeitszeit l\xc3\xa4uft", response.data)
        self.assertIn(f"/{employee_id}/punch/break_start".encode(), response.data)
        self.assertIn(f"/{employee_id}/punch/clock_out".encode(), response.data)
        self.assertNotIn(f"/{employee_id}/punch/break_end".encode(), response.data)

    def test_admin_quick_clock_uses_personnel_date_across_server_midnight(self):
        self.client.get("/personnel")
        employee_id = self._add_employee("Zeitzonen Mitarbeiter", "timezone@example.test")
        for zone_name, utc_hour in (("Europe/Berlin", 22), ("America/Los_Angeles", 2)):
            zone = ZoneInfo(zone_name)
            server_now = datetime(2026, 10, 4, utc_hour, 30, tzinfo=timezone.utc)
            local_now = server_now.astimezone(zone)
            with self.subTest(zone=zone_name), patch("app.personnel._local_now", return_value=local_now), patch(
                "app.personnel._personnel_timezone", return_value=zone,
            ), patch.dict(app.jinja_env.globals, {"now": lambda: server_now.replace(tzinfo=None)}):
                response = self.client.get(f"/personnel/time-admin?employee_id={employee_id}")
                self.assertIn(b"Nicht eingestempelt", response.data)
                self.assertIn(f"/{employee_id}/punch/clock_in".encode(), response.data)
                previous = (local_now.date() - timedelta(days=1)).isoformat()
                response = self.client.get(f"/personnel/time-admin?employee_id={employee_id}&date={previous}")
                self.assertNotIn(f"/{employee_id}/punch/clock_in".encode(), response.data)

    def test_admin_can_clock_employee_now_and_audit_actor_is_preserved(self):
        self.client.get("/personnel")
        employee_id = self._add_employee()
        response = self.client.post(f"/personnel/time-admin/{employee_id}/punch/clock_in")
        self.assertEqual(302, response.status_code)
        response = self.client.post(f"/personnel/time-admin/{employee_id}/punch/clock_out")
        self.assertEqual(302, response.status_code)
        with app.app_context():
            db = database.get_db()
            user_id = int(db.execute("SELECT id FROM user WHERE username='jens'").fetchone()[0])
            punches = db.execute(
                "SELECT * FROM employee_punch WHERE employee_id=? ORDER BY id", (employee_id,)
            ).fetchall()
            self.assertEqual(["clock_in", "clock_out"], [row["action"] for row in punches])
            self.assertTrue(all(int(row["recorded_by"]) == user_id for row in punches))
            audits = db.execute(
                "SELECT action,actor_user_id FROM employee_time_audit WHERE employee_id=? ORDER BY id", (employee_id,)
            ).fetchall()
            self.assertEqual(2, sum(row["action"] == "admin_quick_punch" for row in audits))
            self.assertTrue(all(int(row["actor_user_id"]) == user_id for row in audits))

    @patch("app.personnel._local_now")
    def test_admin_can_add_and_correct_forgotten_punch_with_reason_and_history(self, local_now):
        now = datetime(2026, 10, 15, 12, tzinfo=ZoneInfo("Europe/Berlin"))
        local_now.return_value = now
        self.client.get("/personnel")
        employee_id = self._add_employee("Vergesslicher Mitarbeiter", "vergessen@example.test")
        start = now - timedelta(hours=2)
        end = now - timedelta(minutes=10)
        response = self.client.post(
            f"/personnel/time-admin/{employee_id}/add",
            data={"action": "clock_in", "occurred_at": start.strftime("%Y-%m-%dT%H:%M"), "reason": "Kommen vergessen"},
        )
        self.assertEqual(302, response.status_code)
        response = self.client.post(
            f"/personnel/time-admin/{employee_id}/add",
            data={"action": "clock_out", "occurred_at": end.strftime("%Y-%m-%dT%H:%M"), "reason": "Gehen nachgetragen"},
        )
        self.assertEqual(302, response.status_code)
        with app.app_context():
            db = database.get_db()
            punch = db.execute(
                "SELECT * FROM employee_punch WHERE employee_id=? AND action='clock_in' ORDER BY id LIMIT 1", (employee_id,)
            ).fetchone()
            punch_id = int(punch["id"])
        corrected = start - timedelta(minutes=15)
        response = self.client.post(
            f"/personnel/time-admin/punch/{punch_id}/edit",
            data={"action": "clock_in", "occurred_at": corrected.strftime("%Y-%m-%dT%H:%M"), "reason": "Startzeit laut Einsatznotiz korrigiert"},
        )
        self.assertEqual(302, response.status_code)
        with app.app_context():
            db = database.get_db()
            audit = db.execute(
                "SELECT * FROM employee_time_audit WHERE punch_id=? AND action='admin_punch_updated' ORDER BY id DESC LIMIT 1",
                (punch_id,),
            ).fetchone()
            self.assertIsNotNone(audit)
            self.assertEqual("Startzeit laut Einsatznotiz korrigiert", audit["reason"])
            self.assertIn("occurred_at", audit["before_json"])
            self.assertIn("occurred_at", audit["after_json"])

    def test_non_admin_cannot_use_time_admin(self):
        self.client.post("/auth/register", data={"username": "kollege", "password": "sicheres-passwort"})
        self.client.post("/auth/login", data={"username": "kollege", "password": "sicheres-passwort"})
        self.assertEqual(403, self.client.get("/personnel/time-admin").status_code)

    def test_going_after_midnight_keeps_both_events(self):
        zone = ZoneInfo("Europe/Berlin")
        self.assertEqual(self.client.get("/personnel?pwa=clock").status_code, 200)
        for t, action in (
            (datetime(2026, 12, 14, 23, 55, tzinfo=zone), "clock_in"),
            (datetime(2026, 12, 15, 0, 5, tzinfo=zone), "clock_out"),
        ):
            with patch("app.personnel._local_now", return_value=t), patch(
                "app.personnel._personnel_timezone", return_value=zone,
            ), patch("app.personnel.utc_now", return_value=t.astimezone(ZoneInfo("UTC")).isoformat()):
                if action == "clock_out":
                    preview = self.client.get("/personnel?pwa=clock")
                    self.assertIn(b"/personnel/punch/clock_out", preview.data)
                    self.assertIn(b"14.12.2026 um 23:55", preview.data)
                    self.assertIn(b"Heute noch keine.", preview.data)
                    dashboard = self.client.get("/personnel")
                    self.assertEqual(dashboard.status_code, 200)
                    self.assertIn(b"/personnel/punch/clock_out", dashboard.data)
                    self.assertIn(b">anwesend</span>", dashboard.data)
                self.assertEqual(self.client.post(f"/personnel/punch/{action}?pwa=clock").status_code, 302)
                if action == "clock_out":
                    self.assertEqual(self.client.post(f"/personnel/punch/{action}?pwa=clock").status_code, 302)
                    dashboard = self.client.get("/personnel")
                    self.assertEqual(dashboard.status_code, 200)
                    self.assertNotIn(b">anwesend</span>", dashboard.data)
                    self.assertIn(b">abgeschlossen</span>", dashboard.data)
        with app.app_context():
            db = database.get_db()
            punches = db.execute("SELECT action FROM employee_punch ORDER BY id").fetchall()
            flex = db.execute("SELECT work_date,actual_minutes FROM employee_flex_day ORDER BY work_date").fetchall()
        self.assertEqual(["clock_in", "clock_out"], [row["action"] for row in punches])
        self.assertEqual([("2026-12-14", 5), ("2026-12-15", 5)], [tuple(row) for row in flex])

    def test_reopening_after_a_lost_clock_in_response_does_not_repeat_the_punch(self):
        zone = ZoneInfo("Europe/Berlin")
        path = "/personnel?pwa=clock"
        self.assertEqual(self.client.get(path).status_code, 200)
        prior_day = datetime(2026, 12, 14, 23, 55, tzinfo=zone)
        next_day = datetime(2026, 12, 15, 0, 5, tzinfo=zone)
        with patch("app.personnel._local_now", return_value=prior_day), patch(
            "app.personnel._personnel_timezone", return_value=zone,
        ), patch("app.personnel.utc_now", return_value=prior_day.astimezone(timezone.utc).isoformat()):
            # Submit once and drop the response as if the connection closed after commit.
            self.client.post("/personnel/punch/clock_in?pwa=clock")
        with patch("app.personnel._local_now", return_value=next_day), patch(
            "app.personnel._personnel_timezone", return_value=zone,
        ), patch("app.personnel.utc_now", return_value=next_day.astimezone(timezone.utc).isoformat()):
            for _ in range(2):
                recovered = self.client.get(path)
                self.assertEqual(recovered.status_code, 200)
                self.assertIn(b"14.12.2026 um 23:55", recovered.data)
                self.assertIn(b"/personnel/punch/clock_out", recovered.data)
                self.assertNotIn(b"/personnel/punch/clock_in", recovered.data)
                with app.app_context():
                    punches = database.get_db().execute("SELECT action FROM employee_punch ORDER BY id").fetchall()
                    self.assertEqual(["clock_in"], [row["action"] for row in punches])
            self.assertEqual(self.client.post("/personnel/punch/clock_out?pwa=clock").status_code, 302)
        with app.app_context():
            punches = database.get_db().execute("SELECT action FROM employee_punch ORDER BY id").fetchall()
            self.assertEqual(["clock_in", "clock_out"], [row["action"] for row in punches])

    def test_closed_previous_month_rejects_checkout_without_credit_or_event(self):
        zone = ZoneInfo("Europe/Berlin")
        self.assertEqual(self.client.get("/personnel?pwa=clock").status_code, 200)
        for t, action, expected in (
            (datetime(2026, 11, 30, 23, 55, tzinfo=zone), "clock_in", 302),
            (datetime(2026, 12, 1, 0, 5, tzinfo=zone), "clock_out", 409),
        ):
            with patch("app.personnel._local_now", return_value=t), patch(
                "app.personnel._personnel_timezone", return_value=zone,
            ), patch("app.personnel.utc_now", return_value=t.astimezone(ZoneInfo("UTC")).isoformat()):
                if action == "clock_out":
                    with app.app_context():
                        db = database.get_db()
                        employee_id = db.execute("SELECT id FROM employee LIMIT 1").fetchone()[0]
                        db.execute("INSERT INTO employee_month_close(employee_id,month,work_minutes,break_minutes,closed_at) "
                                   "VALUES(?,?,?,?,?)", (employee_id, "2026-11", 40, 0, "2026-12-01T04:00:00+00:00"))
                        db.commit()
                    preview = self.client.get("/personnel?pwa=clock")
                    self.assertIn(b"30.11.2026 um 23:55", preview.data)
                    self.assertIn(b"Bitte wende dich an deine Personalverwaltung.", preview.data)
                    self.assertNotIn(b"/personnel/punch/clock_out", preview.data)
                self.assertEqual(self.client.post(f"/personnel/punch/{action}?pwa=clock").status_code, expected)
        with app.app_context():
            db = database.get_db()
            self.assertEqual(["clock_in"], [r["action"] for r in db.execute("SELECT action FROM employee_punch")])
            self.assertEqual(0, db.execute("SELECT count(*) FROM employee_flex_day").fetchone()[0])
            self.assertEqual(40, db.execute("SELECT work_minutes FROM employee_month_close").fetchone()[0])

    def test_dashboard_and_admin_checkout_share_the_same_boundary_rules(self):
        zone = ZoneInfo("Europe/Berlin")
        self.assertEqual(200, self.client.get("/personnel").status_code)
        other = self._add_employee()
        for stamp, action in ((datetime(2026, 12, 14, 23, 55, tzinfo=zone), "clock_in"),
                              (datetime(2026, 12, 15, 0, 5, tzinfo=zone), "clock_out")):
            with patch("app.personnel._local_now", return_value=stamp), patch(
                "app.personnel._personnel_timezone", return_value=zone,
            ), patch("app.personnel_time_clock.utc_now", return_value=stamp.astimezone(ZoneInfo("UTC")).isoformat()):
                self.assertEqual(302, self.client.post(f"/personnel/time-admin/self/punch/{action}").status_code)
                self.assertEqual(302, self.client.post(f"/personnel/time-admin/{other}/punch/{action}").status_code)
        with app.app_context():
            db = database.get_db()
            self.assertEqual(4, db.execute("SELECT COUNT(*) FROM employee_punch").fetchone()[0])
            self.assertEqual([("2026-12-14", 10), ("2026-12-15", 10)], [tuple(row) for row in db.execute(
                "SELECT work_date,SUM(actual_minutes) FROM employee_flex_day GROUP BY work_date ORDER BY work_date"
            )])
            self.assertEqual(2, db.execute(
                "SELECT COUNT(*) FROM employee_time_audit WHERE employee_id=? AND action='admin_quick_punch'", (other,)
            ).fetchone()[0])


    def test_calendar_month_freeze_keeps_its_side_of_midnight_only_once(self):
        from datetime import date
        from app import personnel

        zone = ZoneInfo("Europe/Berlin")
        self.assertEqual(self.client.get("/personnel?pwa=clock").status_code, 200)
        for t, action in (
            (datetime(2026, 11, 30, 23, 55, tzinfo=zone), "clock_in"),
            (datetime(2026, 12, 1, 0, 5, tzinfo=zone), "clock_out"),
        ):
            with patch("app.personnel._local_now", return_value=t), patch(
                "app.personnel._personnel_timezone", return_value=zone,
            ), patch("app.personnel.utc_now", return_value=t.astimezone(ZoneInfo("UTC")).isoformat()):
                self.assertEqual(self.client.post(f"/personnel/punch/{action}?pwa=clock").status_code, 302)
        future = datetime(2027, 1, 10, 12, 0, tzinfo=zone)
        with app.app_context(), patch("app.personnel._local_now", return_value=future), patch(
            "app.personnel._personnel_timezone", return_value=zone,
        ):
            self.assertEqual(0, personnel.close_due_months(date(2026, 12, 9)))
            self.assertEqual(1, personnel.close_due_months(date(2026, 12, 10)))
            self.assertEqual(0, personnel.close_due_months(date(2026, 12, 11)))
            self.assertEqual(1, personnel.close_due_months(date(2027, 1, 10)))
            db = database.get_db()
            self.assertEqual([("2026-11", 5), ("2026-12", 5)], [tuple(row) for row in db.execute(
                "SELECT month,work_minutes FROM employee_month_close ORDER BY month"
            )])


    def test_manual_single_day_delete_does_not_orphan_overnight_checkout(self):
        zone = ZoneInfo("Europe/Berlin")
        self.assertEqual(self.client.get("/personnel?pwa=clock").status_code, 200)
        for t, action in (
            (datetime(2026, 12, 14, 23, 55, tzinfo=zone), "clock_in"),
            (datetime(2026, 12, 15, 0, 5, tzinfo=zone), "clock_out"),
        ):
            with patch("app.personnel._local_now", return_value=t), patch(
                "app.personnel._personnel_timezone", return_value=zone,
            ), patch("app.personnel.utc_now", return_value=t.astimezone(ZoneInfo("UTC")).isoformat()):
                self.assertEqual(self.client.post(f"/personnel/punch/{action}?pwa=clock").status_code, 302)
        with app.app_context():
            db = database.get_db()
            start = db.execute("SELECT id FROM employee_punch WHERE action='clock_in'").fetchone()[0]
        with patch("app.personnel._personnel_timezone", return_value=zone):
            response = self.client.post(f"/personnel/time-admin/punch/{start}/delete",
                                        data={"reason": "Synthetic correction"}, follow_redirects=True)
        self.assertIn("Für diese Nachtschicht müssen beide Tage gemeinsam korrigiert werden.", response.get_data(as_text=True))
        with app.app_context():
            db = database.get_db()
            self.assertEqual(2, db.execute("SELECT count(*) FROM employee_punch").fetchone()[0])
            self.assertEqual(10, db.execute("SELECT sum(actual_minutes) FROM employee_flex_day").fetchone()[0])
            self.assertEqual(0, db.execute(
                "SELECT count(*) FROM employee_time_audit WHERE action='admin_punch_deleted'").fetchone()[0])

if __name__ == "__main__":
    unittest.main()
