"""Synthetic virtual reaction course keyboard boundary, no hardware or child data."""
import os
import unittest

from app import app
from tests.http_api_fixture import PublicHttpTestCase
from tests.test_inventory_work_hub_browser import app_origin

PAGE = "/kids/reaktionsparcours/"


@unittest.skipUnless(os.getenv("SIMPLEOFFICE_KIDS_REACTION_KEYBOARD_BROWSER") == "1", "Named virtual reaction keyboard gate")
class KidsReactionKeyboardBrowserTests(PublicHttpTestCase):
    def test_virtual_round_active_focus_repeat_retry_and_explicit_stop(self):
        from playwright.sync_api import expect, sync_playwright

        cookie_name = app.config.get("SESSION_COOKIE_NAME", "session")
        with app_origin(drain_requests=True) as origin, sync_playwright() as runtime:
            browser = runtime.chromium.launch(executable_path=os.getenv("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH") or None)
            try:
                for lang, width in (("de", 390), ("en", 1280)):
                    with self.subTest(lang=lang, width=width):
                        with self.client.session_transaction() as state:
                            state["simpleoffice_language"] = lang
                        cookie = self.client.get_cookie(cookie_name)
                        with browser.new_context(viewport={"width": width, "height": 850}, is_mobile=width == 390,
                                                 has_touch=width == 390, service_workers="block") as context:
                            context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/") else route.abort())
                            context.add_init_script("""(() => {window.syntheticSerialCalls=0;
                                Object.defineProperty(navigator,'serial',{value:{requestPort(){window.syntheticSerialCalls++;throw Error('No hardware');},getPorts(){window.syntheticSerialCalls++;throw Error('No hardware');}}});})();""")
                            context.add_cookies([{"name": cookie_name, "value": cookie.value, "url": origin}])
                            page = context.new_page(); page.bring_to_front(); posts = []; errors = []
                            page.on("pageerror", lambda e: errors.append(e.stack or str(e)))
                            page.on("request", lambda request: posts.append(request.url) if request.method == "POST" else None)
                            self.assertEqual(200, page.goto(origin + "/kids/").status)
                            link = page.locator(f'main a[href="{PAGE}"]'); expect(link).to_be_visible(); link.focus(); expect(link).to_be_focused()
                            page.keyboard.press("Enter"); expect(page).to_have_url(origin + PAGE); page.bring_to_front(); expect(page.locator("html")).to_have_attribute("lang", lang)
                            start, stop, area, mode = (page.locator(f"[data-{name}]") for name in ("start", "stop", "keyboard", "mode"))
                            target, score, rows = (page.locator(f"[data-{name}]") for name in ("target", "score", "results"))
                            hit = "Treffer: " if lang == "de" else "Hits: "
                            error = "Falsche Drücke: " if lang == "de" else "Wrong presses: "
                            idle = "Keine aktive Station" if lang == "de" else "No active station"
                            expect(score).to_contain_text(hit + "0"); area.focus(); expect(area).to_be_focused(); page.keyboard.press("1"); expect(target).to_have_text(idle); expect(rows.locator("tr")).to_have_count(0)
                            start.focus(); expect(start).to_be_focused(); start.press("Enter"); expect(area).to_be_focused()
                            expect(target).to_have_text("Station 1 · Taste 1" if lang == "de" else "Station 1 · Key 1")
                            page.keyboard.down("1"); page.keyboard.down("1"); page.keyboard.up("1")  # actual trusted repeat
                            expect(score).to_contain_text(hit + "1"); expect(score).to_contain_text(error + "0")
                            expect(target).to_have_text("Station 2 · Taste 2" if lang == "de" else "Station 2 · Key 2")
                            stop.focus(); expect(stop).to_be_focused(); page.keyboard.press("2"); expect(score).to_contain_text(hit + "1")
                            area.focus(); page.keyboard.press("2"); page.keyboard.press("3"); expect(score).to_contain_text(hit + "3"); expect(rows.locator("tr")).to_have_count(3); expect(target).to_have_text(idle)
                            page.keyboard.press("1"); expect(score).to_contain_text(hit + "3")
                            mode.focus(); expect(mode).to_be_focused(); mode.press("End"); expect(mode).to_have_value("ordered")
                            start.focus(); expect(start).to_be_focused(); start.press("Enter"); expect(area).to_be_focused(); page.keyboard.press("2")
                            expect(score).to_contain_text(error + "1"); expect(target).to_have_text(idle)
                            retry = page.locator("[data-continue]"); expect(retry).to_be_visible(); page.keyboard.press("1"); expect(score).to_contain_text(hit + "0")
                            retry.focus(); expect(retry).to_be_focused(); retry.press("Enter"); expect(area).to_be_focused(); expect(target).to_have_text("Station 1 · Taste 1" if lang == "de" else "Station 1 · Key 1")
                            expect(retry).to_be_visible(timeout=11000)  # real browser 8 s timeout, no injected clock
                            expect(target).to_have_text(idle); expect(score).to_contain_text(("Verpasst: " if lang == "de" else "Missed: ") + "1")
                            retry.focus(); retry.press("Enter"); expect(area).to_be_focused()
                            page.keyboard.press("1"); expect(score).to_contain_text(hit + "1")
                            stop.focus(); expect(stop).to_be_focused(); page.keyboard.press("Enter"); expect(target).to_have_text(idle); expect(stop).to_be_disabled(); expect(start).to_be_enabled()
                            area.focus(); expect(area).to_be_focused(); page.keyboard.press("1"); expect(score).to_contain_text(hit + "0"); expect(rows.locator("tr")).to_have_count(0)
                            self.assertEqual([], errors); self.assertEqual(0, page.evaluate("window.syntheticSerialCalls")); self.assertEqual([], posts)
            finally:
                browser.close()
