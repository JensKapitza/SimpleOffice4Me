"""Real signed-in Flask clients with independent sessions; no phone is simulated as hardware."""
import os
import threading
import unittest
from contextlib import ExitStack

from app import app
from app.kids_reaction_room import ReactionRooms
from tests.http_api_fixture import CsrfMetadata, PublicHttpTestCase
from werkzeug.serving import make_server


ORIGIN = "https://192.168.5.10:8443"
PAGE = "/kids/reaktionsparcours/rooms"
API = f"{PAGE}/api"


class ReactionRoomTests(PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        self._register(self.client, "station")
        self._register(self.client, "visitor")
        self.phone = app.test_client()
        self.visitor = app.test_client()
        self._login(self.phone, "station")
        self._login(self.visitor, "visitor")
        self.now = 100.0
        previous = app.extensions.pop("kids_reaction_rooms", None)
        self.addCleanup(self.restore_rooms, previous)
        app.extensions["kids_reaction_rooms"] = ReactionRooms(clock=lambda: self.now)
        self.csrf = {}
        for client in (self.client, self.phone, self.visitor):
            cookie = client.get_cookie(app.config["SESSION_COOKIE_NAME"])
            client.set_cookie(cookie.key, cookie.value, domain="192.168.5.10")
            response = client.get(PAGE, base_url=ORIGIN)
            self.assertEqual(200, response.status_code)
            parser = CsrfMetadata()
            parser.feed(response.get_data(as_text=True))
            self.assertTrue(parser.token)
            self.csrf[client] = parser.token

    @staticmethod
    def restore_rooms(prior):
        if prior is None:
            app.extensions.pop("kids_reaction_rooms", None)
        else:
            app.extensions["kids_reaction_rooms"] = prior

    def send(self, client, action, *, token="", status=200, **data):
        response = client.post(API, base_url=ORIGIN, json={"action": action, **data}, headers={
            "X-CSRF-Token": self.csrf[client], "Origin": ORIGIN, "X-Reaction-Station": token,
        })
        self.assertEqual(status, response.status_code, response.get_data(as_text=True)[:500])
        self.assertEqual("private, no-store", response.headers["Cache-Control"])
        return response.get_json()

    def test_pico_profile_persists_per_account_and_device_without_execution(self):
        identity = "0123456789abcdef"
        path = f"{PAGE}/pico-profile/{identity}"
        payload = {"name": "Werkstatt", "bindings": {"1": "reaction", "7": "datalogger"}}
        headers = {"X-CSRF-Token": self.csrf[self.client], "Origin": ORIGIN}
        response = self.client.post(path, base_url=ORIGIN, headers=headers, json=payload)
        self.assertEqual(200, response.status_code)
        self.assertEqual("private, no-store", response.headers["Cache-Control"])
        self.assertEqual(payload, response.get_json())
        self.assertEqual(payload, self.client.get(path, base_url=ORIGIN).get_json())
        self.assertEqual({"name": "", "bindings": {}}, self.visitor.get(path, base_url=ORIGIN).get_json())
        other = self.client.get(f"{PAGE}/pico-profile/fedcba9876543210", base_url=ORIGIN)
        self.assertEqual({"name": "", "bindings": {}}, other.get_json())

    def test_pico_profile_rejects_unapproved_actions_origins_and_unauthenticated_reads(self):
        path = f"{PAGE}/pico-profile/0123456789abcdef"
        headers = {"X-CSRF-Token": self.csrf[self.client], "Origin": ORIGIN}
        for bindings in ({"1": "https://example.invalid"}, {"8": "reaction"}, {"01": "logic"}):
            response = self.client.post(path, base_url=ORIGIN, headers=headers, json={"name": "Array", "bindings": bindings})
            self.assertEqual(400, response.status_code)
        response = self.client.post(path, base_url=ORIGIN, headers={**headers, "Origin": "https://example.invalid"},
                                    json={"name": "Other origin", "bindings": {}})
        self.assertEqual(403, response.status_code)
        response = app.test_client().get(path, base_url=ORIGIN)
        self.assertIn(response.status_code, (302, 401, 403))
        self.assertEqual({"name": "", "bindings": {}}, self.client.get(path, base_url=ORIGIN).get_json())

    def enroll(self):
        a = self.send(self.client, "host", status=201)
        b = self.send(self.phone, "join", status=201, code=a["join_code"])
        self.assertEqual((1, 2), (a["station"], b["station"]))
        self.assertEqual(("host", "station"), (a["role"], b["role"]))
        self.assertIsNone(b["join_code"])
        return a, b

    def test_duel_keeps_device_order_both_turns_and_both_see_same_scores(self):
        a, b = self.enroll()
        state = self.send(self.client, "start", token=a["token"], mode="duel")
        lineup = state["sequence"]
        self.assertEqual([1, 2, 1, 2, 2, 1], lineup)
        self.assertIsNone(state["join_code"])
        self.assertEqual("unavailable", self.send(
            self.visitor, "join", status=404, code=a["join_code"])["error"])
        for turn in (1, 2):
            for station in lineup:
                actor, actor_data = (self.client, a) if station == 1 else (self.phone, b)
                current = self.send(actor, "state", token=actor_data["token"])
                self.assertEqual(turn, current["turn"])
                ticket = current["target"]["ticket"]
                self.assertEqual(station, current["target"]["station"])
                self.send(actor, "ack", token=actor_data["token"], ticket=ticket)
                self.now += turn / 5
                state = self.send(actor, "press", token=actor_data["token"], ticket=ticket, ms=turn * 190)
            if turn == 1:
                self.assertEqual("change", state["phase"])
                state = self.send(self.client, "next", token=a["token"])
                self.assertEqual(lineup, state["sequence"])
        self.assertEqual("complete", state["phase"])
        self.assertEqual([1140, 2280], [s["total"] for s in state["scores"]])
        self.assertEqual([316, 158], [s["rate"] for s in state["scores"]])
        self.assertEqual(1, state["winner"])
        phone_scores = self.send(self.phone, "state", token=b["token"])["scores"]
        self.assertEqual(state["scores"], phone_scores)
        new_round = self.send(self.client, "start", token=a["token"], mode="practice")
        self.assertEqual([], new_round["scores"])
        self.assertEqual([1, 2], new_round["stations"])
        self.assertEqual(13, new_round["target"]["ticket"])
        self.send(self.client, "ack", token=a["token"], ticket=1, status=409)
        self.send(self.visitor, "join", code=a["join_code"], status=404)

    def test_session_bound_host_commands_and_one_current_target(self):
        a, b = self.enroll()
        for command in ("stop", "next"):
            self.assertEqual("host_only", self.send(self.phone, command, token=b["token"], status=403)["error"])
        self.assertEqual("host_only", self.send(
            self.phone, "start", token=b["token"], mode="practice", status=403)["error"])
        self.assertEqual("room_gone", self.send(self.phone, "state", token=a["token"], status=410)["error"])
        self.assertEqual("room_gone", self.send(self.visitor, "state", token=b["token"], status=410)["error"])
        current = self.send(self.client, "start", token=a["token"], mode="practice")["target"]
        self.assertEqual(1, current["station"])
        ticket = current["ticket"]
        self.send(self.phone, "ack", token=b["token"], ticket=ticket, status=409)
        self.send(self.client, "press", token=a["token"], ticket=ticket, ms=0, status=409)
        self.send(self.client, "ack", token=a["token"], ticket=ticket)
        self.send(self.client, "ack", token=a["token"], ticket=ticket, status=409)
        self.send(self.client, "press", token=a["token"], ticket=ticket, ms=8, status=409)
        self.now += 0.2
        self.send(self.client, "press", token=a["token"], ticket=ticket, ms=150)
        self.send(self.client, "press", token=a["token"], ticket=ticket, ms=150, status=409)
        self.assertEqual({"phase": "closed"}, self.send(self.client, "stop", token=a["token"]))
        self.send(self.phone, "state", token=b["token"], status=410)

    def test_hidden_or_missing_station_invalidates_the_round_not_the_roster_order(self):
        a, b = self.enroll()
        self.send(self.client, "start", token=a["token"], mode="duel")
        self.send(self.phone, "leave", token=b["token"])
        self.send(self.client, "state", token=a["token"], status=410)
        self.send(self.phone, "join", code=a["join_code"], status=404)
        a, b = self.enroll()
        target = self.send(self.client, "start", token=a["token"], mode="duel")["target"]
        self.send(self.client, "ack", token=a["token"], ticket=target["ticket"])
        self.now += 3
        self.send(self.client, "state", token=a["token"])
        self.now += 3
        self.send(self.client, "state", token=a["token"], status=410)
        self.send(self.phone, "state", token=b["token"], status=410)

    def test_authenticated_lobby_csrf_origin_https_and_request_limits(self):
        with self.client.get(PAGE, base_url=ORIGIN) as page:
            self.assertIn(b"data-room-host", page.data)
            self.assertIn(b'value="ordered"', page.data)
            self.assertIn(b"Pico GPIO", page.data)
            self.assertTrue(b"Full wiring and test guide" in page.data
                            or "Vollständige Anschluss- und Testanleitung".encode() in page.data)
            self.assertIn("no-referrer", page.headers["Referrer-Policy"])
        with self.client.get(PAGE, base_url="http://192.168.5.10") as page:
            self.assertNotIn(b"data-room-host", page.data)
        csrf = self.csrf[self.client]
        response = self.client.post(API, base_url=ORIGIN, json={"action": "host"})
        self.assertEqual(403, response.status_code)
        for base, headers, extra in (
            (ORIGIN, {"Origin": "https://different.example"}, {}),
            (ORIGIN, {"X-Forwarded-For": "192.168.0.1"}, {}),
            (ORIGIN, {}, {"REMOTE_ADDR": "203.0.113.20"}),
            ("http://192.168.5.10:8443", {}, {}),
        ):
            self.assertEqual(403, self.client.post(
                API, base_url=base, json={"action": "host"},
                headers={"X-CSRF-Token": csrf, **headers}, environ_overrides=extra,
            ).status_code)
        self.assertEqual(302, app.test_client().get(PAGE, base_url=ORIGIN).status_code)
        self.send(self.client, "host", status=400, extra="property")
        self.send(self.client, "host", status=400, extra="C" * 260)

    def test_lobby_enrollment_capacity_expiry_and_rate_limits(self):
        a, b = self.enroll()
        self.send(self.phone, "join", code=a["join_code"], status=409)
        c = self.send(self.visitor, "join", code=a["join_code"], status=201)
        self.assertEqual(3, c["station"])
        self.assertEqual("room_full", self.send(self.phone, "join", code=a["join_code"], status=409)["error"])
        self.send(self.phone, "leave", token=b["token"])
        self.assertEqual([1, 3], self.send(self.client, "state", token=a["token"])["stations"])
        for _ in range(9):
            self.send(self.phone, "join", code="AAAA2222", status=404)
        self.send(self.phone, "join", code="AAAA2222", status=429)
        self.now += 305
        self.send(self.visitor, "join", code=a["join_code"], status=404)
        self.send(self.visitor, "state", token=c["token"], status=410)

    def test_timed_miss_counts_only_after_ack_and_server_window(self):
        a, b = self.enroll()
        first = self.send(self.client, "start", token=a["token"], mode="duel")["target"]
        self.send(self.client, "ack", token=a["token"], ticket=first["ticket"])
        for _ in range(3):
            self.now += 3
            state = self.send(self.client, "state", token=a["token"])
            self.send(self.phone, "state", token=b["token"])
        self.assertEqual([{"id": 1, "hit": False, "ms": 7000}], state["rows"])
        self.assertEqual(2, state["target"]["station"])
        self.now += 2
        self.send(self.client, "state", token=a["token"])
        self.send(self.phone, "state", token=b["token"])
        self.now += 2
        self.send(self.client, "state", token=a["token"], status=410)

    def test_ordered_mode_repeats_a_shared_pattern_for_two_stations(self):
        a, b = self.enroll()
        state = self.send(self.client, "start", token=a["token"], mode="ordered")
        expected = [1, 2, 1, 2, 2, 1]
        self.assertEqual(expected, state["sequence"])
        for station in expected:
            actor, credentials = (self.client, a) if station == 1 else (self.phone, b)
            target = self.send(actor, "state", token=credentials["token"])["target"]
            self.assertEqual(station, target["station"])
            self.assertEqual(0, target["window"])
            self.send(actor, "ack", token=credentials["token"], ticket=target["ticket"])
            self.now += 0.2
            state = self.send(actor, "press", token=credentials["token"], ticket=target["ticket"], ms=180)
        self.assertEqual("complete", state["phase"])
        self.assertEqual(expected, [row["id"] for row in state["scores"][0]["rows"]])
        self.assertEqual(6, state["scores"][0]["hits"])

    def test_ordered_mode_maps_three_station_pattern_to_current_lineup(self):
        a, b = self.enroll()
        c = self.send(self.visitor, "join", status=201, code=a["join_code"])
        state = self.send(self.client, "start", token=a["token"], mode="ordered")
        expected = [1, 2, 3, 2, 1, 3]
        self.assertEqual(expected, state["sequence"])
        members = {1: (self.client, a), 2: (self.phone, b), 3: (self.visitor, c)}
        for station in expected:
            actor, credentials = members[station]
            target = self.send(actor, "state", token=credentials["token"])["target"]
            self.assertEqual(station, target["station"])
            self.send(actor, "ack", token=credentials["token"], ticket=target["ticket"])
            self.now += 0.2
            state = self.send(actor, "press", token=credentials["token"], ticket=target["ticket"], ms=180)
        self.assertEqual("complete", state["phase"])
        self.assertEqual(expected, [row["id"] for row in state["scores"][0]["rows"]])

    def test_room_qr_renders_svg_join_link_for_wellformed_codes_only(self):
        a, _ = self.enroll()
        code = a["join_code"]
        good = self.client.get(f"{PAGE}/qr?code={code}", base_url=ORIGIN)
        self.assertEqual(200, good.status_code)
        self.assertEqual("image/svg+xml; charset=utf-8", good.headers["Content-Type"])
        self.assertEqual("private, no-store", good.headers["Cache-Control"])
        self.assertIn("<svg", good.get_data(as_text=True))
        bad = self.client.get(f"{PAGE}/qr?code=evil!!!", base_url=ORIGIN)
        self.assertEqual(400, bad.status_code)
        missing = self.client.get(f"{PAGE}/qr", base_url=ORIGIN)
        self.assertEqual(400, missing.status_code)

    def test_room_qr_requires_login_and_local_https(self):
        a, _ = self.enroll()
        anonymous = app.test_client()
        self.assertEqual(302, anonymous.get(f"{PAGE}/qr?code={a['join_code']}", base_url=ORIGIN).status_code)
        plain = self.client.get(f"{PAGE}/qr?code={a['join_code']}", base_url="http://192.168.5.10:8443")
        self.assertEqual(403, plain.status_code)


class ReactionRoomMobileBrowserTests(PublicHttpTestCase):
    @classmethod
    def setUpClass(cls):
        if os.getenv("SIMPLEOFFICE_KIDS_REACTION_BROWSER_REQUIRED") != "1":
            raise unittest.SkipTest("Set SIMPLEOFFICE_KIDS_REACTION_BROWSER_REQUIRED=1 for the mobile Chromium check")
        from tests import test_inventory_intake_browser as browser_fixture
        if browser_fixture.sync_playwright is None:
            raise RuntimeError("Use the project's Playwright Chromium test extra.")

    def test_mobile_lobby_exposes_pico_safety_without_horizontal_overflow(self):
        from playwright.sync_api import expect, sync_playwright
        from tests import test_inventory_intake_browser as browser_fixture

        server = make_server("127.0.0.1", 0, app, threaded=True, ssl_context="adhoc")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        origin = f"https://127.0.0.1:{server.server_port}"
        configured = os.getenv("SIMPLEOFFICE_INTAKE_CHROMIUM")
        engine = {"executable_path": configured} if configured else {"channel": "chromium"}
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, **engine)
            try:
                context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True,
                                              has_touch=True, ignore_https_errors=True, service_workers="block")
                try:
                    page = context.new_page()
                    page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/")
                               else route.abort())
                    page.goto(origin + "/auth/login")
                    username = page.locator('input[name="username"]')
                    username.fill("owner")
                    page.locator('input[name="password"]').fill("test-only-api-password")
                    with page.expect_navigation(wait_until="domcontentloaded"):
                        page.locator("form").filter(has=username).locator('button[type="submit"]').click()
                    page.goto(origin + PAGE, wait_until="domcontentloaded")
                    details = page.locator("[data-room-entry] > details")
                    expect(details.locator("summary")).to_be_visible()
                    details.locator("summary").click()
                    expect(details).to_contain_text("Pico GPIO")
                    self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"),
                                         page.evaluate("window.innerWidth"))
                finally:
                    context.close()
            finally:
                browser.close()

    def test_shortcut_profile_saved_and_used_in_the_real_authenticated_page(self):
        from playwright.sync_api import expect, sync_playwright

        wire = """
        (() => {
          const identity = "1234567890abcdef";
          const stage = window.picoFixtureStage = {chosen: 0, opened: 0, hello: 0, heartbeat: 0, closed: 0};
          let epoch, controller, mode = "locked", event = 0;
          const enc = new TextEncoder(), dec = new TextDecoder();
          const emit = line => controller.enqueue(enc.encode(line + "\\n"));
          const port = Object.assign(new EventTarget(), {
            async open() {
              stage.opened++;
              this.readable = new ReadableStream({start(c) { controller = c; }});
              this.writable = new WritableStream({
                write(frame) {
                  const [verb, incoming, seq, key] = dec.decode(frame).trim().split(" ");
                  if (verb === "HELLO2") {
                    stage.hello++;
                    epoch = incoming;
                    emit(`READY2 ${epoch} ${identity} 5 locked`);
                  } else if (verb === "KEEP2") {
                    stage.heartbeat++;
                    emit(`PONG2 ${epoch} ${identity} ${seq} ${mode} 1`);
                  } else if (verb === "MODE2") {
                    mode = key;
                    emit(`MODE2 ${epoch} ${identity} ${key} ${seq}`);
                  }
                }
              });
            },
            async close() { stage.closed++; }
          });
          Object.defineProperty(navigator, "serial", {
            configurable: true, value: {async requestPort() { stage.chosen++; return port; }}
          });
          window.pressTestPicoButton = (number) => emit(`BUTTON2 ${epoch} ${identity} ${++event} ${number}`);
        })();
        """
        server = make_server("127.0.0.1", 0, app, threaded=True, ssl_context="adhoc")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        origin = f"https://127.0.0.1:{server.server_port}"
        binary = os.getenv("SIMPLEOFFICE_INTAKE_CHROMIUM")
        options = {"executable_path": binary} if binary else {"channel": "chromium"}
        with sync_playwright() as runtime, ExitStack() as stack:
            browser = runtime.chromium.launch(headless=True, **options)
            stack.callback(browser.close)
            context = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True,
                                          ignore_https_errors=True, service_workers="block")
            stack.callback(context.close)
            page = context.new_page()
            page.add_init_script(wire)
            page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/")
                       else route.abort())
            page.goto(origin + "/auth/login")
            username = page.locator('input[name="username"]')
            username.fill("owner")
            page.locator('input[name="password"]').fill("test-only-api-password")
            with page.expect_navigation(wait_until="domcontentloaded"):
                page.locator("form").filter(has=username).locator('button[type="submit"]').click()

            def connect():
                page.goto(origin + PAGE)
                page.locator("[data-room-usb-protocol]").select_option("array")
                page.locator("[data-room-usb]").click()
                try:
                    expect(page.locator("[data-room-usb-array-identity]")).to_contain_text("1234567890abcdef")
                except AssertionError as exc:
                    self.fail(f"Serial fixture counters: {page.evaluate('window.picoFixtureStage')}. {exc}")
                page.locator("[data-room-pico-profile] summary").click()
                expect(page.locator("[data-room-pico-profile-name]")).to_be_enabled()

            connect()
            name = page.locator("[data-room-pico-profile-name]")
            name.fill("Werkstatt")
            page.locator("#pico-button-5").select_option("reaction")
            with page.expect_response(lambda r: r.request.method == "POST" and "/pico-profile/" in r.url) as saved:
                page.locator("[data-room-pico-profile-save]").click()
            self.assertEqual(200, saved.value.status)
            connect()
            expect(name).to_have_value("Werkstatt")
            expect(page.locator("#pico-button-5")).to_have_value("reaction")
            page.locator("[data-room-usb-array-shortcut]").click()
            arm = page.locator("[data-room-pico-profile-arm]")
            expect(arm).to_be_enabled()
            page.evaluate("window.pressTestPicoButton(5)")
            expect(page.locator("[data-room-usb-array-note]")).to_contain_text("5")
            self.assertEqual(origin + PAGE, page.url)
            arm.click()
            page.evaluate("window.pressTestPicoButton(4)")
            expect(page.locator("[data-room-usb-array-note]")).to_contain_text("4")
            self.assertEqual(origin + PAGE, page.url)
            with page.expect_navigation(wait_until="domcontentloaded"):
                page.evaluate("window.pressTestPicoButton(5)")
            self.assertEqual(origin + "/kids/reaktionsparcours/", page.url)

            from app.settings_store import SettingsStore
            from app.todo_store import TodoStore
            from app.v3_automation import AutomationStore

            root = app.config["DOCUMENT_ROOT"]
            settings = SettingsStore(root)
            values = settings.settings()
            values["v3"]["v3.automation"] = True
            settings.save(values, "owner")
            connect()
            setup = page.locator('[data-room-pico-profile] a[href="/automation-v3#pico-task-setup"]')
            setup.click()
            expect(page.locator("#pico-task-title")).to_be_visible()
            page.locator("#pico-task-title").fill("Check workshop stock")
            with page.expect_response(lambda r: r.url.endswith("/automation-v3/pico-task")) as preset:
                page.locator("#pico-task-setup button").click()
            self.assertEqual(303, preset.value.status)
            self.assertEqual([], TodoStore(root).items("owner"))
            rule, = AutomationStore(root).list("owner")
            connect()
            page.locator("#pico-button-5").select_option("task:" + rule.rule_id)
            with page.expect_response(lambda r: r.request.method == "POST" and "/pico-profile/" in r.url) as saved:
                page.locator("[data-room-pico-profile-save]").click()
            self.assertEqual(200, saved.value.status)
            connect()
            expect(page.locator("#pico-button-5")).to_have_value("task:" + rule.rule_id)
            page.locator("[data-room-usb-array-shortcut]").click()
            expect(arm).to_be_enabled()
            page.evaluate("window.pressTestPicoButton(5)")
            expect(page.locator("[data-room-usb-array-note]")).to_contain_text("5")
            self.assertEqual([], TodoStore(root).items("owner"))
            with page.expect_response(lambda r: r.url.endswith("/workflow") and r.status == 201):
                arm.click()
            expect(arm).to_have_attribute("aria-pressed", "true")
            with page.expect_response(lambda r: r.url.endswith("/workflow") and r.status == 200) as written:
                page.evaluate("window.pressTestPicoButton(5)")
            self.assertEqual("succeeded", written.value.json()["status"])
            expect(arm).to_have_attribute("aria-pressed", "false")
            page.evaluate("window.pressTestPicoButton(5)")
            expect(page.locator("[data-room-usb-array-note]")).to_contain_text("5")
            self.assertEqual(["Check workshop stock"], [row["title"] for row in TodoStore(root).items("owner")])
