"""Explicit opt-in and one real Web Audio node on the authenticated copy feed."""
from datetime import datetime, timedelta, timezone
import importlib.util
from io import BytesIO
import os
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
import threading
import unittest

from werkzeug.serving import make_server

from app import app
from app.db import ensure_auth_database
from app.document_store import DocumentStore
from app.federation_store import FederationStore
from app.federation_trust_store import FederationTrustStore
from app.settings_store import SettingsStore
from app.todo_store import TodoStore
from app.v3_activity import ActivityStore
from app.v3_automation_timing import timing_envelope
from app.v3_copy_notices import NOTICE
from app.workflow_peer_notices import PEER_NOTICE


@unittest.skipUnless(importlib.util.find_spec("playwright"), "install the optional web-export extra")
class CopyNoticeSoundBrowserTest(unittest.TestCase):
    def test_paired_and_real_local_copy_sound_after_explicit_choice(self):
        from playwright.sync_api import Error, sync_playwright

        with sync_playwright() as runtime:
            try:
                browser = runtime.chromium.launch(
                    executable_path=os.environ.get("SIMPLEOFFICE_COPY_NOTICE_CHROMIUM") or None,
                    ignore_default_args=["--mute-audio"],
                )
            except Error as exc:
                if "Executable doesn't exist" in str(exc):
                    self.skipTest("install Playwright Chromium")
                raise
            try:
                self._exercise(browser)
            finally:
                browser.close()

    def _exercise(self, browser):
        with TemporaryDirectory() as directory:
            root = Path(directory) / "docs"
            config = {"DOCUMENT_ROOT": str(root), "DATABASE": str(Path(directory) / "users.sqlite"), "TESTING": True}
            saved = {key: app.config[key] for key in config}
            app.config.update(config)
            server = None
            try:
                with app.app_context():
                    ensure_auth_database()
                SettingsStore(root).save({"v3": {
                    "v3.activity": True, "v3.automation": True, "v3.federation": True, "v3.jobs": True,
                }}, "owner")
                with app.app_context():
                    FederationStore(root).save_peer(
                        "preview-peer", "Preview Peer", "https://example.invalid", token_urlsafe(30),
                        policy={"data_classes": {"workflow_notices": {"send": True}}},
                    )
                    FederationTrustStore(root).set_trust(
                        "preview-peer", trust_level="NORMAL", verification="VERIFIED_MUTUAL",
                    )
                client = app.test_client()
                credentials = {"username": "owner", "password": "synthetic-tone-only"}
                client.post("/auth/register", data=credentials)
                client.post("/auth/login", data=credentials)
                cookie_name = app.config["SESSION_COOKIE_NAME"]
                cookie = client.get_cookie(cookie_name)
                self.assertIsNotNone(cookie)
                server = make_server("127.0.0.1", 0, app, threaded=True)
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                origin = f"http://127.0.0.1:{server.server_port}"
                context = browser.new_context(service_workers="block", viewport={"width": 390, "height": 844},
                                              is_mobile=True, has_touch=True)
                try:
                    context.add_cookies([{"name": cookie_name, "value": cookie.value, "url": origin}])
                    self._verify(context.new_page(), origin, root)
                    self._verify_delivery_preview(context.new_page(), origin, root)
                    timing_page = context.new_page()
                    try:
                        self._verify_edit_local_timing(timing_page, origin)
                    finally:
                        timing_page.close()
                    status_page = context.new_page()
                    try:
                        self._verify_feed_status(status_page, origin)
                    finally:
                        status_page.close()
                finally:
                    context.close()
            finally:
                if server is not None:
                    server.shutdown()
                    thread.join(5)
                app.config.update(saved)

    def _verify_edit_local_timing(self, page, origin):
        from playwright.sync_api import expect

        page.goto(origin + "/automation-v3")
        form = page.locator('form[action*="/copy-notice/"][action$="/timing"]').filter(
            has=page.locator("#notice-delay-browser"),
        )
        select = form.locator("#notice-delay-browser")
        expect(select).to_have_value("0")
        select.select_option("30")
        form.get_by_role("button", name="Save timing").click()
        expect(page.locator("#notice-delay-browser")).to_have_value("30")
        expect(page.get_by_text("Notification timing saved.", exact=True)).to_be_visible()

    def _verify(self, page, origin, root):
        page.add_init_script("""
            window.copyTones = [];
            const NativeAudioContext = window.AudioContext;
            window.AudioContext = class extends NativeAudioContext {
                constructor(...args) {
                    super(...args);
                    window.copyAudioContext = this;
                }
            };
            const start = OscillatorNode.prototype.start;
            OscillatorNode.prototype.start = function(...args) {
                window.copyTones.push(this.frequency.value);
                return start.apply(this, args);
            };
        """)
        page.goto(origin + "/automation-v3", wait_until="domcontentloaded")
        button = page.locator("[data-copy-notice-sound]")
        self.assertEqual("false", button.get_attribute("aria-pressed"))
        self.assertEqual([], page.evaluate("() => window.copyTones"))
        button.click()
        page.wait_for_selector('[data-copy-notice-sound][aria-pressed="true"]')
        store = ActivityStore(root)
        expired = store.record(
            PEER_NOTICE, "owner", event_id="e" * 64, source="workflow.peer_notice",
            metadata={"delivery_window": timing_envelope(
                {"within_seconds": 2}, datetime.now(timezone.utc) - timedelta(seconds=30)
            )},
        )
        page.wait_for_selector(f'[data-notice-id="{expired.event_id}"]', timeout=12_000)
        self.assertEqual([], page.evaluate("() => window.copyTones"))
        fresh = store.record(
            PEER_NOTICE, "owner", event_id="a" * 64, source="workflow.peer_notice",
            metadata={"delivery_window": timing_envelope(
                {"within_seconds": 120}, datetime.now(timezone.utc) - timedelta(seconds=2)
            )},
        )
        page.wait_for_function("() => window.copyTones.length === 1", timeout=12_000)
        self.assertEqual(2, page.locator("[data-copy-notice-list] [data-notice-id]").count())
        with page.expect_response(lambda response: response.url.endswith("/automation-v3/copy-notices"), timeout=10_000):
            pass
        self.assertEqual([660], page.evaluate("() => window.copyTones"))
        # Simulate the top-ten feed temporarily omitting a still-fresh receipt.
        # The real browser must render it again without starting another oscillator.
        feed_url = origin + "/automation-v3/copy-notices"

        def temporarily_omit_fresh(route):
            response = route.fetch()
            payload = response.json()
            payload["notices"] = [row for row in payload["notices"] if row["id"] != fresh.event_id]
            route.fulfill(response=response, json=payload)

        notice = page.locator(f'[data-notice-id="{fresh.event_id}"]')
        refresh = page.get_by_role("button", name="Check for updates")
        page.route(feed_url, temporarily_omit_fresh)
        refresh.click()
        notice.wait_for(state="detached")
        page.unroute(feed_url, temporarily_omit_fresh)
        refresh.click()
        notice.wait_for()
        self.assertEqual("", page.locator("[data-copy-notice-announcement]").text_content())
        self.assertEqual([660], page.evaluate("() => window.copyTones"))
        page.evaluate("() => window.copyAudioContext.suspend()")
        page.wait_for_selector('[data-copy-notice-sound][aria-pressed="false"]')
        self.assertIn("Sound interrupted.", page.locator("[data-copy-notice-sound-status]").inner_text())
        self.assertTrue(page.locator("[data-copy-notice-test-sound]").is_disabled())
        self.assertEqual(2, page.locator("[data-copy-notice-list] [data-notice-id]").count())
        button.click()
        page.wait_for_selector('[data-copy-notice-sound][aria-pressed="true"]')
        self.assertEqual([660], page.evaluate("() => window.copyTones"))
        button.click()
        self.assertEqual("false", button.get_attribute("aria-pressed"))
        read = page.locator("[data-copy-read-button]")
        notice = page.locator(f'[data-notice-id="{fresh.event_id}"]')
        self.assertEqual("0", notice.get_attribute("data-notice-read"))
        with page.expect_response(lambda response: response.url.endswith("/copy-notices/read")) as receipt:
            read.focus()
            page.keyboard.press("Enter")
        self.assertEqual(204, receipt.value.status)
        notice.and_(page.locator('[data-notice-read="1"]')).wait_for()
        self.assertEqual("Read", notice.locator("[data-notice-read-label]").inner_text())
        self.assertEqual("Visible notices marked as read.", page.locator("[data-copy-read-status]").inner_text())
        page.reload(wait_until="domcontentloaded")
        self.assertEqual("1", notice.get_attribute("data-notice-read"))
        self.assertEqual("false", button.get_attribute("aria-pressed"))
        source = page.locator("[data-copy-notice-sound-source]")
        source.select_option("local")
        csrf = page.locator("[data-copy-read-token]").input_value()
        headers = {"X-CSRF-Token": csrf}
        activate = page.request.post(
            origin + "/automation-v3/copy-notice", headers=headers, form={"source": "browser"}, max_redirects=0,
        )
        self.assertEqual(302, activate.status)
        button.click()
        page.wait_for_selector('[data-copy-notice-sound][aria-pressed="true"]')
        preview = page.locator("[data-copy-notice-test-sound]")
        preview.click()
        page.wait_for_function("() => window.copyTones.length === 1")
        ActivityStore(root).record(PEER_NOTICE, "owner", event_id="b" * 64, source="synthetic.audio.smoke")
        page.wait_for_selector(f'[data-notice-id="{"b" * 64}"]', timeout=12_000)
        self.assertEqual([660], page.evaluate("() => window.copyTones"))
        (root / "copies").mkdir()
        document = DocumentStore(root).import_upload(BytesIO(b"audio smoke"), "synthetic.txt", "owner")
        copied = page.request.post(
            origin + f"/documents/{document['document_id']}/copy", headers=headers,
            form={"destination_folder": "copies"}, max_redirects=0,
        )
        self.assertEqual(302, copied.status)
        self.assertEqual(b"audio smoke", (root / "copies" / "synthetic.txt").read_bytes())
        page.wait_for_function("() => window.copyTones.length === 2", timeout=12_000)
        source.select_option("all")
        self.assertEqual("false", button.get_attribute("aria-pressed"))
        self.assertTrue(preview.is_disabled())

        tasks = TodoStore(root)
        self.assertEqual([], tasks.items("owner"))
        recorded, = ActivityStore(root).list(actor="owner", event_type=NOTICE)
        local_notice = page.locator(f'[data-copy-notice-list] [data-notice-id="{recorded.event_id}"]')
        task_button = local_notice.locator('button[type="submit"]')
        task_button.focus()
        task_button.evaluate("button => { window.focusedTaskButton = button; }")
        newest = ActivityStore(root).record(
            PEER_NOTICE, "owner", event_id="d" * 64, source="synthetic.focus.smoke"
        )
        page.wait_for_selector(f'[data-notice-id="{newest.event_id}"]', timeout=12_000)
        self.assertTrue(task_button.evaluate(
            "button => window.focusedTaskButton === button && document.activeElement === button"
        ))
        with page.expect_response(lambda response: response.url.endswith("/copy-notices/task")) as followup:
            page.keyboard.press("Enter")
        self.assertEqual(303, followup.value.status)
        page.wait_for_url("**/tasks/#task-*")
        task, = tasks.items("owner")
        self.assertEqual("Kopie prüfen / Review copy", task["title"])
        self.assertTrue(page.locator(f"#task-{task['id']}").is_visible())

    def _verify_feed_status(self, page, origin):
        from playwright.sync_api import expect

        feed_url = origin + "/automation-v3/copy-notices"
        page.route(feed_url, lambda route: route.fulfill(status=503, json={"error": "test unavailable"}))
        page.goto(origin + "/automation-v3", wait_until="domcontentloaded")
        status = page.locator("[data-copy-feed-status]")
        refresh = page.get_by_role("button", name="Check for updates")
        rows = page.locator("[data-copy-notice-list] [data-notice-id]")
        original_ids = rows.evaluate_all("rows => rows.map(row => row.dataset.noticeId)")
        self.assertTrue(original_ids)
        refresh.click()
        expect(status).to_have_text("Could not check for updates. The list may be out of date.")
        self.assertEqual(original_ids, rows.evaluate_all("rows => rows.map(row => row.dataset.noticeId)"))

        page.unroute(feed_url)
        with page.expect_response(lambda response: response.url == feed_url and response.status == 200):
            refresh.click()
        expect(status).to_have_text("Notifications are up to date.")
        expect(refresh).to_be_enabled()

        # Keep the POST pending in the browser, without submitting a second
        # real read receipt. An already sent write would not be rolled back.
        read_url = feed_url + "/read"
        held = []
        page.route(read_url, lambda route: held.append(route))
        read = page.locator("[data-copy-read-button]")
        with page.expect_request(lambda request: request.url == read_url and request.method == "POST"):
            read.click()
        expect(read).to_be_disabled()
        page.route(feed_url, lambda route: route.fulfill(status=403, json={"error": "test access revoked"}))
        with page.expect_event("requestfailed", predicate=lambda request: request.url == read_url):
            refresh.click()
        self.assertEqual(1, len(held))
        expect(rows).to_have_count(0)
        expect(read).to_be_hidden()
        expect(page.locator("[data-copy-read-status]")).to_be_empty()

    def _verify_delivery_preview(self, page, origin, root):
        from app.v3_automation import AutomationStore
        from app.v3_jobs import JobStore

        rules = AutomationStore(root)
        jobs = JobStore(root)
        existing_ids = {rule.rule_id for rule in rules.list("owner")}
        existing_jobs = jobs.list()
        page.goto(origin + "/automation-v3", wait_until="domcontentloaded")
        page.locator("#copy-send-destination").fill("b" * 32)
        page.locator("#copy-send-source").select_option("job")
        page.locator("#copy-send-delay").select_option("30")
        page.locator("#copy-send-deadline").select_option("600")
        page.locator("#copy-send-zone").fill("Europe/Berlin")
        page.locator('button[name="operation"][value="preview"]').click()
        page.wait_for_selector("[data-peer-rule-preview]")
        self.assertEqual(3, page.locator("[data-peer-rule-preview] time").count())
        self.assertEqual("job", page.locator("#copy-send-source").input_value())
        self.assertEqual("600", page.locator("#copy-send-deadline").input_value())
        self.assertEqual(existing_ids, {rule.rule_id for rule in rules.list("owner")})
        self.assertEqual(existing_jobs, jobs.list())
        page.locator('button[name="operation"][value="save"]').click()
        page.wait_for_url(origin + "/automation-v3")
        added, = [rule for rule in rules.list("owner") if rule.rule_id not in existing_ids]
        self.assertEqual("document.copy_job_completed", added.trigger["name"])
        self.assertEqual(existing_jobs, jobs.list())
