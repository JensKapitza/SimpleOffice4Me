import os
import tempfile
from threading import Thread
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from pathlib import Path

from app import app
from app import db as database


class PersonnelGuidedClockTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.saved = {key: app.config.get(key) for key in ("DATABASE", "DOCUMENT_ROOT", "TESTING")}
        app.config.update(TESTING=True, DATABASE=str(root / "users.sqlite"), DOCUMENT_ROOT=str(root / "docs"))
        with app.app_context():
            database.ensure_auth_database()
        self.client = app.test_client()
        self.client.post("/auth/register", data={"username": "jens", "password": "sicheres-passwort"})
        self.client.post("/auth/login", data={"username": "jens", "password": "sicheres-passwort"})

    def tearDown(self):
        app.config.update(self.saved)
        self.temp.cleanup()

    def _page(self):
        response = self.client.get("/personnel")
        self.assertEqual(200, response.status_code)
        return response.data

    def test_clock_only_shows_valid_next_steps_in_plain_language(self):
        page = self._page()
        self.assertIn(b"Noch nicht eingestempelt", page)
        self.assertIn(b"/personnel/punch/clock_in", page)
        self.assertNotIn(b"/personnel/punch/break_start", page)
        self.assertNotIn(b"Aktueller Status: clock_", page)

        self.assertEqual(302, self.client.post("/personnel/punch/clock_in").status_code)
        page = self._page()
        self.assertIn(b"Arbeitszeit l\xc3\xa4uft", page)
        self.assertIn(b"/personnel/punch/break_start", page)
        self.assertIn(b"/personnel/punch/clock_out", page)
        self.assertNotIn(b"/personnel/punch/clock_in", page)
        self.assertNotIn(b"/personnel/punch/break_end", page)

        self.assertEqual(302, self.client.post("/personnel/punch/break_start").status_code)
        page = self._page()
        self.assertIn(b"Pause l\xc3\xa4uft", page)
        self.assertIn(b"/personnel/punch/break_end", page)
        self.assertNotIn(b"/personnel/punch/clock_out", page)
        self.assertNotIn(b"/personnel/punch/break_start", page)

        self.assertEqual(302, self.client.post("/personnel/punch/break_end").status_code)
        page = self._page()
        self.assertIn(b"Arbeitszeit l\xc3\xa4uft wieder", page)
        self.assertIn(b"/personnel/punch/break_start", page)
        self.assertIn(b"/personnel/punch/clock_out", page)
        self.assertNotIn(b"/personnel/punch/break_end", page)

        self.assertEqual(302, self.client.post("/personnel/punch/clock_out").status_code)
        page = self._page()
        self.assertIn(b"Ausgestempelt", page)
        self.assertIn(b"/personnel/punch/clock_in", page)
        self.assertNotIn(b"/personnel/punch/break_start", page)
        self.assertNotIn(b"/personnel/punch/break_end", page)
        self.assertNotIn(b"/personnel/punch/clock_out", page)

    def test_focused_clock_punch_keeps_context_and_full_page_data(self):
        page = self.client.get("/personnel?pwa=clock")
        self.assertEqual(200, page.status_code)
        self.assertTrue(page.cache_control.private)
        self.assertTrue(page.cache_control.no_store)
        self.assertIn(b'Stempeluhr', page.data)
        self.assertIn(b'/personnel/punch/clock_in?pwa=clock', page.data)
        self.assertNotIn(b'Arbeitszeiten-Kalender', page.data)
        self.assertNotIn(b'Personalplanung</h1>', page.data)
        for marker in (b'data-web-export-toolbar', b'data-mobile-bar', b'data-mobile-fab'):
            self.assertNotIn(marker, page.data)
            self.assertIn(marker, self._page())
        self.assertNotIn(b'data-v3-search-open', page.data)
        self.assertIn(b'id="network-offline-banner"', page.data)
        self.assertIn(b'id="pwa-update-banner"', page.data)
        self.assertIn(b'Zu SimpleOffice', page.data)
        response = self.client.post("/personnel/punch/clock_in?pwa=clock", follow_redirects=True)
        self.assertIn(b'Arbeitszeit l\xc3\xa4uft', response.data)
        self.assertIn(b'Letzte Buchung:', response.data)
        self.assertIn(b'/personnel/punch/break_start?pwa=clock', response.data)
        self.assertIn(b'Arbeitszeit l\xc3\xa4uft', self._page())
        self.assertIn(b'/personnel/punch/break_start"', self._page())
        self.client.post("/personnel/punch/clock_in?pwa=clock")
        with app.app_context():
            self.assertEqual(1, database.get_db().execute("SELECT COUNT(*) FROM employee_punch").fetchone()[0])

    def test_clock_forms_include_a_session_bound_csrf_token_without_javascript(self):
        from bs4 import BeautifulSoup
        from urllib.parse import urlsplit

        saved = app.config.get("TEST_CSRF_PROTECTION")
        self.addCleanup(app.config.update, TEST_CSRF_PROTECTION=saved)
        app.config["TEST_CSRF_PROTECTION"] = True
        for path in ("/personnel", "/personnel?pwa=clock"):
            with self.subTest(path=path):
                page = self.client.get(path)
                self.assertEqual(200, page.status_code)
                form = BeautifulSoup(page.data, "html.parser").select_one(
                    'form[action^="/personnel/punch/clock_in"]',
                )
                self.assertIsNotNone(form)
                token = form.select_one('input[type="hidden"][name="_csrf_token"]')
                self.assertIsNotNone(token)
                with self.client.session_transaction() as state:
                    self.assertEqual(state["_csrf_token"], token["value"])
                target = form["action"]
                self.assertEqual("/personnel/punch/clock_in", urlsplit(target).path)

        self.assertEqual(403, self.client.post(target).status_code)
        response = self.client.post(target, data={"_csrf_token": token["value"]}, follow_redirects=True)
        self.assertEqual(200, response.status_code)
        self.assertIn("Arbeitszeit läuft".encode(), response.data)
        with app.app_context():
            punches = database.get_db().execute("SELECT action FROM employee_punch").fetchall()
            self.assertEqual(["clock_in"], [row["action"] for row in punches])

    @unittest.skipUnless(os.getenv("SIMPLEOFFICE_PERSONNEL_BROWSER") == "1", "Chromium personnel gate")
    def test_focused_clock_at_mobile_width_returns_and_punches_by_keyboard(self):
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        # Exercise the real session cookie and CSRF middleware, not a bypassed test POST.
        app.config["TESTING"] = False
        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                origin = f"http://127.0.0.1:{server.server_port}"
                clock_path = f"{origin}/personnel?pwa=clock"
                with sync_playwright() as runtime, runtime.chromium.launch() as browser:
                    context = browser.new_context(
                        viewport={"width": 360, "height": 740},
                        locale="de-DE", is_mobile=True, has_touch=True, service_workers="block",
                    )
                    context.route("**/*", lambda route: route.continue_()
                                  if route.request.url.startswith(origin + "/") else route.abort())
                    page = context.new_page()
                    page.goto(clock_path)
                    login_url = f"{origin}/auth/login?view=clock"
                    expect(page).to_have_url(login_url)
                    for language in ("en", "de"):
                        if page.locator("html").get_attribute("lang") == language:
                            continue
                        page.locator(f'button[name="language"][value="{language}"]').press("Enter")
                        expect(page).to_have_url(login_url)
                        expect(page.locator("html")).to_have_attribute("lang", language)
                    page.locator("#username").fill("jens")
                    page.locator("#password").fill("sicheres-passwort")
                    page.locator('form').filter(has=page.locator("#password")).locator('button[type="submit"]').press("Enter")
                    expect(page).to_have_url(clock_path)
                    expect(page.get_by_role("heading", name="Stempeluhr")).to_be_visible()
                    expect(page.locator('link[rel="manifest"]')).to_have_attribute("href", "/static/manifest-clock.webmanifest")
                    for marker in ("data-web-export-toolbar", "data-mobile-bar", "data-mobile-fab", "data-v3-search-open"):
                        expect(page.locator(f"[{marker}]")).to_have_count(0)
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
                    button = page.get_by_role("button", name="Kommen", exact=True)
                    expect(button).to_be_in_viewport()
                    with page.expect_response(
                        lambda response: response.request.method == "POST"
                        and response.url == f"{origin}/personnel/punch/clock_in?pwa=clock"
                    ) as punched:
                        button.press("Enter")
                    self.assertEqual(302, punched.value.status, "Clock punch must redirect after the POST")
                    expect(page.get_by_text("Arbeitszeit läuft", exact=True)).to_be_visible()
                    expect(page).to_have_url(clock_path)
                    page.goto(f"{origin}/personnel")
                    expect(page.get_by_text("Arbeitszeit läuft", exact=True)).to_be_visible()
                    expect(page.locator("[data-mobile-bar]")).to_have_count(1)
                    with app.app_context():
                        punches = database.get_db().execute("SELECT action FROM employee_punch").fetchall()
                        self.assertEqual(["clock_in"], [row["action"] for row in punches])
            finally:
                server.shutdown()
                thread.join(timeout=5)

    @unittest.skipUnless(os.getenv("SIMPLEOFFICE_PERSONNEL_BROWSER") == "1", "Chromium personnel gate")
    def test_overnight_clock_shows_month_freeze_and_returns_to_keyboard_checkout(self):
        from datetime import datetime
        from unittest.mock import patch
        from zoneinfo import ZoneInfo
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        zone = ZoneInfo("Europe/Berlin")
        check_in = datetime(2026, 11, 30, 23, 55, tzinfo=zone)
        check_out = datetime(2026, 12, 1, 0, 5, tzinfo=zone)
        # Loading the dashboard can freeze a prior month; the fixture must not use the runner clock.
        with patch("app.personnel._local_now", return_value=check_in), patch(
            "app.personnel._personnel_timezone", return_value=zone,
        ):
            self._page()
        app.config["TESTING"] = False
        with app.app_context():
            db = database.get_db()
            employee = db.execute("SELECT id FROM employee LIMIT 1").fetchone()[0]
            user = db.execute("SELECT id FROM user WHERE username=?", ("jens",)).fetchone()[0]
            db.execute("INSERT INTO employee_punch(employee_id,action,occurred_at,recorded_by) VALUES(?,?,?,?)",
                       (employee, "clock_in", check_in.astimezone(ZoneInfo("UTC")).isoformat(), user))
            db.execute(
                "INSERT INTO employee_month_close(employee_id,month,work_minutes,break_minutes,closed_at) "
                "VALUES(?,?,?,?,?)", (employee, "2026-11", 0, 0, "2026-12-01T04:00:00+00:00"),
            )
            db.commit()
        cookie = self.client.get_cookie(app.config.get("SESSION_COOKIE_NAME", "session"))
        self.assertIsNotNone(cookie)
        with patch("app.personnel._local_now", return_value=check_out), patch(
            "app.personnel._personnel_timezone", return_value=zone,
        ), patch("app.personnel.utc_now", return_value=check_out.astimezone(ZoneInfo("UTC")).isoformat()), \
                make_server("127.0.0.1", 0, app, threaded=True) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                origin = f"http://127.0.0.1:{server.server_port}"
                clock_path = f"{origin}/personnel?pwa=clock"
                with sync_playwright() as runtime, runtime.chromium.launch() as browser:
                    contexts = []
                    try:
                        for width in (390, 1280):
                            context = browser.new_context(viewport={"width": width, "height": 760},
                                                          locale="de-DE", service_workers="block")
                            contexts.append(context)
                            context.route("**/*", lambda route: route.continue_()
                                          if route.request.url.startswith(origin + "/") else route.abort())
                            context.add_cookies([{"name": cookie.key, "value": cookie.value, "url": origin}])
                            page = context.new_page()
                            page.goto(clock_path)
                            expect(page).to_have_url(clock_path)
                            main = page.locator("#main-content")
                            expect(main.locator("time[datetime]")).to_contain_text("30.11.2026 um 23:55")
                            expect(main.get_by_role("status")).to_contain_text("Personalverwaltung")
                            expect(main.get_by_role("button", name="Gehen", exact=True)).to_have_count(0)
                            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
                        # Remove only the synthetic freeze to exercise the other presentation.
                        with app.app_context():
                            db = database.get_db()
                            db.execute("DELETE FROM employee_month_close WHERE employee_id=? AND month=?",
                                       (employee, "2026-11"))
                            db.commit()
                        for context in contexts:
                            page = context.pages[0]
                            page.reload()
                            button = page.get_by_role("button", name="Gehen", exact=True)
                            expect(button).to_be_in_viewport()
                        mobile = contexts[0].pages[0]
                        button = mobile.get_by_role("button", name="Gehen", exact=True)
                        for _ in range(20):
                            mobile.keyboard.press("Tab")
                            if button.evaluate("(element) => element === document.activeElement"):
                                break
                        expect(button).to_be_focused()
                        mobile.keyboard.press("Enter")
                        expect(mobile.get_by_text("Ausgestempelt", exact=True)).to_be_visible()
                    finally:
                        for context in contexts:
                            context.close()
            finally:
                server.shutdown()
                thread.join(timeout=5)
        with app.app_context():
            db = database.get_db()
            self.assertEqual(["clock_in", "clock_out"], [row[0] for row in db.execute(
                "SELECT action FROM employee_punch ORDER BY id"
            )])

    def test_account_without_employee_gets_only_the_clock_notice(self):
        self._page()
        newcomer = self.client
        newcomer.post("/auth/register", data={"username": "clockunlinked", "password": "sicheres-passwort"})
        newcomer.post("/auth/login", data={"username": "clockunlinked", "password": "sicheres-passwort"})
        denied = newcomer.get("/personnel?pwa=clock")
        self.assertEqual(403, denied.status_code)
        self.assertTrue(denied.cache_control.private)
        self.assertTrue(denied.cache_control.no_store)
        self.assertIn(b'kein aktives Mitarbeiterprofil', denied.data)
        self.assertIn('Bitte deine Personalverwaltung, das Mitarbeiterprofil zu prüfen.'.encode(), denied.data)
        for marker in (b'data-web-export-toolbar', b'data-mobile-bar', b'data-mobile-fab', b'/personnel/punch/'):
            self.assertNotIn(marker, denied.data)
        self.assertIn(b'Zu SimpleOffice', denied.data)

    def test_existing_clock_session_cannot_punch_after_employee_deactivation(self):
        self._page()  # Initialize Personnel using the original fixture admin.
        employee_client = app.test_client()
        credentials = {"username": "clockemployee", "password": "clock-employee-test-only"}
        from app.password_security import hash_password
        with app.app_context():
            db = database.get_db()
            stamp = "2026-01-01T00:00:00Z"
            db.execute(
                "INSERT INTO user(username,password,created_at,updated_at) VALUES(?,?,?,?)",
                (credentials["username"], hash_password(credentials["password"]), stamp, stamp),
            )
            user = db.execute("SELECT id,is_admin FROM user WHERE username=?", (credentials["username"],)).fetchone()
            self.assertIsNotNone(user)
            self.assertFalse(user["is_admin"])  # Admins have a separate auto-provisioning policy.
            cursor = db.execute(
                "INSERT INTO employee(contact_id,user_id,created_at,updated_at) VALUES(?,?,?,?)",
                ("clock-employee-fixture", user["id"], stamp, stamp),
            )
            employee_id = cursor.lastrowid
            db.commit()
        self.assertEqual(302, employee_client.post("/auth/login", data=credentials).status_code)
        self.assertEqual(200, employee_client.get('/personnel?pwa=clock').status_code)
        self.assertEqual(302, employee_client.post('/personnel/punch/clock_in?pwa=clock').status_code)
        with app.app_context():
            db = database.get_db()
            db.execute('UPDATE employee SET active=0 WHERE id=?', (employee_id,))
            db.commit()

        denied = employee_client.get('/personnel?pwa=clock')
        self.assertEqual(403, denied.status_code)
        self.assertTrue(denied.cache_control.no_store)
        for path in ('/personnel/punch/clock_out?pwa=clock', '/personnel/punch/clock_out'):
            with self.subTest(path=path):
                self.assertEqual(403, employee_client.post(path).status_code)

        with app.app_context():
            rows = database.get_db().execute('SELECT action FROM employee_punch ORDER BY id').fetchall()
        self.assertEqual(['clock_in'], [row['action'] for row in rows])

    def test_two_clock_views_share_one_concurrent_punch(self):
        second = app.test_client()
        self.assertEqual(302, second.post("/auth/login", data={
            "username": "jens", "password": "sicheres-passwort",
        }).status_code)
        ready = Barrier(2)

        def post(client, route):
            ready.wait(timeout=5)
            return client.post(route).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            focused = pool.submit(post, self.client, "/personnel/punch/clock_in?pwa=clock")
            full = pool.submit(post, second, "/personnel/punch/clock_in")
            self.assertEqual([302, 302], [focused.result(timeout=15), full.result(timeout=15)])
        with app.app_context():
            punches = database.get_db().execute("SELECT action FROM employee_punch").fetchall()
            self.assertEqual(["clock_in"], [row["action"] for row in punches])

    def test_focused_clock_returns_after_normal_sign_in_but_not_to_arbitrary_url(self):
        with self.client.session_transaction() as session:
            session.clear()
        denied = self.client.get("/personnel?pwa=clock")
        self.assertTrue(denied.location.endswith("/auth/login?view=clock"))
        self.assertTrue(denied.cache_control.no_store)
        result = self.client.post(denied.location, data={"username": "jens", "password": "sicheres-passwort"})
        self.assertTrue(result.location.endswith("/personnel?pwa=clock"))
        result = self.client.post("/auth/login?view=https://example.invalid", data={
            "username": "jens", "password": "sicheres-passwort",
        })
        self.assertEqual("/", result.location)

    def test_backend_rejects_an_action_that_is_not_the_next_valid_step(self):
        self._page()
        self.client.post("/personnel/punch/clock_in")
        self.client.post("/personnel/punch/break_start")
        response = self.client.post("/personnel/punch/clock_out", follow_redirects=True)
        self.assertEqual(200, response.status_code)
        self.assertIn(b"Diese Buchung passt nicht zum aktuellen Stempelstatus", response.data)
        with app.app_context():
            actions = [
                row["action"]
                for row in database.get_db().execute("SELECT action FROM employee_punch ORDER BY id").fetchall()
            ]
        self.assertEqual(["clock_in", "break_start"], actions)


if __name__ == "__main__":
    unittest.main()
