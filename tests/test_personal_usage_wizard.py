"""Public HTTP coverage of the setup choice and the separate project timer."""
import os
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch

from bs4 import BeautifulSoup

from werkzeug.security import generate_password_hash

from app import app, db
from app.project_store import ProjectStore
from app.setup_store import SetupStore
from tests.http_api_fixture import PublicHttpTestCase

SETUP = "/documents/setup"
CLOCK = "/documents/projects/private-clock"
PRIVATE_MANIFEST = "/static/manifest-private-project-clock.webmanifest"



def _timer_snapshot(connection):
    """The read-only clock must even preserve an as-yet uncreated timer table."""
    if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='personal_project_timer'").fetchone() is None:
        return None
    return tuple(tuple(row) for row in connection.execute("SELECT * FROM personal_project_timer ORDER BY id"))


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

    def _assert_private_clock_not_started(self):
        with app.app_context():
            connection = db.get_db()
            table = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE name='personal_project_timer'"
            ).fetchone()
            if table:
                self.assertEqual(0, connection.execute("SELECT COUNT(*) FROM personal_project_timer").fetchone()[0])

    def test_private_install_controls_only_render_on_the_authorized_solo_clock(self):
        inactive = self.client.get(CLOCK, follow_redirects=True)
        self.assertEqual("/documents/setup", inactive.request.path)
        self.assertNotIn(PRIVATE_MANIFEST.encode(), inactive.data)
        self.assertEqual(303, self.usage("solo_projects").status_code)
        page = self.client.get(CLOCK)
        self.assertEqual(200, page.status_code)
        self.assertEqual("private, no-store", page.headers["Cache-Control"])
        dom = BeautifulSoup(page.data, "html.parser")
        self.assertEqual([PRIVATE_MANIFEST], [link["href"] for link in dom.select('link[rel="manifest"]')])
        self.assertIn("Private Projekt-Stempeluhr installieren", dom.select_one("#private-clock-install summary").text)
        button = dom.select_one("#private-clock-install-native")
        self.assertEqual("button", button["type"])
        self.assertIn("hidden", button.attrs)
        for route in ("/documents/dashboard?pwa=private-project-clock", "/funktionen?pwa=private-project-clock"):
            unrelated = self.client.get(route)
            self.assertEqual(200, unrelated.status_code)
            self.assertNotIn(PRIVATE_MANIFEST.encode(), unrelated.data)
            self.assertNotIn(b'private-clock-install-native', unrelated.data)
        self._assert_private_clock_not_started()

    def test_signed_out_private_clock_returns_after_language_selection_and_password(self):
        self.assertEqual(303, self.usage("solo_projects").status_code)
        guest = app.test_client()
        first = guest.get(CLOCK)
        login = "/auth/login?view=project-clock"
        self.assertEqual((302, login), (first.status_code, first.location))
        page = BeautifulSoup(guest.get(login).data, "html.parser")
        self.assertNotIn(PRIVATE_MANIFEST, [item["href"] for item in page.select('link[rel="manifest"]')])
        self.assertIsNone(page.select_one("#private-clock-install"))
        language_form = page.select_one('form:has(button[name="language"][value="en"])')
        self.assertEqual("/auth/language?view=project-clock", language_form["action"])
        changed = guest.post(language_form["action"], data={"language": "en"},
                             headers=self._csrf_headers(guest, login))
        self.assertEqual((302, login), (changed.status_code, changed.location))
        self.assertEqual("en", BeautifulSoup(guest.get(login).data, "html.parser").html["lang"])
        signed = guest.post(login, data={"username": "owner", "password": "test-only-api-password"},
                            headers=self._csrf_headers(guest, login))
        self.assertEqual((302, CLOCK), (signed.status_code, signed.location))
        timer = guest.get(signed.location)
        self.assertEqual(200, timer.status_code)
        self.assertEqual("private, no-store", timer.headers["Cache-Control"])
        self.assertIn(b"Privates Demoprojekt", timer.data)
        heading = BeautifulSoup(timer.data, "html.parser").select_one("main h1")
        self.assertEqual("Private project timer", heading.get_text(strip=True))
        self.assertEqual("no", heading.get("translate"))
        authenticated = BeautifulSoup(timer.data, "html.parser")
        self.assertEqual(PRIVATE_MANIFEST, authenticated.select_one('link[rel="manifest"]')["href"])
        self.assertEqual("Install private project timer", authenticated.select_one("#private-clock-install summary").get_text(strip=True))
        self._assert_private_clock_not_started()

    def test_private_clock_return_does_not_change_default_and_employee_login(self):
        for start, login, target in (
            ("/personnel?pwa=clock", "/auth/login?view=clock", "/personnel?pwa=clock"),
            ("/auth/login?view=unsupported", "/auth/login?view=unsupported", "/"),
        ):
            with self.subTest(start=start):
                guest = app.test_client()
                entry = guest.get(start)
                if start != login:
                    self.assertEqual((302, login), (entry.status_code, entry.location))
                signed = guest.post(login, data={"username": "owner", "password": "test-only-api-password"},
                                    headers=self._csrf_headers(guest, login))
                self.assertEqual((302, target), (signed.status_code, signed.location))
        self._assert_private_clock_not_started()

    @skipUnless(os.environ.get("SIMPLEOFFICE_PRIVATE_CLOCK_LOGIN_BROWSER") == "1",
                "Run via the named private project timer browser acceptance")
    def test_private_clock_bookmark_returns_using_keyboard_after_language_switch(self):
        from threading import Thread

        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        self.assertEqual(303, self.usage("solo_projects").status_code)
        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            origin = f"http://127.0.0.1:{server.server_port}"
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as pw:
                    chromium = pw.chromium.launch()
                    for width in (390, 1280):
                        with self.subTest(width=width), chromium.new_context(
                            viewport={"width": width, "height": 850},
                            # Keep delayed-script interception deterministic across the language redirect.
                            service_workers="block" if width == 1280 else "allow",
                        ) as context:
                            page = context.new_page()
                            if width == 1280:
                                context.route("**/static/js/password_toggle.js*", lambda route: route.abort())
                            page.goto(origin + CLOCK)
                            expect(page).to_have_url(origin + "/auth/login?view=project-clock")
                            language = page.locator('button[name="language"][value="en"]')
                            if not language.is_enabled():
                                page.locator('button[name="language"][value="de"]').press("Enter")
                            language.press("Enter")
                            expect(page.locator("html")).to_have_attribute("lang", "en")
                            expect(page).to_have_url(origin + "/auth/login?view=project-clock")
                            page.locator("#username").fill("owner")
                            password = page.locator("#password")
                            password.fill("test-only-api-password")
                            if width == 1280:
                                # Simulate the deferred enhancement arriving after the password has focus.
                                expect(password).to_be_focused()
                                login_toggle = page.locator("#password + button")
                                expect(login_toggle).to_have_count(0)
                                toggle_js = Path(app.static_folder) / "js/password_toggle.js"
                                page.evaluate(toggle_js.read_text(encoding="utf-8"))
                                expect(login_toggle).to_be_visible()
                                expect(login_toggle).to_have_accessible_name("Show password")
                                expect(password).to_be_focused()
                                page.keyboard.press("Enter")
                            else:
                                password.press("Enter")
                            expect(page).to_have_url(origin + CLOCK)
                            expect(page.get_by_role("heading", name="Private project timer", exact=True)).to_be_visible()
                            expect(page.get_by_role("button", name="Start", exact=True)).to_be_visible()
                            expect(page.locator("link[rel=manifest]")).to_have_attribute("href", PRIVATE_MANIFEST)
                            details = page.locator("#private-clock-install")
                            details.locator("summary").press("Enter")
                            expect(details.get_by_text("This depends on the browser", exact=False)).to_be_visible()
                            # Exercise the optional prompt hook, not actual browser/OS installation.
                            page.wait_for_load_state()
                            page.evaluate("""() => {
                                window.privateClockPromptCalls = 0;
                                const event = new Event("beforeinstallprompt", {cancelable: true});
                                event.prompt = async () => { window.privateClockPromptCalls += 1; };
                                window.dispatchEvent(event);
                            }""")
                            install = details.get_by_role("button", name="Install as an app")
                            expect(install).to_be_visible()
                            install.press("Enter")
                            expect(install).to_be_hidden()
                            expect(details.locator("summary")).to_be_focused()
                            self.assertEqual(1, page.evaluate("window.privateClockPromptCalls"))
            finally:
                server.shutdown()
                thread.join(timeout=5)
        self._assert_private_clock_not_started()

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

    def test_project_detail_opens_clock_with_project_selected_without_starting(self):
        from urllib.parse import parse_qs, urlsplit

        first = self.project["project_id"]
        second = ProjectStore(self.root).create_project({"title": "Zweites Demoprojekt"}, "owner")["project_id"]
        project_page = "/documents/projects/" + first
        self.assertEqual(303, self.usage("solo").status_code)
        self.assertIsNone(BeautifulSoup(self.client.get(project_page).data, "html.parser")
                          .select_one("a[data-private-project-clock]"))
        self.assertEqual(303, self.usage("solo_projects").status_code)
        for lang, label in (("de", "Private Projektzeit öffnen"), ("en", "Open private project time")):
            with self.subTest(lang=lang):
                with self.client.session_transaction() as session:
                    session["simpleoffice_language"] = lang
                page = self.client.get(project_page)
                self.assertEqual(200, page.status_code)
                link = BeautifulSoup(page.data, "html.parser").select_one("a[data-private-project-clock]")
                self.assertIsNotNone(link)
                self.assertEqual(label, link.get_text(strip=True))
                self.assertEqual({"project_id": [first]}, parse_qs(urlsplit(link["href"]).query))
                clock = self.client.get(link["href"])
                self.assertEqual(200, clock.status_code)
                self.assertIn("no-store", clock.headers["Cache-Control"])
                selected = BeautifulSoup(clock.data, "html.parser").select_one("#private-clock-project option[selected]")
                self.assertEqual(first, selected["value"])
                self._assert_private_clock_not_started()
        for query in ({"project_id": "unavailable"}, [("project_id", first), ("project_id", second)]):
            clock = self.client.get(CLOCK, query_string=query)
            self.assertEqual(200, clock.status_code)
            self.assertIsNone(BeautifulSoup(clock.data, "html.parser").select_one("#private-clock-project option[selected]"))
            self._assert_private_clock_not_started()
        self.assertEqual(303, self.action(action="start", project_id=second).status_code)
        with app.app_context():
            running_before = _timer_snapshot(db.get_db())
        for lang, notice in (("de", "Eine andere Projektzeit läuft bereits. Stoppe sie zuerst. Wähle anschließend das gewünschte Projekt und starte es."),
                             ("en", "Another project timer is already running. Stop it first. Then choose the project you want and start it.")):
            with self.subTest(lang=lang):
                with self.client.session_transaction() as session:
                    session["simpleoffice_language"] = lang
                running = self.client.get(CLOCK, query_string={"project_id": first})
                dom = BeautifulSoup(running.data, "html.parser")
                self.assertIsNone(dom.select_one("#private-clock-project"))
                self.assertIn("Zweites Demoprojekt", running.get_data(as_text=True))
                message = dom.select_one("#private-clock-other-active")
                self.assertIsNotNone(message)
                self.assertEqual(notice, message.get_text(strip=True))
                self.assertEqual("no-referrer", running.headers["Referrer-Policy"])
                href = dom.select_one("#private-clock-elapsed a")["href"]
                self.assertEqual(CLOCK, urlsplit(href).path)
                self.assertEqual({"project_id": [first]}, parse_qs(urlsplit(href).query))
                refreshed = self.client.get(href)
                self.assertEqual(200, refreshed.status_code)
                self.assertIn("no-store", refreshed.headers["Cache-Control"])
                self.assertEqual("no-referrer", refreshed.headers["Referrer-Policy"])
                refreshed_dom = BeautifulSoup(refreshed.data, "html.parser")
                self.assertEqual(notice, refreshed_dom.select_one("#private-clock-other-active").get_text(strip=True))
                self.assertIsNone(refreshed_dom.select_one("#private-clock-project"))
                self.assertIn("Zweites Demoprojekt", refreshed.get_data(as_text=True))
                self.assertEqual(CLOCK, refreshed_dom.select_one('input[name="timer_id"]').find_parent("form")["action"])
                with app.app_context():
                    self.assertEqual(running_before, _timer_snapshot(db.get_db()))
                for query in ({}, {"project_id": second}, {"project_id": "unavailable"},
                              [("project_id", first), ("project_id", second)]):
                    neutral = self.client.get(CLOCK, query_string=query)
                    neutral_dom = BeautifulSoup(neutral.data, "html.parser")
                    self.assertIsNone(neutral_dom.select_one("#private-clock-other-active"))
                    self.assertEqual(CLOCK, neutral_dom.select_one("#private-clock-elapsed a")["href"])

        with app.app_context():
            rows = db.get_db().execute("SELECT project_id,stopped FROM personal_project_timer").fetchall()
            self.assertEqual([(second, None)], [tuple(row) for row in rows])

        stop_page = BeautifulSoup(self.client.get(CLOCK, query_string={"project_id": first}).data, "html.parser")
        timer_id = stop_page.select_one('input[name="timer_id"]')["value"]
        stopped = self.client.post(CLOCK + "?project_id=" + first,
                                   data={"action": "stop", "timer_id": timer_id},
                                   headers=self.csrf)
        self.assertEqual(303, stopped.status_code)
        self.assertEqual(CLOCK, stopped.headers["Location"])
        neutral = BeautifulSoup(self.client.get(stopped.headers["Location"]).data, "html.parser")
        self.assertIsNone(neutral.select_one("#private-clock-project option[selected]"))
        self.assertIsNone(neutral.select_one("#private-clock-other-active"))
        with app.app_context():
            self.assertEqual(0, db.get_db().execute(
                "SELECT COUNT(*) FROM personal_project_timer WHERE stopped IS NULL").fetchone()[0])
        reopened = BeautifulSoup(self.client.get(CLOCK, query_string={"project_id": first}).data, "html.parser")
        self.assertEqual(first, reopened.select_one("#private-clock-project option[selected]")["value"])
        with app.app_context():
            self.assertEqual(0, db.get_db().execute(
                "SELECT COUNT(*) FROM personal_project_timer WHERE stopped IS NULL").fetchone()[0])
        self.assertEqual(303, self.action(action="start", project_id=first).status_code)
        with app.app_context():
            active = db.get_db().execute("SELECT project_id FROM personal_project_timer WHERE stopped IS NULL").fetchall()
            self.assertEqual([first], [row["project_id"] for row in active])

    def test_elapsed_snapshot_is_read_only_precise_and_localized(self):
        self.assertEqual(303, self.usage("solo_projects").status_code)
        with patch("app.documents_routes_personal_project_clock.time", return_value=1760000000):
            self.assertEqual(303, self.action(action="start", project_id=self.project["project_id"]).status_code)
        with app.app_context():
            before = tuple(db.get_db().execute("SELECT * FROM personal_project_timer").fetchone())
        for lang, label in (("de", "Laufzeit zum Abruf"), ("en", "Elapsed at page load")):
            with self.client.session_transaction() as session:
                session["simpleoffice_language"] = lang
            for elapsed, expected in ((-1, "0:00:00"), (59, "0:00:59"), (3723, "1:02:03"), (90000, "25:00:00")):
                with self.subTest(lang=lang, elapsed=elapsed):
                    with patch("app.documents_routes_personal_project_clock.time", return_value=1760000000 + elapsed):
                        page = self.client.get(CLOCK)
                    self.assertEqual(200, page.status_code)
                    self.assertIn("no-store", page.headers["Cache-Control"])
                    duration = BeautifulSoup(page.data, "html.parser").select_one("#private-clock-elapsed")
                    self.assertIsNotNone(duration)
                    self.assertIn(label, duration.get_text())
                    self.assertIn(expected, duration.get_text())
        with app.app_context():
            self.assertEqual(before, tuple(db.get_db().execute("SELECT * FROM personal_project_timer").fetchone()))
        with patch("app.documents_routes_personal_project_clock.time", return_value=1760000059):
            self.assertEqual(303, self.action(action="stop", timer_id=str(before[0])).status_code)
        page = self.client.get(CLOCK)
        self.assertIsNone(BeautifulSoup(page.data, "html.parser").select_one("#private-clock-elapsed"))
        self.assertIn(b"0:00:59", page.data)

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
        wanted = ProjectStore(self.root).create_project({"title": "Other synthetic project"}, "owner")["project_id"]
        conflict = BeautifulSoup(other.get(CLOCK, query_string={"project_id": wanted}).data, "html.parser")
        self.assertIsNotNone(conflict.select_one("#private-clock-other-active"))
        refresh_url = conflict.select_one("#private-clock-elapsed a")["href"]
        self.assertEqual(CLOCK + "?project_id=" + wanted, refresh_url)
        with app.app_context():
            connection = db.get_db()
            user = connection.execute("SELECT id FROM user WHERE username=?", ("revoked",)).fetchone()[0]
            timer = str(connection.execute("SELECT id FROM personal_project_timer WHERE user_id=?", (user,)).fetchone()[0])
            connection.execute(
                "INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES(?,?,?,CURRENT_TIMESTAMP)",
                (user, "projects", 0),
            )
            connection.commit()
        index = other.get("/funktionen")
        self.assertEqual("private, no-store", index.headers["Cache-Control"])
        stop_link = BeautifulSoup(index.data, "html.parser").find("a", string="Laufende Projektzeit stoppen")
        self.assertIsNotNone(stop_link)
        self.assertEqual(CLOCK, stop_link["href"])
        self.assertNotIn(b"Privates Demoprojekt", index.data)
        self.assertNotIn(b"Laufende Projektzeit stoppen", self.client.get("/funktionen").data)

        page = other.get(stop_link["href"])
        self.assertEqual(200, page.status_code)
        self.assertIn("Projektzugriff wurde entzogen".encode(), page.data)
        self.assertNotIn(b"Privates Demoprojekt", page.data)
        self.assertNotIn(b"abgeschlossene Messungen", page.data)
        self.assertNotIn(b'id="private-clock-elapsed"', page.data)
        revoked_link = other.get(CLOCK, query_string={"project_id": self.project["project_id"]})
        self.assertEqual("no-referrer", revoked_link.headers["Referrer-Policy"])
        self.assertNotIn(b"id=\"private-clock-other-active\"", revoked_link.data)
        self.assertNotIn(b"Privates Demoprojekt", revoked_link.data)
        stale = other.get(refresh_url)
        self.assertEqual(200, stale.status_code)
        self.assertEqual("no-referrer", stale.headers["Referrer-Policy"])
        self.assertIn("no-store", stale.headers["Cache-Control"])
        self.assertNotIn(b"Privates Demoprojekt", stale.data)
        self.assertNotIn(b"Other synthetic project", stale.data)
        stale_dom = BeautifulSoup(stale.data, "html.parser")
        self.assertIsNone(stale_dom.select_one("#private-clock-elapsed, #private-clock-other-active, #private-clock-project"))
        self.assertEqual(CLOCK, stale_dom.select_one('input[name="timer_id"]').find_parent("form")["action"])
        self.assertIsNone(stale_dom.select_one('form[action="' + CLOCK + '"] input[name="project_id"]'))
        self.assertNotIn(PRIVATE_MANIFEST.encode(), page.data)
        self.assertNotIn(b'private-clock-install', page.data)
        self.assertEqual(403, self.action(other, csrf, **data).status_code)
        self.assertEqual(404, self.action(other, csrf, action="stop", timer_id=str(int(timer) + 1)).status_code)
        stopped = self.action(other, csrf, action="stop", timer_id=timer)
        self.assertEqual(303, stopped.status_code)
        self.assertIn("/setup#usage-mode", stopped.headers["Location"])
        self.assertEqual(403, other.get(CLOCK).status_code)
        self.assertNotIn(b"Laufende Projektzeit stoppen", other.get("/funktionen").data)
        self.assertEqual(303, self.usage("team", other, csrf).status_code)

    @skipUnless(os.environ.get("SIMPLEOFFICE_PRIVATE_CLOCK_INDEX_BROWSER") == "1",
                "Run via the named private timer browser acceptance")
    def test_running_timer_refresh_and_stop_are_separate_keyboard_actions(self):
        from threading import Thread
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        def tab_to(page, target):
            expect(target).to_be_visible()
            for _ in range(120):
                page.keyboard.press("Tab")
                if target.evaluate("(element) => element === document.activeElement"):
                    return
            self.fail("Target was not reachable through the browser's Tab order")

        self.assertEqual(303, self.usage("solo_projects").status_code)
        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            origin = f"http://127.0.0.1:{server.server_port}"
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as pw:
                    browser = pw.chromium.launch()
                    for width, language, refresh_name, stop_name in (
                        (390, "de", "Zeit aktualisieren", "Stoppen"),
                        (1280, "en", "Refresh time", "Stop"),
                    ):
                        with self.subTest(width=width), browser.new_context(
                            viewport={"width": width, "height": 850}, service_workers="block",
                        ) as context:
                            with self.client.session_transaction() as session:
                                session["simpleoffice_language"] = language
                            with patch("app.documents_routes_personal_project_clock.time", return_value=1760000000):
                                self.assertEqual(303, self.action(action="start", project_id=self.project["project_id"]).status_code)
                            with app.app_context():
                                old = tuple(db.get_db().execute(
                                    "SELECT * FROM personal_project_timer WHERE stopped IS NULL"
                                ).fetchone())
                            cookie = self.client.get_cookie(app.config.get("SESSION_COOKIE_NAME", "session"))
                            context.add_cookies([{"name": cookie.key, "value": cookie.value, "url": origin}])
                            page = context.new_page()
                            writes = []
                            page.on("request", lambda request: writes.append(request.url)
                                    if request.method == "POST" and request.url == origin + CLOCK else None)
                            with patch("app.documents_routes_personal_project_clock.time", return_value=1760000059):
                                result = page.goto(origin + CLOCK)
                                self.assertIn("no-store", result.headers.get("cache-control", ""))
                                expect(page.locator("#private-clock-elapsed")).to_contain_text("0:00:59")
                            link = page.get_by_role("link", name=refresh_name, exact=True)
                            tab_to(page, link)
                            with patch("app.documents_routes_personal_project_clock.time", return_value=1760000060):
                                page.keyboard.press("Enter")
                                expect(page.locator("#private-clock-elapsed")).to_contain_text("0:01:00")
                            self.assertEqual([], writes)
                            with app.app_context():
                                self.assertEqual(old, tuple(db.get_db().execute(
                                    "SELECT * FROM personal_project_timer WHERE stopped IS NULL"
                                ).fetchone()))
                            stop = page.get_by_role("button", name=stop_name, exact=True)
                            tab_to(page, stop)
                            with patch("app.documents_routes_personal_project_clock.time", return_value=1760000060):
                                page.keyboard.press("Enter")
                                expect(page.locator("#private-clock-elapsed")).to_have_count(0)
                                expect(page.locator("#main-content")).to_contain_text("0:01:00")
                            self.assertEqual([origin + CLOCK], writes)
                            with app.app_context():
                                row = db.get_db().execute(
                                    "SELECT stopped FROM personal_project_timer WHERE id=?", (old[0],)
                                ).fetchone()
                                self.assertEqual(1760000060, row["stopped"])
            finally:
                server.shutdown()
                thread.join(timeout=5)

    @skipUnless(os.environ.get("SIMPLEOFFICE_PRIVATE_CLOCK_INDEX_BROWSER") == "1",
                "Run via the named private timer browser acceptance")
    def test_project_link_preselects_without_starting_or_replacing_timer(self):
        from threading import Thread
        from urllib.parse import urlsplit
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        def tab_to(page, target):
            expect(target).to_be_visible()
            for _ in range(120):
                page.keyboard.press("Tab")
                if target.evaluate("(element) => element === document.activeElement"):
                    return
            self.fail("Project timer action is not reachable through sequential keyboard navigation")

        def check_action_width(target, width):
            expect(target).to_be_visible()
            box = target.bounding_box()
            self.assertIsNotNone(box)
            self.assertGreaterEqual(box["x"], -1)
            self.assertLessEqual(box["x"] + box["width"], width + 1)
            self.assertTrue(target.evaluate(
                "(element) => {const grid = element.closest('.project-quick-actions'); "
                "return grid !== null && grid.scrollWidth <= grid.clientWidth + 1;}"))

        first = self.project["project_id"]
        second = ProjectStore(self.root).create_project({"title": "Second fixture"}, "owner")["project_id"]
        project_page = "/documents/projects/" + first
        self.assertEqual(303, self.usage("solo_projects").status_code)
        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            origin = f"http://127.0.0.1:{server.server_port}"
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as pw:
                    browser = pw.chromium.launch()
                    try:
                        for width, language, link_name, start_name, stop_name in (
                            (390, "de", "Private Projektzeit öffnen", "Starten", "Stoppen"),
                            (1280, "en", "Open private project time", "Start", "Stop"),
                        ):
                            with self.subTest(width=width), browser.new_context(
                                viewport={"width": width, "height": 850}, service_workers="block",
                            ) as context:
                                with self.client.session_transaction() as state:
                                    state["simpleoffice_language"] = language
                                cookie = self.client.get_cookie(app.config.get("SESSION_COOKIE_NAME", "session"))
                                context.add_cookies([{"name": cookie.key, "value": cookie.value, "url": origin}])
                                page = context.new_page()
                                writes = []
                                page.on("request", lambda request: writes.append(request.url)
                                        if request.method == "POST" and urlsplit(request.url).path == CLOCK else None)
                                with app.app_context():
                                    before = _timer_snapshot(db.get_db())
                                page.goto(origin + project_page)
                                link = page.get_by_role("link", name=link_name, exact=True)
                                tab_to(page, link)
                                check_action_width(link, width)
                                expect(link).to_be_focused()
                                page.keyboard.press("Enter")
                                expect(page.locator("#private-clock-project")).to_have_value(first)
                                self.assertEqual([], writes)
                                with app.app_context():
                                    self.assertEqual(before, _timer_snapshot(db.get_db()))
                                self.assertEqual(303, self.action(action="start", project_id=second).status_code)
                                page.goto(origin + project_page)
                                link = page.get_by_role("link", name=link_name, exact=True)
                                tab_to(page, link)
                                check_action_width(link, width)
                                page.keyboard.press("Enter")
                                expect(page.locator("#private-clock-other-active")).to_be_visible()
                                expect(page.locator("#private-clock-project")).to_have_count(0)
                                self.assertEqual([], writes)
                                with app.app_context():
                                    active = db.get_db().execute(
                                        "SELECT project_id FROM personal_project_timer WHERE stopped IS NULL").fetchall()
                                    self.assertEqual([second], [row["project_id"] for row in active])
                                    before_refresh = _timer_snapshot(db.get_db())
                                    started = db.get_db().execute(
                                        "SELECT started FROM personal_project_timer WHERE stopped IS NULL").fetchone()[0]
                                refresh_name = "Zeit aktualisieren" if language == "de" else "Refresh time"
                                refresh = page.get_by_role("link", name=refresh_name, exact=True)
                                expect(refresh).to_have_attribute("href", CLOCK + "?project_id=" + first)
                                tab_to(page, refresh)
                                expect(refresh).to_be_focused()
                                with patch("app.documents_routes_personal_project_clock.time", return_value=started + 60):
                                    with page.expect_response(lambda response: response.request.method == "GET"
                                                              and urlsplit(response.url).path == CLOCK
                                                              and urlsplit(response.url).query == "project_id=" + first):
                                        page.keyboard.press("Enter")
                                    expect(page.locator("#private-clock-elapsed")).to_contain_text("0:01:00")
                                    expect(page.locator("#private-clock-other-active")).to_be_visible()
                                expect(page.locator("#private-clock-project")).to_have_count(0)
                                self.assertEqual([], writes)
                                with app.app_context():
                                    self.assertEqual(before_refresh, _timer_snapshot(db.get_db()))
                                stop = page.get_by_role("button", name=stop_name, exact=True)
                                expect(stop.locator("xpath=ancestor::form")).to_have_attribute("action", CLOCK)
                                tab_to(page, stop)
                                page.keyboard.press("Enter")
                                expect(page).to_have_url(origin + CLOCK)
                                expect(page.locator("#private-clock-project")).to_have_value("")
                                self.assertEqual(1, len(writes))
                                page.goto(origin + project_page)
                                link = page.get_by_role("link", name=link_name, exact=True)
                                tab_to(page, link)
                                check_action_width(link, width)
                                page.keyboard.press("Enter")
                                expect(page.locator("#private-clock-project")).to_have_value(first)
                                self.assertEqual(1, len(writes))
                                tab_to(page, page.get_by_role("button", name=start_name, exact=True))
                                page.keyboard.press("Enter")
                                expect(page.locator("#private-clock-elapsed")).to_be_visible()
                                self.assertEqual(2, len(writes))
                                with app.app_context():
                                    active = db.get_db().execute(
                                        "SELECT project_id FROM personal_project_timer WHERE stopped IS NULL").fetchall()
                                    self.assertEqual([first], [row["project_id"] for row in active])
                                tab_to(page, page.get_by_role("button", name=stop_name, exact=True))
                                page.keyboard.press("Enter")
                                expect(page.locator("#private-clock-project")).to_have_value("")
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join(timeout=5)

    def _revoked_timer_browser_identity(self, viewport_width):
        account = app.test_client()
        username = f"browser-revoked-{viewport_width}"
        with app.app_context():
            connection = db.get_db()
            connection.execute(
                "INSERT INTO user(username,password,created_at,updated_at) VALUES(?,?,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                (username, generate_password_hash("test-only-api-password")),
            )
            connection.commit()
        self._login(account, username)
        with account.session_transaction() as session:
            session["simpleoffice_language"] = "de"
        csrf = self._csrf_headers(account, SETUP)
        self.assertEqual(303, self.usage("solo_projects", account, csrf).status_code)
        self.assertEqual(303, self.action(
            account, csrf, action="start", project_id=self.project["project_id"]
        ).status_code)
        with app.app_context():
            connection = db.get_db()
            user_id = connection.execute(
                "SELECT id FROM user WHERE username=?", (username,)
            ).fetchone()[0]
            connection.execute(
                "INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES(?,?,?,CURRENT_TIMESTAMP)",
                (user_id, "projects", 0),
            )
            connection.commit()
        cookie = account.get_cookie(app.config.get("SESSION_COOKIE_NAME", "session"))
        self.assertIsNotNone(cookie)
        return cookie

    @skipUnless(os.environ.get("SIMPLEOFFICE_PRIVATE_CLOCK_INDEX_BROWSER") == "1",
                "Run via the named private timer index browser acceptance")
    def test_revoked_timer_owner_can_reach_stop_link_with_keyboard_on_mobile_and_desktop(self):
        from threading import Thread

        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        def tab_to(page, target):
            expect(target).to_be_visible()
            for _ in range(120):
                page.keyboard.press("Tab")
                if target.evaluate("(element) => element === document.activeElement"):
                    return
            self.fail("Target was not reachable through the browser's Tab order")

        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            origin = f"http://127.0.0.1:{server.server_port}"
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as pw:
                    browser = pw.chromium.launch()
                    for width in (390, 1280):
                        with self.subTest(width=width), browser.new_context(
                            viewport={"width": width, "height": 850},
                        ) as context:
                            cookie = self._revoked_timer_browser_identity(width)
                            context.add_cookies([{
                                "name": cookie.key, "value": cookie.value, "url": origin,
                            }])
                            page = context.new_page()
                            response = page.goto(origin + "/funktionen")
                            self.assertIsNotNone(response)
                            self.assertIn("no-store", response.headers.get("cache-control", ""))
                            stop_link = page.get_by_role(
                                "link", name="Laufende Projektzeit stoppen", exact=True
                            )
                            tab_to(page, stop_link)
                            page.keyboard.press("Enter")
                            expect(page).to_have_url(origin + CLOCK)
                            expect(page.get_by_role("status")).to_contain_text(
                                "Projektzugriff wurde entzogen"
                            )
                            self.assertNotIn("Privates Demoprojekt", page.locator("body").inner_text())

                            stop_button = page.get_by_role("button", name="Stoppen", exact=True)
                            tab_to(page, stop_button)
                            page.keyboard.press("Enter")
                            expect(page).to_have_url(origin + SETUP + "#usage-mode")
                            page.goto(origin + "/funktionen")
                            expect(stop_link).to_have_count(0)
            finally:
                server.shutdown()
                thread.join(timeout=5)
