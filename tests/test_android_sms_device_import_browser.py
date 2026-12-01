"""Use the real archive view in Chromium with a stand-in for Android's port."""
import importlib.util
import os
from pathlib import Path
from threading import Thread
import unittest

from werkzeug.serving import make_server

from app import app
from app.sms_archive_store import SmsArchive
from tests.http_api_fixture import PublicHttpTestCase


@unittest.skipUnless(importlib.util.find_spec("playwright"), "install the optional web-export extra")
class AndroidDeviceSmsBrowserTests(PublicHttpTestCase):
    def test_previews_are_reviewed_and_invalidated_in_the_real_archive_view(self):
        from playwright.sync_api import Error, expect, sync_playwright

        app.config.update(ANDROID_PRIVATE_SMS_READER=lambda *_: ("denied", []),
                          ANDROID_PRIVATE_SMS_LEASE_ACTIVE=lambda _: False)
        name = app.config["SESSION_COOKIE_NAME"]
        cookie = self.client.get_cookie(name)

        def localhost_apk_origin(environ, start_response):
            environ["HTTP_HOST"] = "127.0.0.1:8765"
            return app(environ, start_response)

        with make_server("127.0.0.1", 0, localhost_apk_origin, threaded=True) as server, sync_playwright() as runtime:
            try:
                browser = runtime.chromium.launch(executable_path=os.environ.get("SIMPLEOFFICE_SMS_CHROMIUM") or None)
            except Error as exc:
                if "Executable doesn't exist" in str(exc):
                    self.skipTest("install Playwright Chromium")
                raise
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                origin = f"http://127.0.0.1:{server.server_port}"
                context = browser.new_context(service_workers="block", user_agent="SimpleOffice4Me-Android/fixture")
                context.add_cookies([{"name": name, "value": cookie.value, "url": origin}])
                page = context.new_page()
                page.goto(origin + "/communication/sms")
                section = page.locator("#sms-device-import")
                expect(section).to_be_hidden()
                page.evaluate("""() => {
                    const channel = new MessageChannel();
                    channel.port1.onmessage = event => {
                        const request = JSON.parse(event.data);
                        window.validDateRequest = request.from === '2025-06-15' && request.through === ''
                            && typeof request.csrf === 'string' && request.csrf.length >= 32
                            && Object.keys(request).length === 5;
                        window.stages = [...(window.stages || []), request.stage];
                        const ticket = 'a'.repeat(32);
                        const emptyProvider = request.from === '2025-06-16';
                        const successfulRange = request.from === '2025-06-14' && request.through === '2025-06-15';
                        const answer = request.stage === 'preview'
                            ? (request.through && !successfulRange
                                ? {state: 'denied'}
                                : {state: 'preview', preview: ticket,
                                    added: emptyProvider ? 0 : 2, already: emptyProvider ? 0 : 1})
                            : (successfulRange && request.preview === ticket
                                ? {state: 'ok', added: 2, already: 0}
                                : {state: request.preview === ticket ? 'preview_changed' : 'unauthorized'});
                        channel.port1.postMessage(JSON.stringify(answer));
                    };
                    window.postMessage('simpleoffice:sms-device-import', location.origin, [channel.port2]);
                }""")
                expect(section).to_be_visible()
                section.locator("#sms-device-from").fill("2025-06-15")
                button = section.locator("#sms-device-preview")
                commit = section.locator("#sms-device-commit")
                expect(commit).to_be_hidden()
                button.click()
                status = section.locator("#sms-device-status")
                expect(status).to_contain_text("2 new messages, 1 already archived. Nothing saved yet.")
                expect(commit).to_be_visible()
                self.assertEqual(["preview"], page.evaluate("window.stages"))
                self.assertTrue(page.evaluate("window.validDateRequest"))
                expect(status).to_contain_text("After reinstalling or switching phones")
                discard = section.locator("#sms-device-discard")
                expect(discard).to_be_visible()
                discard.click()
                expect(status).to_contain_text("SMS import cancelled")
                expect(discard).to_be_hidden()
                expect(commit).to_be_hidden()
                expect(button).to_be_focused()
                self.assertEqual(["preview"], page.evaluate("window.stages"))
                button.click()
                expect(commit).to_be_visible()
                commit.click()
                expect(status).to_contain_text("changed since the preview")
                expect(commit).to_be_hidden()
                self.assertEqual(["preview", "preview", "commit"], page.evaluate("window.stages"))
                button.click()
                expect(commit).to_be_visible()
                section.locator("#sms-device-through").fill("2025-06-15")
                expect(commit).to_be_hidden()
                button.click()
                expect(status).to_contain_text("did not grant")
                expect(button).to_be_enabled()
                section.locator("#sms-device-from").fill("2025-06-16")
                section.locator("#sms-device-through").fill("")
                button.click()
                expect(status).to_contain_text("0 new messages, 0 already archived. Nothing saved yet.")
                expect(commit).to_be_hidden()
                self.assertEqual(origin + "/communication/sms", page.url)

                backup = page.locator("#sms-device-backup")
                expect(backup).to_be_hidden()
                section.locator("#sms-device-from").fill("2025-06-14")
                section.locator("#sms-device-through").fill("2025-06-15")
                button.click()
                expect(commit).to_be_visible()
                expect(backup).to_be_hidden()
                # The stand-in only returns counters. Seed the persisted rows
                # the real native bridge would write, plus a later decoy.
                initial = {"source": "c" * 32, "provider_id": 1, "date_ms": 1750000001000,
                           "direction": "inbox", "address": "Synthetic", "body": "Test SMS only"}
                archive = SmsArchive(Path(app.config["DOCUMENT_ROOT"]), "owner")
                archive.append([initial, {**initial, "provider_id": 2},
                                {**initial, "provider_id": 3, "date_ms": initial["date_ms"] + 86400000}])
                with page.expect_navigation(wait_until="domcontentloaded"):
                    commit.click()
                expect(backup).to_be_hidden()  # No native channel on this document yet.
                page.evaluate("""() => {
                    const channel = new MessageChannel();
                    window.postMessage('simpleoffice:sms-device-import', location.origin, [channel.port2]);
                }""")
                expect(status).to_contain_text("2 messages added")
                expect(backup).to_be_visible()
                expect(backup.locator("#sms-device-backup-range")).to_have_text("2025-06-14 through 2025-06-15")
                with page.expect_response(lambda response: response.url.endswith("/communication/sms/backup-range")
                                          and response.request.method == "POST") as result:
                    backup.locator('button[type="submit"]').click()
                self.assertEqual(200, result.value.status)
                expect(page.locator("[data-sms-range-count]")).to_have_text("2")
                save_form = page.locator('form:has(button[name="stage"][value="save"])')
                expect(save_form.locator('[name="date_from"]')).to_have_value("2025-06-14")
                expect(save_form.locator('[name="date_to"]')).to_have_value("2025-06-15")
                page.goto(origin + "/communication/sms")
                page.evaluate("""() => {
                    const channel = new MessageChannel();
                    window.postMessage('simpleoffice:sms-device-import', location.origin, [channel.port2]);
                }""")
                expect(section).to_be_visible()
                expect(backup).to_be_hidden()

                # A repeated import can go straight to reviewing the already
                # archived range, without triggering any native commit.
                page.reload()
                page.evaluate("""() => {
                    const channel = new MessageChannel();
                    window.repeatedStages = [];
                    channel.port1.onmessage = event => {
                        const request = JSON.parse(event.data);
                        window.repeatedStages.push(request.stage);
                        channel.port1.postMessage(JSON.stringify({
                            state: 'preview', preview: 'b'.repeat(32),
                            added: 0, already: request.from === '2025-06-16' ? 0 : 2
                        }));
                    };
                    window.postMessage('simpleoffice:sms-device-import', location.origin, [channel.port2]);
                }""")
                expect(section).to_be_visible()
                section.locator("#sms-device-from").fill("2025-06-16")
                section.locator("#sms-device-through").fill("2025-06-16")
                button.click()
                expect(status).to_contain_text("0 new messages, 0 already archived")
                expect(backup).to_be_hidden()
                section.locator("#sms-device-from").fill("2025-06-14")
                section.locator("#sms-device-through").fill("")
                button.click()
                expect(status).to_contain_text("0 new messages, 2 already archived")
                expect(backup).to_be_hidden()
                section.locator("#sms-device-through").fill("2025-06-15")
                button.click()
                expect(backup).to_be_visible()
                expect(commit).to_be_hidden()
                discard.click()
                expect(backup).to_be_hidden()
                button.click()
                expect(backup).to_be_visible()
                section.locator("#sms-device-through").fill("2025-06-16")
                expect(backup).to_be_hidden()
                section.locator("#sms-device-through").fill("2025-06-15")
                button.click()
                expect(backup).to_be_visible()
                self.assertEqual(["preview"] * 5, page.evaluate("window.repeatedStages"))
                with page.expect_response(lambda response: response.url.endswith("/communication/sms/backup-range")
                                          and response.request.method == "POST") as repeated:
                    backup.locator('button[type="submit"]').click()
                self.assertEqual(200, repeated.value.status)
                expect(page.locator("[data-sms-range-count]")).to_have_text("2")

                # Capture only the native response timeout; keep real DOM events
                # and the local archive route without waiting two minutes.
                page.add_init_script("""(() => {
                    const later = window.setTimeout.bind(window);
                    window.setTimeout = (callback, delay, ...args) => {
                        if (delay !== 120000) return later(callback, delay, ...args);
                        window.expireSmsImport = callback;
                        return later(callback, delay, ...args);
                    };
                })();""")
                page.goto(origin + "/communication/sms")
                page.evaluate("""() => {
                    const channel = new MessageChannel();
                    window.oldSmsPort = channel.port1;
                    window.oldSmsRequests = [];
                    channel.port1.onmessage = event => window.oldSmsRequests.push(JSON.parse(event.data));
                    window.postMessage('simpleoffice:sms-device-import', location.origin, [channel.port2]);
                }""")
                button.click()
                page.wait_for_function(
                    "() => window.oldSmsRequests.length === 1 && typeof window.expireSmsImport === 'function'"
                )
                page.evaluate("() => window.expireSmsImport()")
                expect(status).to_contain_text("did not respond in time")
                expect(button).to_be_disabled()
                page.evaluate("""async () => {
                    window.oldSmsPort.postMessage(JSON.stringify({
                        state: 'preview', preview: 'd'.repeat(32), added: 1, already: 0
                    }));
                    const another = new MessageChannel();
                    window.postMessage('simpleoffice:sms-device-import', location.origin, [another.port2]);
                    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
                }""")
                expect(commit).to_be_hidden()
                expect(backup).to_be_hidden()
                expect(button).to_be_disabled()
                with page.expect_navigation(wait_until="domcontentloaded"):
                    section.get_by_role("button", name="Reload archive").click()
                expect(section).to_be_hidden()
                page.evaluate("""() => {
                    const channel = new MessageChannel();
                    window.postMessage('simpleoffice:sms-device-import', location.origin, [channel.port2]);
                }""")
                expect(button).to_be_enabled()
            finally:
                browser.close()
                server.shutdown()
                thread.join(timeout=5)
