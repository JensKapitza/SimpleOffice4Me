"""Render and exercise our controls without Font Awesome in Chromium."""
from __future__ import annotations

import importlib.util
import os
import unittest
from pathlib import Path
from types import SimpleNamespace

from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ("mobile_viewport", "password_toggle", "scroll_to_top")
PROFILES = (
    (390, "de", "Passwort anzeigen", "Passwort verbergen", "Zurück", "Nach oben scrollen"),
    (1280, "en", "Show password", "Hide password", "Back", "Scroll to top"),
)


@unittest.skipUnless(importlib.util.find_spec("playwright"), "install the optional web-export extra")
class FontAwesomeFallbackBrowserTests(unittest.TestCase):
    def test_password_back_and_scroll_need_no_icon_font(self):
        from playwright.sync_api import expect, sync_playwright

        with sync_playwright() as pw, pw.chromium.launch(executable_path=os.getenv("CHROME_BIN")) as browser:
            for width, language, show, hide, back, up in PROFILES:
                with self.subTest(width=width), browser.new_context(
                    viewport={"width": width, "height": 700}, reduced_motion="reduce",
                ) as context:
                    page = context.new_page()
                    page.route("https://simpleoffice-fixture.test/**", lambda route: route.fulfill(body=""))
                    page.goto("https://simpleoffice-fixture.test/before")
                    page.goto("https://simpleoffice-fixture.test/test")
                    page.set_content(f"""<!doctype html><html lang="{language}">
                        <meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
                        <body><nav class="app-navbar navbar"><div class="container-fluid">
                        <a class="navbar-brand" href="/">SimpleOffice</a></div></nav>
                        <form id="login"><label for="password">Password</label>
                        <input type="password" class="form-control" id="password" value="test-password">
                        </form><div style="height:1400px"></div></body></html>""")
                    page.add_style_tag(path=ROOT / "static/vendor/bootstrap-5.3.8/css/bootstrap.min.css")
                    page.evaluate(f'window.SimpleOfficeAndroid = {{}}; window.SimpleOfficeI18n = '
                                  f'{{text: (de, en) => "{language}" === "en" ? en : de}};')
                    for script in SCRIPTS:
                        page.add_script_tag(path=ROOT / f"static/js/{script}.js")
                    toggle = page.get_by_role("button", name=show, exact=True)
                    expect(toggle).to_have_text(show, use_inner_text=True)
                    toggle.press("Enter")
                    password = page.locator("#password")
                    expect(password).to_have_attribute("type", "text")
                    toggle = page.get_by_role("button", name=hide, exact=True)
                    expect(toggle).to_be_focused()
                    expect(toggle).to_have_text(hide, use_inner_text=True)
                    toggle.press("Space")
                    expect(password).to_have_attribute("type", "password")
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))

                    scroll_up = page.get_by_role("button", name=up, exact=True)
                    expect(scroll_up).to_have_count(0)
                    page.evaluate("window.scrollTo(0, 900)")
                    expect(scroll_up).to_have_text(up, use_inner_text=True)
                    scroll_up.press("Enter")
                    page.wait_for_function("window.scrollY === 0")
                    button_back = page.get_by_role("button", name=back, exact=True)
                    expect(button_back).to_have_text(back, use_inner_text=True)
                    button_back.press("Enter")
                    expect(page).to_have_url("https://simpleoffice-fixture.test/before")

    def test_editor_and_bank_account_buttons_keep_visible_labels(self):
        from playwright.sync_api import expect, sync_playwright

        renderer = Environment(loader=ChoiceLoader([
            DictLoader({
                "layout.html": "{% block body %}{% endblock %}",
                "documents/nav.html": "",
            }),
            FileSystemLoader(ROOT / "templates"),
        ]))
        renderer.globals["url_for"] = lambda *_, **__: "/unused"
        renderer.globals["get_flashed_messages"] = lambda: []
        with sync_playwright() as pw, pw.chromium.launch(executable_path=os.getenv("CHROME_BIN")) as browser:
            for width, language, undo, align, delete, remove in (
                (390, "de", "Rückgängig", "Linksbündig", "Löschen", "Bankkonto entfernen"),
                (1280, "en", "Undo", "Align left", "Delete", "Remove bank account"),
            ):
                with self.subTest(width=width), browser.new_context(
                    viewport={"width": width, "height": 700},
                ) as context:
                    page = context.new_page()
                    # Supply real template rendering but not unrelated application endpoints.
                    page.route("**/unused", lambda route: route.abort())
                    page.set_content(renderer.get_template("documents/business_template_editor.html").render(
                        g=SimpleNamespace(language=language),
                        business={"seller_bank_accounts": [
                            {"account_id": "test", "label": "Test", "iban": "DE001", "currency": "EUR"}
                        ]},
                        template_row={"template_id": "fixture"},
                        layout={},
                        preview_tokens={},
                        tokens=[],
                        is_admin=True,
                    ))
                    page.add_style_tag(path=ROOT / "static/vendor/bootstrap-5.3.8/css/bootstrap.min.css")
                    page.add_style_tag(path=ROOT / "static/css/business-template-editor.css")
                    page.add_script_tag(path=ROOT / "static/js/company-bank-accounts.js")
                    for label in (undo, align, delete):
                        expect(page.get_by_role("button", name=label, exact=True)).to_have_text(
                            label, use_inner_text=True,
                        )
                    buttons = page.get_by_role("button", name=remove, exact=True)
                    expect(buttons).to_have_text([remove], use_inner_text=True)
                    page.locator("[data-add-bank-account]").press("Enter")
                    expect(buttons).to_have_text([remove, remove], use_inner_text=True)
                    buttons.last.press("Enter")
                    expect(buttons).to_have_count(1)

    def test_quick_search_and_mobile_launcher_work_without_font_awesome(self):
        from playwright.sync_api import expect, sync_playwright

        # Render the actual quick-search form, without unrelated navigation/session setup.
        nav = (ROOT / "templates/documents/nav.html").read_text(encoding="utf-8")
        form_start = nav.index('<form method="get" action="{{ url_for(\'documents.quick_search\') }}')
        form_end = nav.index("</form>", form_start) + len("</form>")
        launcher = (ROOT / "templates/v3_command_palette.html").read_text(encoding="utf-8")
        mobile_start = launcher.index('<button type="button" class="btn btn-primary rounded-pill')
        mobile_end = launcher.index("</button>", mobile_start) + len("</button>")
        renderer = Environment()
        renderer.globals["url_for"] = lambda *_: "/search"
        with sync_playwright() as pw, pw.chromium.launch(executable_path=os.getenv("CHROME_BIN")) as browser:
            for width, language, search, results, palette in (
                (390, "de", "Suchen", "Treffer", "Globale Suche"),
                (1280, "en", "Search", "Results", "Global search"),
            ):
                with self.subTest(width=width), browser.new_context(
                    viewport={"width": width, "height": 700}, reduced_motion="reduce",
                ) as context:
                    page = context.new_page()
                    page.route("https://simpleoffice-fixture.test/**", lambda route: route.fulfill(body=""))
                    page.goto("https://simpleoffice-fixture.test/app")
                    widgets = renderer.from_string(
                        nav[form_start:form_end] + launcher[mobile_start:mobile_end],
                    ).render(g=SimpleNamespace(language=language), request=SimpleNamespace(endpoint="app"))
                    page.set_content(f"""<!doctype html><html lang="{language}">
                        <meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
                        <body style="height:1500px;background:#082947">{widgets}</body></html>""")
                    page.add_style_tag(path=ROOT / "static/vendor/bootstrap-5.3.8/css/bootstrap.min.css")
                    page.add_style_tag(path=ROOT / "static/css/v3_command_palette.css")
                    page.add_script_tag(path=ROOT / "static/js/scroll_to_top.js")
                    page.evaluate("window.scrollTo(0, 900)")
                    mobile = page.get_by_role("button", name=palette, exact=True)
                    expect(mobile).to_have_text(palette, use_inner_text=True)
                    expect(mobile).to_have_attribute("data-v3-search-open", "")
                    up = page.get_by_role("button", name="Nach oben scrollen" if language == "de" else "Scroll to top")
                    expect(up).to_be_visible()
                    self.assertLess(mobile.bounding_box()["x"] + mobile.bounding_box()["width"],
                                    up.bounding_box()["x"])

                    field = page.locator("#global-quick-search")
                    field.fill("test entry")
                    submit = page.get_by_role("button", name=search, exact=True)
                    expect(submit).to_have_text(search, use_inner_text=True)
                    expect(page.get_by_text(results, exact=True)).to_be_visible()
                    submit.press("Enter")
                    expect(page).to_have_url("https://simpleoffice-fixture.test/search?q=test+entry")
