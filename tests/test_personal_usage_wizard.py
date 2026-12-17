"""Public HTTP coverage of the setup choice and the separate project timer."""
from unittest.mock import patch

from werkzeug.security import generate_password_hash

from app import app, db
from app.project_store import ProjectStore
from app.setup_store import SetupStore
from tests.http_api_fixture import PublicHttpTestCase

SETUP = "/documents/setup"
CLOCK = "/documents/projects/private-clock"


class PersonalUsageWizardTest(PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        self.root = app.config["DOCUMENT_ROOT"]
        self.project = ProjectStore(self.root).create_project({"title": "Privates Demoprojekt"}, "owner")
        with self.client.session_transaction() as session:
            session["simpleoffice_language"] = "de"
        self.csrf = self._csrf_headers(self.client, SETUP)

    def usage(self, option, client=None, headers=None):
        return (client or self.client).post(
            SETUP + "/usage", data={"usage_mode": option}, headers=headers or self.csrf,
        )

    def action(self, client=None, headers=None, **data):
        return (client or self.client).post(CLOCK, data=data, headers=headers or self.csrf)

    def _assert_no_employee(self):
        with app.app_context():
            connection = db.get_db()
            exists = connection.execute("SELECT 1 FROM sqlite_master WHERE name='employee'").fetchone()
            if exists:
                count = connection.execute("SELECT count(*) FROM employee").fetchone()[0]
                self.assertEqual(0, count)

    def test_first_login_before_solo_choice_does_not_enrol_an_employee(self):
        fresh_browser = app.test_client()
        self._assert_no_employee()
        login = fresh_browser.post(
            "/auth/login", data={"username": "owner", "password": "test-only-api-password"},
            headers=self._csrf_headers(fresh_browser, "/auth/login"), follow_redirects=True,
        )
        self.assertEqual(200, login.status_code)
        self.assertEqual("/documents/dashboard", login.request.path)
        self.assertIn(b"/documents/setup", login.data)
        self._assert_no_employee()
        with fresh_browser.session_transaction() as session:
            session["simpleoffice_language"] = "de"
        csrf = self._csrf_headers(fresh_browser, SETUP)
        self.assertEqual(303, self.usage("solo_projects", fresh_browser, csrf).status_code)
        dashboard = fresh_browser.get("/documents/dashboard").get_data(as_text=True)
        self.assertIn('href="' + CLOCK + '"', dashboard)
        self.assertNotIn('href="/personnel"', dashboard)
        self.assertEqual(303, self.action(fresh_browser, csrf, action="start", project_id=self.project["project_id"]).status_code)
        running = fresh_browser.get(CLOCK)
        from bs4 import BeautifulSoup
        timer = BeautifulSoup(running.data, "html.parser").select_one('input[name="timer_id"]')["value"]
        self.assertEqual(303, self.action(fresh_browser, csrf, action="stop", timer_id=timer).status_code)
        self._assert_no_employee()
        index = fresh_browser.get("/funktionen").get_data(as_text=True)
        for label in ('>Zeit-Analyse<', '>Zeit-Übersicht<', '>Teamkalender<', '>Personalplanung<', 'href="/personnel"'):
            self.assertNotIn(label, index)
        self.assertIn("Private Projekt-Stempeluhr", index)
        self.assertEqual(303, self.usage("team", fresh_browser, csrf).status_code)
        self.assertIn("Zeit-Analyse", fresh_browser.get("/funktionen").get_data(as_text=True))

    def test_setup_switches_presentation_without_creating_an_employee(self):
        before = self.client.get(SETUP)
        self.assertIn(b'id="usage-solo"', before.data)
        self.assertIn(b'id="usage-solo_projects"', before.data)
        self.assertIn(b'id="usage-team"', before.data)
        inactive = self.client.get(CLOCK)
        self.assertEqual(303, inactive.status_code)
        self.assertIn("/setup#usage-mode", inactive.headers["Location"])
        self.assertEqual(403, self.action(action="start", project_id=self.project["project_id"]).status_code)
        self.assertEqual(400, self.usage("invalid").status_code)
        self.assertEqual(403, self.client.post(SETUP + "/usage", data={"usage_mode": "solo"}).status_code)
        self.assertEqual(303, self.usage("solo").status_code)
        self.assertEqual("solo", SetupStore(self.root).status("owner")["usage_mode"])
        dashboard = self.client.get("/documents/dashboard").get_data(as_text=True)
        self.assertNotIn('href="/personnel"', dashboard)
        with app.app_context():
            connection = db.get_db()
            exists = connection.execute("SELECT 1 FROM sqlite_master WHERE name='employee'").fetchone()
            if exists:
                count = connection.execute("SELECT count(*) FROM employee").fetchone()[0]
                self.assertEqual(0, count)
        self.assertEqual(303, self.usage("team").status_code)
        self.assertIn('href="/personnel"', self.client.get("/documents/dashboard").get_data(as_text=True))

    def test_timer_is_private_idempotent_and_blocks_hiding_a_running_timer(self):
        self.assertEqual(303, self.usage("solo_projects").status_code)
        start = {"action": "start", "project_id": self.project["project_id"]}
        with patch("app.documents_routes_personal_project_clock.time", return_value=1760000000):
            self.assertEqual(303, self.action(**start).status_code)
            self.assertEqual(303, self.action(**start).status_code)
        self.assertEqual(303, self.usage("team").status_code)
        self.assertEqual("solo_projects", SetupStore(self.root).status("owner")["usage_mode"])
        with app.app_context():
            rows = db.get_db().execute("SELECT id,stopped FROM personal_project_timer").fetchall()
            self.assertEqual(1, len(rows))
            self.assertIsNone(rows[0]["stopped"])
            timer = str(rows[0]["id"])
        other = app.test_client()
        with app.app_context():
            connection = db.get_db()
            connection.execute(
                "INSERT INTO user(username,password,created_at,updated_at) VALUES(?,?,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                ("another", generate_password_hash("test-only-api-password")),
            )
            connection.commit()
        self._login(other, "another")
        other_csrf = self._csrf_headers(other, SETUP)
        other_choice = self.usage("solo_projects", other, other_csrf)
        self.assertEqual(303, other_choice.status_code)
        self.assertEqual(303, self.action(other, other_csrf, action="stop", timer_id=timer).status_code)
        with app.app_context():
            self.assertIsNone(db.get_db().execute("SELECT stopped FROM personal_project_timer").fetchone()[0])
        with patch("app.documents_routes_personal_project_clock.time", return_value=1760000125):
            self.assertEqual(303, self.action(action="stop", timer_id=timer).status_code)
            self.assertEqual(303, self.action(action="stop", timer_id=timer).status_code)
        page = self.client.get(CLOCK)
        self.assertIn("no-store", page.headers["Cache-Control"])
        self.assertIn(b"0:02:05", page.data)
        self.assertNotIn(b"0:02:05", other.get(CLOCK).data)
        self.assertEqual([], ProjectStore(self.root).project(self.project["project_id"]).get("tasks", []))
        with app.app_context():
            connection = db.get_db()
            another = connection.execute("SELECT id FROM user WHERE username=?", ("another",)).fetchone()[0]
            connection.execute(
                "INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES(?,?,?,CURRENT_TIMESTAMP)",
                (another, "projects", 0),
            )
            connection.commit()
        self.assertEqual(403, other.get(CLOCK).status_code)
        self.assertEqual(403, self.action(other, other_csrf, **start).status_code)
        self.assertEqual(303, self.usage("solo").status_code)
        inactive = self.client.get(CLOCK)
        self.assertEqual(303, inactive.status_code)
        self.assertIn("/setup#usage-mode", inactive.headers["Location"])
        self.assertEqual(403, self.action(action="start", project_id=self.project["project_id"]).status_code)
        self.assertEqual(303, self.usage("solo_projects").status_code)
        self.assertIn(b"0:02:05", self.client.get(CLOCK).data)

    def test_revoke_project_access_leaves_only_the_owners_stop_and_setup_return(self):
        other = app.test_client()
        with app.app_context():
            connection = db.get_db()
            connection.execute(
                "INSERT INTO user(username,password,created_at,updated_at) VALUES(?,?,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                ("revoked", generate_password_hash("test-only-api-password")),
            )
            connection.commit()
        self._login(other, "revoked")
        with other.session_transaction() as session:
            session["simpleoffice_language"] = "de"
        csrf = self._csrf_headers(other, SETUP)
        self.assertEqual(303, self.usage("solo_projects", other, csrf).status_code)
        data = {"action": "start", "project_id": self.project["project_id"]}
        self.assertEqual(303, self.action(other, csrf, **data).status_code)
        with app.app_context():
            connection = db.get_db()
            user = connection.execute("SELECT id FROM user WHERE username=?", ("revoked",)).fetchone()[0]
            timer = str(connection.execute("SELECT id FROM personal_project_timer WHERE user_id=?", (user,)).fetchone()[0])
            connection.execute(
                "INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES(?,?,?,CURRENT_TIMESTAMP)",
                (user, "projects", 0),
            )
            connection.commit()
        page = other.get(CLOCK)
        self.assertEqual(200, page.status_code)
        self.assertIn("Projektzugriff wurde entzogen".encode(), page.data)
        self.assertNotIn(b"Privates Demoprojekt", page.data)
        self.assertNotIn(b"abgeschlossene Messungen", page.data)
        self.assertEqual(403, self.action(other, csrf, **data).status_code)
        self.assertEqual(404, self.action(other, csrf, action="stop", timer_id=str(int(timer) + 1)).status_code)
        stopped = self.action(other, csrf, action="stop", timer_id=timer)
        self.assertEqual(303, stopped.status_code)
        self.assertIn("/setup#usage-mode", stopped.headers["Location"])
        self.assertEqual(403, other.get(CLOCK).status_code)
        self.assertEqual(303, self.usage("team", other, csrf).status_code)
