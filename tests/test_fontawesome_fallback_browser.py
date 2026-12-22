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

    def test_calendar_address_copy_announces_success_and_failure_with_or_without_icon_css(self):
        from playwright.sync_api import expect, sync_playwright

        address = "https://calendar.example.invalid/dav/team"
        origin = "https://simpleoffice-fixture.test"
        with sync_playwright() as pw, pw.chromium.launch(executable_path=os.getenv("CHROME_BIN")) as browser:
            for with_font, language, heading, label, copied, failed in (
                (False, "de", "Kalender", "Adresse kopieren", "Kopiert.",
                 "Kopieren nicht möglich. Bitte die Adresse manuell kopieren."),
                (True, "en", "Calendar", "Copy address", "Copied.",
                 "Could not copy. Please copy the address manually."),
            ):
                with self.subTest(with_font=with_font, language=language), browser.new_context(
                    viewport={"width": 390 if language == "de" else 1280, "height": 700},
                    permissions=["clipboard-read", "clipboard-write"], reduced_motion="reduce",
                ) as context:
                    page = context.new_page()
                    page.route(f"{origin}/**", lambda route: route.fulfill(body=""))
                    page.goto(f"{origin}/calendar")
                    page.set_content(f"""<!doctype html><html lang="{language}">
                        <meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
                        <body><main class="container-xl"><header><h1>{heading}</h1></header>
                        <div style="height:850px"></div>
                        <section id="caldav"><code>{address}</code><code></code></section>
                        <div style="height:850px"></div></main></body></html>""")
                    page.add_style_tag(path=ROOT / "static/vendor/bootstrap-5.3.8/css/bootstrap.min.css")
                    if with_font:
                        page.add_style_tag(path=ROOT / "static/vendor/fontawesome-7.3.1/css/all.min.css")
                    page.evaluate(f'window.SimpleOfficeI18n = '
                                  f'{{text: (de, en) => "{language}" === "en" ? en : de}};')
                    page.add_script_tag(path=ROOT / "static/js/calendar_quick_wins.js")
                    button = page.get_by_role("button", name=f"{label}: {address}", exact=True)
                    status = page.locator("#caldav").get_by_role("status")
                    expect(page.locator("[data-copy-calendar-value]")).to_have_count(1)
                    expect(button).to_have_text(label, use_inner_text=True)
                    expect(status).to_have_text("")
                    button.evaluate("node => node.scrollIntoView({block: 'center', behavior: 'instant'})")
                    page.wait_for_function("window.scrollY > 0")
                    button.evaluate("node => node.focus({preventScroll: true})")
                    scroll_top = page.evaluate("window.scrollY")
                    page.keyboard.press("Enter")
                    expect(status).to_have_text(copied, use_inner_text=True)
                    self.assertEqual(address, page.evaluate("navigator.clipboard.readText()"))
                    expect(button).to_be_focused()
                    self.assertEqual(scroll_top, page.evaluate("window.scrollY"))

                    messages = []
                    page.on("console", lambda message: messages.append(message.text))
                    page.evaluate("""Object.defineProperty(navigator.clipboard, 'writeText', {
                        value: async (value) => { throw new Error(value); },
                    })""")
                    page.keyboard.press("Space")
                    expect(status).to_have_text(failed, use_inner_text=True)
                    expect(button).to_be_focused()
                    self.assertEqual(scroll_top, page.evaluate("window.scrollY"))
                    self.assertFalse(any(address in message for message in messages))

    def test_mail_reader_status_stays_readable_and_can_be_hidden_without_font_awesome(self):
        from playwright.sync_api import expect, sync_playwright

        template = (ROOT / "templates/documents/mail_reader.html").read_text(encoding="utf-8")
        table_start = template.index('<table class="table table-sm table-hover align-middle mb-0 mail-message-table"')
        table_end = template.index("</table>", table_start) + len("</table>")
        renderer = Environment(autoescape=True)
        renderer.globals["url_for"] = lambda endpoint, **kwargs: "/mail/view?uid=" + str(kwargs["uid"])
        mail_table = renderer.from_string(template[table_start:table_end])
        messages = [
            {"uid": 1, "seen": False, "subject": "Upcoming fixture appointment", "from": "First sender"},
            {"uid": 2, "seen": True, "subject": "Previous fixture appointment", "from": "Second sender"},
        ]
        origin = "https://simpleoffice-fixture.test"
        with sync_playwright() as pw, pw.chromium.launch(executable_path=os.getenv("CHROME_BIN")) as browser:
            for width, language, unread, read in (
                (320, "de", "Ungelesen", "Gelesen"),
                (1280, "en", "Unread", "Read"),
            ):
                with self.subTest(width=width), browser.new_context(
                    viewport={"width": width, "height": 700}, forced_colors="active",
                ) as context:
                    page = context.new_page()
                    page.route(f"{origin}/**", lambda route: route.fulfill(body=""))
                    page.goto(f"{origin}/mail")
                    markup = mail_table.render(
                        g=SimpleNamespace(language=language),
                        messages=messages,
                        selected={"id": "test-account"},
                        mailbox={"page": 1},
                    )
                    page.set_content(f"""<!doctype html><html lang="{language}">
                        <meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
                        <body><label><input type="checkbox" data-mail-column-toggle="status">Status</label>
                        <main style="width:min(100%, 350px)"><div class="table-responsive">{markup}</div></main>
                        </body></html>""")
                    page.add_style_tag(path=ROOT / "static/vendor/bootstrap-5.3.8/css/bootstrap.min.css")
                    page.add_style_tag(path=ROOT / "static/css/mail_list.css")
                    page.add_script_tag(path=ROOT / "static/js/mail_list.js")
                    statuses = page.locator("tbody [data-mail-col='status']")
                    expect(statuses).to_have_text([unread, read], use_inner_text=True)
                    expect(statuses.first.locator("strong")).to_have_text(unread)
                    self.assertTrue(statuses.evaluate_all(
                        "cells => cells.every(cell => cell.clientWidth >= cell.scrollWidth)",
                    ))
                    toggle = page.get_by_role("checkbox", name="Status")
                    toggle.press("Space")
                    expect(statuses.first).to_be_hidden()
                    expect(statuses.last).to_be_hidden()
                    toggle.press("Space")
                    expect(statuses.first).to_be_visible()
                    expect(statuses.last).to_be_visible()
                    subject = page.get_by_role("link", name=messages[0]["subject"])
                    expect(subject).to_be_visible()
                    self.assertGreater(subject.bounding_box()["width"], 100)
                    subject.press("Enter")
                    expect(page).to_have_url(f"{origin}/mail/view?uid=1")

    def test_vault_favorites_and_individual_only_contacts_have_text_without_icons(self):
        from playwright.sync_api import expect, sync_playwright

        vault_source = (ROOT / "templates/vault/index.html").read_text(encoding="utf-8")
        vault_start = vault_source.index("{% for row in entries %}")
        vault_end_token = "{% endfor %}"
        vault_end = vault_source.index(vault_end_token, vault_start) + len(vault_end_token)
        contacts_source = (ROOT / "templates/documents/contact_duplicates.html").read_text(encoding="utf-8")
        contact_loop = contacts_source.index('<article class="list-group-item py-3">')
        contact_start = contacts_source.index("{% if pair.bulk_eligible %}", contact_loop)
        contact_end_token = "{% endif %}"
        contact_end = contacts_source.index(contact_end_token, contact_start) + len(contact_end_token)
        renderer = Environment(autoescape=True)
        renderer.globals["url_for"] = lambda _endpoint, **kwargs: "/vault/fixture/" + str(kwargs["entry_id"])
        vault_entries = renderer.from_string(vault_source[vault_start:vault_end])
        contact_choice = renderer.from_string(contacts_source[contact_start:contact_end])
        origin = "https://simpleoffice-fixture.test"
        contacts = {"left": {"contact_id": "left"}, "right": {"contact_id": "right"}}
        with sync_playwright() as pw, pw.chromium.launch(executable_path=os.getenv("CHROME_BIN")) as browser:
            for width, language, favorite, single, select_pair in (
                (320, "de", "Favorit", "Nur einzeln zusammenführen", "Kontaktpaar auswählen"),
                (1280, "en", "Favorite", "Individual merge only", "Select contact pair"),
            ):
                with self.subTest(width=width), browser.new_context(
                    viewport={"width": width, "height": 700}, forced_colors="active",
                ) as context:
                    page = context.new_page()
                    page.route(f"{origin}/**", lambda route: route.fulfill(body=""))
                    page.goto(f"{origin}/fixtures")
                    translator = {
                        "duplicates.individual_only": single,
                        "duplicates.select_pair": select_pair,
                    }.__getitem__
                    vault = vault_entries.render(g=SimpleNamespace(language=language), entries=[
                        {"entry_id": "saved", "name": "Marked test entry", "favorite": True, "type": "Fixture"},
                        {"entry_id": "usual", "name": "Ordinary test entry", "favorite": False, "type": "Fixture"},
                    ])
                    bulk = contact_choice.render(pair={**contacts, "bulk_eligible": True}, tr=translator)
                    review = contact_choice.render(pair={**contacts, "bulk_eligible": False}, tr=translator)
                    page.set_content(f"""<!doctype html><html lang="{language}">
                        <meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
                        <body><div class="list-group">{vault}</div><form id="bulk-merge-form"></form>
                        <section id="bulk-fixture" class="row m-0">{bulk}</section>
                        <section id="review-fixture" class="row m-0">{review}</section></body></html>""")
                    page.add_style_tag(path=ROOT / "static/vendor/bootstrap-5.3.8/css/bootstrap.min.css")
                    saved = page.get_by_role("link", name=f"Marked test entry {favorite} Fixture")
                    expect(saved.get_by_text(favorite, exact=True)).to_be_visible()
                    expect(page.get_by_role("link", name="Ordinary test entry Fixture")).to_be_visible()
                    expect(page.locator("#review-fixture").get_by_text(single, exact=True)).to_be_visible()
                    expect(page.locator("#review-fixture").get_by_role("checkbox")).to_have_count(0)
                    checkbox = page.locator("#bulk-fixture").get_by_role("checkbox", name=select_pair)
                    checkbox.press("Space")
                    expect(checkbox).to_be_checked()
                    self.assertEqual(["left:right"], page.eval_on_selector(
                        "#bulk-merge-form", "form => new FormData(form).getAll('pairs')",
                    ))
                    saved.press("Enter")
                    expect(page).to_have_url(f"{origin}/vault/fixture/saved")

    def test_project_activity_types_and_links_stay_visible_without_font_awesome(self):
        from playwright.sync_api import expect, sync_playwright

        renderer = Environment(
            loader=ChoiceLoader([
                DictLoader({
                    "layout.html": "{% block body %}{% endblock %}",
                    "documents/nav.html": "",
                }),
                FileSystemLoader(ROOT / "templates"),
            ]),
            autoescape=True,
        )
        def activity_url(endpoint, **kwargs):
            if endpoint == "documents.project_issue_detail":
                return f"/documents/projects/fixture/issues/{kwargs['issue_number']}"
            if endpoint == "documents.project_wiki" and "page" in kwargs:
                return f"/documents/projects/fixture/wiki?page={kwargs['page']}"
            return "/fixture"

        renderer.globals["url_for"] = activity_url
        origin = "https://simpleoffice-fixture.test"
        events = [
            {"kind": "git_commit", "reference": "commit:abc", "short_sha": "abc"},
            {"kind": "wiki_updated", "reference": "wiki:home"},
            {"kind": "issue_created", "reference": "issue:1"},
            {"kind": "other", "reference": ""},
        ]
        for event in events:
            event.update(summary="Same title for all types", actor="Fixture user", at="2026-12-22")
        with sync_playwright() as pw, pw.chromium.launch(executable_path=os.getenv("CHROME_BIN")) as browser:
            for width, language, commit, generic, open_label in (
                (320, "de", "Git-Commit", "Aktivität", "Öffnen"),
                (1280, "en", "Git commit", "Activity", "Open"),
            ):
                with self.subTest(width=width), browser.new_context(
                    viewport={"width": width, "height": 700}, forced_colors="active",
                ) as context:
                    page = context.new_page()
                    page.route(f"{origin}/**", lambda route: route.fulfill(body=""))
                    page.goto(f"{origin}/fixture")
                    content = renderer.get_template("documents/project_activity.html").render(
                        g=SimpleNamespace(language=language),
                        project={"project_id": "fixture", "title": "Synthetic project"},
                        events=events,
                    )
                    page.set_content(f"""<!doctype html><html lang="{language}">
                        <meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
                        <body>{content}</body></html>""")
                    page.add_style_tag(path=ROOT / "static/vendor/bootstrap-5.3.8/css/bootstrap.min.css")
                    page.add_style_tag(path=ROOT / "static/css/project_tracker.css")
                    rows = page.locator(".project-activity-row")
                    labels = rows.locator("[data-activity-kind]")
                    expect(labels).to_have_text([commit, "Wiki", "Issue", generic], use_inner_text=True)
                    for item in labels.all():
                        expect(item).to_be_visible()
                    expect(rows.nth(1).get_by_role("link", name=open_label)).to_have_attribute(
                        "href", "/documents/projects/fixture/wiki?page=home",
                    )
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                    rows.nth(2).get_by_role("link", name=open_label).press("Enter")
                    expect(page).to_have_url(f"{origin}/documents/projects/fixture/issues/1")

    def test_floorplan_pin_types_stay_visible_and_tapping_selects_the_same_asset(self):
        from playwright.sync_api import expect, sync_playwright

        renderer = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True)
        layout = renderer.from_string("""<!doctype html><html lang="{{ g.language }}">
            <meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
            {% from "site_visits/_floorplan_pin.html" import floorplan_pin with context %}
            <body><main data-site-visit><select data-room-select>
            <option value="">Unassigned</option><option value="room">Fixture room</option></select>
            <div class="site-map" data-map>
            <div class="site-room" style="left:0;top:0;width:100%;height:100%">
              {{ floorplan_pin(assets[0], "room") }}{{ floorplan_pin(assets[1], "room") }}
            </div><div class="site-unassigned">{{ floorplan_pin(assets[2]) }}</div>
            </div></main></body></html>""")
        assets = [
            {"asset_id": "router", "name": "Fixture router", "kind": "Broadband Router", "x": 0, "y": 0},
            {"asset_id": "server", "name": "Fixture host", "kind": "Backup server", "x": 100, "y": 35},
            {"asset_id": "other", "name": "Fixture equipment", "kind": "Equipment"},
        ]
        origin = "https://simpleoffice-fixture.test"
        with sync_playwright() as pw, pw.chromium.launch(executable_path=os.getenv("CHROME_BIN")) as browser:
            for width, language, other in ((320, "de", "Gerät"), (1280, "en", "Device")):
                with self.subTest(width=width), browser.new_context(
                    viewport={"width": width, "height": 700}, has_touch=True, forced_colors="active",
                ) as context:
                    page = context.new_page()
                    page.route(f"{origin}/**", lambda route: route.fulfill(body=""))
                    page.goto(f"{origin}/site-visits/fixture")
                    page.set_content(layout.render(g=SimpleNamespace(language=language), assets=assets))
                    page.add_style_tag(path=ROOT / "static/vendor/bootstrap-5.3.8/css/bootstrap.min.css")
                    page.add_style_tag(path=ROOT / "static/css/app.css")
                    page.add_script_tag(path=ROOT / "static/js/site_visits.js")
                    router = page.get_by_role("button", name="Router: Fixture router")
                    host = page.get_by_role("button", name="Server: Fixture host")
                    rest = page.get_by_role("button", name=f"{other}: Fixture equipment")
                    for pin, kind in ((router, "Router"), (host, "Server"), (rest, other)):
                        label = pin.locator(".site-map-asset-kind")
                        expect(label).to_have_text(kind, use_inner_text=True)
                        expect(label).to_be_in_viewport(ratio=1)
                        self.assertTrue(label.evaluate("""label => {
                            const a = label.getBoundingClientRect();
                            const map = label.closest('[data-map]').getBoundingClientRect();
                            return a.left >= map.left && a.right <= map.right && a.top >= map.top;
                        }"""))
                        expect(pin.locator(".site-map-asset-name")).to_be_hidden()
                    expect(router).to_have_attribute("data-room", "room")
                    expect(host).to_have_attribute("title", "Fixture host · Backup server")
                    host.locator(".site-map-asset-kind").tap()
                    expect(page.locator("[data-asset-marker].is-selected")).to_have_attribute(
                        "data-asset-marker", "server",
                    )
                    expect(host.locator(".site-map-asset-name")).to_have_text("Fixture host")
                    expect(host.locator(".site-map-asset-name")).to_be_visible()
                    expect(page.locator("[data-room-select]")).to_have_value("room")
                    expect(page).to_have_url(f"{origin}/site-visits/fixture")
                    rest.press("Enter")
                    expect(page.locator("[data-asset-marker].is-selected")).to_have_attribute(
                        "data-asset-marker", "other",
                    )
                    expect(page.locator("[data-room-select]")).to_have_value("")
