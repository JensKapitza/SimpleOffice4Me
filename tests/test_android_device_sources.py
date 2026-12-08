"""HTTP coverage of the real APK preview launch and session authorization path."""
from pathlib import Path
from xml.etree import ElementTree

from app import app
from app.calendar_collections import CalendarCollections
from app.db import get_db
from tests.http_api_fixture import CsrfMetadata, PublicHttpTestCase


ORIGIN = "http://127.0.0.1:8765"
PAGE = "/android/device-sources/"
APK = {"User-Agent": "Test Browser SimpleOffice4Me-Android/1"}
MANIFEST = Path(__file__).resolve().parents[1] / "android/apk/app/src/main/AndroidManifest.xml"
ANDROID_NS = "{http://schemas.android.com/apk/res/android}"


class AndroidDeviceSourceTests(PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        self.mobile = app.test_client()
        self.signed_in()

    def signed_in(self):
        page = self.mobile.get("/auth/login", base_url=ORIGIN, headers=APK)
        form = CsrfMetadata()
        form.feed(page.get_data(as_text=True))
        login = self.mobile.post(
            "/auth/login", base_url=ORIGIN, headers={**APK, "X-CSRF-Token": form.token},
            data={"username": "owner", "password": "test-only-api-password"},
        )
        self.assertEqual(302, login.status_code)

    def gate(self, source, *, token=True, headers=None, client=None, data=None):
        client = self.mobile if client is None else client
        token_header = {}
        if token:
            page = client.get(PAGE, base_url=ORIGIN, headers=APK)
            self.assertEqual(200, page.status_code)
            parser = CsrfMetadata()
            parser.feed(page.get_data(as_text=True))
            token_header = {"X-CSRF-Token": parser.token}
        return client.post(PAGE + "authorize/" + source, base_url=ORIGIN,
                           headers={**APK, **token_header, **(headers or {})}, data=data)

    def test_apk_page_and_preflight_use_real_logged_in_session_but_never_return_records(self):
        page = self.mobile.get(PAGE, base_url=ORIGIN, headers=APK)
        self.assertEqual(200, page.status_code)
        self.assertEqual("no-store", page.headers["Cache-Control"])
        self.assertIn(b'data-managed-sync-status role="status" aria-live="polite" aria-atomic="true"', page.data)
        self.assertIn(b'id="managed-sync-directions"', page.data)
        self.assertIn(b'id="managed-sync-contact-directions"', page.data)
        self.assertIn(b'id="managed-sync-calendar-directions"', page.data)
        self.assertRegex(page.get_data(as_text=True), r"Review updates|Änderungen prüfen")
        self.assertNotRegex(page.get_data(as_text=True), r"choose Compare|wähle Vergleichen")
        self.assertRegex(page.get_data(as_text=True), r"without an Android account|ohne Android-Konto")
        self.assertRegex(page.get_data(as_text=True), r"only the title|nur der Titel")
        self.assertNotIn(b'Changes to existing entries are not synchronized in both directions.', page.data)
        self.assertNotIn(b'Bestehende Eintr\xc3\xa4ge werden noch nicht in beide Richtungen abgeglichen.', page.data)
        for source in ("calendar", "contacts"):
            self.assertIn(f'data-device-source="{source}" disabled', page.get_data(as_text=True))
            response = self.gate(source)
            self.assertEqual(204, response.status_code)
            self.assertEqual(b"", response.data)
            self.assertEqual("no-store", response.headers["Cache-Control"])

    def test_calendar_selection_only_enables_preview_when_ready_and_in_range(self):
        import importlib.util
        import re
        from threading import Thread
        from werkzeug.serving import make_server

        if importlib.util.find_spec("playwright") is None:
            self.skipTest("Install the web-export extra and Playwright Chromium")
        from playwright.sync_api import Error, expect, sync_playwright

        with app.app_context():
            calendars = CalendarCollections(app.config["DOCUMENT_ROOT"])
            for number in range(9):
                calendars.create(f"Calendar fixture {number}", "owner")
            calendars.create("Sitzungen", "owner", calendar_id="team-sitzungen")
            calendars.create("sitzungen", "owner", calendar_id="intern-sitzungen")
        name = app.config["SESSION_COOKIE_NAME"]
        cookie = self.mobile.get_cookie(name, domain="127.0.0.1")

        def embedded_origin(environ, start_response):
            environ["HTTP_HOST"] = "127.0.0.1:8765"
            return app(environ, start_response)

        with sync_playwright() as runtime:
            try:
                browser = runtime.chromium.launch()
            except Error as exc:
                if "Executable doesn't exist" in str(exc):
                    self.skipTest("Install Playwright Chromium")
                raise
            with make_server("127.0.0.1", 0, embedded_origin, threaded=True) as server:
                worker = Thread(target=server.serve_forever, daemon=True)
                worker.start()
                try:
                    origin = f"http://127.0.0.1:{server.server_port}"
                    session = browser.new_context(user_agent=APK["User-Agent"], service_workers="block")
                    session.add_cookies([{"name": name, "value": cookie.value, "url": origin}])
                    page = session.new_page()
                    calls = []
                    page.on("request", lambda r: calls.append(r.method) if PAGE + "managed/" in r.url else None)
                    self.assertEqual(200, page.goto(origin + PAGE).status)
                    chosen = page.locator("[data-managed-calendar]")
                    preview = page.locator('[data-managed-source="calendar"]')
                    status = page.locator("#managed-calendar-selection")
                    expect(status).to_contain_text(re.compile(r"Choose at least one|mindestens einen"))
                    expect(preview).to_be_disabled()
                    chosen.first.check()
                    expect(preview).to_be_disabled()
                    # A plain browser cannot load the Java bridge. Signal only
                    # its readiness and exercise the actual app selection UI.
                    page.evaluate("window.dispatchEvent(new Event('simpleoffice:device-sync-ready'))")
                    expect(preview).to_be_enabled()
                    expect(status).to_contain_text(re.compile(r"1 selected|1 von"))
                    for idx in range(1, 8):
                        chosen.nth(idx).check()
                    expect(preview).to_be_enabled()
                    chosen.nth(8).check()
                    expect(preview).to_be_disabled()
                    expect(status).to_contain_text(re.compile(r"at most 8|höchstens 8"))
                    chosen.nth(8).uncheck()
                    expect(preview).to_be_enabled()
                    for idx in range(8):
                        chosen.nth(idx).uncheck()
                    expect(preview).to_be_disabled()
                    expect(status).to_contain_text(re.compile(r"Choose at least one|mindestens einen"))
                    items = [page.locator(f'[data-managed-calendar][data-calendar-label="Calendar fixture {idx}"]')
                             for idx in range(3)]
                    for idx, item in enumerate(items):
                        expect(item).to_have_count(1)
                        label_id = item.get_attribute("aria-labelledby")
                        self.assertRegex(label_id or "", r"^managed-calendar-label-[0-9]+$")
                        label = page.locator(f"#{label_id}")
                        expect(label).to_contain_text(f"Calendar fixture {idx}")
                        expect(label).to_have_attribute("for", item.get_attribute("id"))
                    search = page.get_by_role("searchbox", name=re.compile(r"^(Find calendars by name|Kalender nach Namen suchen)$"))
                    search_status = page.locator("#managed-calendar-filter-status")
                    clear = page.locator("[data-managed-calendars-clear]")
                    items[0].check()
                    search.fill("CALENDAR FIXTURE 1")
                    expect(items[0]).to_be_visible()
                    expect(items[0]).to_be_checked()
                    expect(items[1]).to_be_visible()
                    expect(items[2]).to_be_hidden()
                    expect(search_status).to_contain_text(re.compile(r"1 matches|1 Treffer"))
                    expect(preview).to_be_enabled()
                    items[1].check()
                    search.fill("no fixture matches")
                    expect(items[0]).to_be_visible()
                    expect(items[1]).to_be_visible()
                    expect(items[2]).to_be_hidden()
                    expect(search_status).to_contain_text(re.compile(r"2 other selected|2 weitere ausgewählte"))
                    clear.click()
                    expect(clear).to_be_disabled()
                    expect(search).to_be_focused()
                    expect(items[0]).to_be_hidden()
                    expect(preview).to_be_disabled()
                    search.fill("")
                    for item in items:
                        expect(item).to_be_visible()
                        expect(item).not_to_be_checked()
                    search.fill("sitzungen")
                    team = page.get_by_role("checkbox", name="team-sitzungen · Sitzungen", exact=True)
                    internal = page.get_by_role("checkbox", name="intern-sitzungen · sitzungen", exact=True)
                    expect(team).to_be_visible()
                    expect(internal).to_be_visible()
                    team.check()
                    expect(internal).not_to_be_checked()
                    expect(team).to_have_attribute("data-calendar-label", "team-sitzungen · Sitzungen")
                    expect(preview).to_be_enabled()
                    self.assertEqual([], calls)
                finally:
                    browser.close()
                    server.shutdown()
                    worker.join(timeout=5)

    def test_calendar_labels_are_rendered_as_escaped_native_preview_data(self):
        with app.app_context():
            CalendarCollections(app.config["DOCUMENT_ROOT"]).create('Work <team> & home', "owner")
        page = self.mobile.get(PAGE, base_url=ORIGIN, headers=APK)
        self.assertEqual(200, page.status_code)
        self.assertIn('data-calendar-label="Work &lt;team&gt; &amp; home"', page.get_data(as_text=True))

    def test_equal_calendar_names_are_distinct_without_exposing_an_unshared_collection(self):
        with app.app_context():
            calendars = CalendarCollections(app.config["DOCUMENT_ROOT"])
            calendars.create("Sitzungen", "owner", calendar_id="team-sitzungen")
            calendars.create("sitzungen", "owner", calendar_id="intern-sitzungen")
            calendars.create("Sitzungen", "another-account", calendar_id="private-sitzungen")
        page = self.mobile.get(PAGE, base_url=ORIGIN, headers=APK)
        self.assertEqual(200, page.status_code)
        html = page.get_data(as_text=True)
        self.assertIn('data-calendar-label="team-sitzungen · Sitzungen" value="team-sitzungen"', html)
        self.assertIn('data-calendar-label="intern-sitzungen · sitzungen" value="intern-sitzungen"', html)
        self.assertNotIn("private-sitzungen", html)

    def test_non_apk_and_forwarded_requests_get_help_without_provider_controls(self):
        for origin, headers, environ in (
            ("http://127.0.0.1:8080", {}, {}),
            (ORIGIN, {}, {}),
            (ORIGIN, APK, {"REMOTE_ADDR": "192.0.2.21"}),
            (ORIGIN, {**APK, "X-Forwarded-For": "192.0.2.21"}, {}),
        ):
            page = self.mobile.get(PAGE, base_url=origin, headers=headers, environ_overrides=environ)
            self.assertEqual(200, page.status_code)
            self.assertNotIn(b"data-device-source=", page.data)
            self.assertNotIn(b'id="android-device-sources"', page.data)
            self.assertNotIn(b"data-managed-sync-status", page.data)
            self.assertNotIn(b'id="managed-sync-directions"', page.data)
            self.assertNotIn(b'id="managed-sync-contact-directions"', page.data)
            self.assertNotIn(b'id="managed-sync-calendar-directions"', page.data)
            self.assertNotIn(b"android_managed_calendar_selection.js", page.data)
        self.assertEqual(404, self.gate("contacts", headers={"User-Agent": "Desktop Browser"}).status_code)
        self.assertEqual(404, self.gate("contacts", headers={"X-Forwarded-For": "192.0.2.21"}).status_code)

    def test_csrf_login_and_input_are_required_but_no_payload_is_accepted(self):
        self.assertEqual(403, self.gate("calendar", token=False).status_code)
        self.assertEqual(403, self.gate("contacts", token=False, client=app.test_client()).status_code)
        self.assertEqual(404, self.gate("drive").status_code)
        self.assertEqual(400, self.gate("contacts", data={"record": "synthetic"}).status_code)

    def test_feature_access_is_independently_rechecked_on_preflight(self):
        # Apply fixture-only account policy to the synthetic foreground user.
        with app.app_context():
            db = get_db()
            db.execute("UPDATE user SET is_admin = 0 WHERE username = 'owner'")
            db.execute(
                "INSERT INTO user_permission (user_id, feature, enabled, updated_at) "
                "SELECT id, 'calendar', 0, CURRENT_TIMESTAMP FROM user WHERE username = 'owner'"
            )
            db.commit()
        response = self.mobile.get(PAGE, base_url=ORIGIN, headers=APK)
        self.assertEqual(200, response.status_code)
        self.assertNotIn('data-device-source="calendar"', response.get_data(as_text=True))
        self.assertIn(b'id="managed-sync-contact-directions"', response.data)
        self.assertNotIn(b'id="managed-sync-calendar-directions"', response.data)
        self.assertEqual(403, self.gate("calendar").status_code)
        self.assertEqual(204, self.gate("contacts").status_code)

    def test_manifest_declares_only_contextual_contact_and_calendar_grants(self):
        root = ElementTree.parse(MANIFEST).getroot()
        permissions = {item.attrib[ANDROID_NS + "name"] for item in root.findall("uses-permission")}
        self.assertIn("android.permission.READ_CALENDAR", permissions)
        self.assertIn("android.permission.READ_CONTACTS", permissions)
        self.assertIn("android.permission.WRITE_CALENDAR", permissions)
        self.assertIn("android.permission.WRITE_CONTACTS", permissions)
        self.assertNotIn("android.permission.READ_SMS", permissions)
        self.assertNotIn("android.permission.READ_PHONE_STATE", permissions)
