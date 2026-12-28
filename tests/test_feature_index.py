import os
import re
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from threading import Thread
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
from werkzeug.security import generate_password_hash

from app import app
from app import db as database
from app.feature_index import SECTIONS, _page_url
from app.personnel import _ensure as ensure_personnel_schema


class FeatureIndexTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        saved = {key: app.config.get(key) for key in ("DATABASE", "DOCUMENT_ROOT", "TESTING")}
        self.addCleanup(app.config.update, saved)
        app.config.update(TESTING=True, DATABASE=str(root / "users.sqlite"), DOCUMENT_ROOT=str(root / "docs"))
        with app.app_context():
            database.ensure_auth_database()
            db = database.get_db()
            self.users = {}
            for username, admin in (("index-admin", 1), ("index-reader", 0)):
                self.users[username] = db.execute(
                    "INSERT INTO user(username,password,is_admin,created_at,updated_at) "
                    "VALUES (?,?,?,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                    (username, generate_password_hash("synthetische-passphrase"), admin),
                ).lastrowid
            db.commit()
        self.client = app.test_client()

    def login(self, username):
        with self.client.session_transaction() as state:
            state["user_id"] = self.users[username]
            state["simpleoffice_language"] = "de"

    def read_index(self):
        response = self.client.get("/funktionen")
        self.assertEqual(200, response.status_code)
        self.assertIn("no-store", response.headers["Cache-Control"])
        return BeautifulSoup(response.data, "html.parser").find("main")

    def test_keyboard_help_matches_the_users_language_and_search_availability(self):
        self.login("index-reader")
        for english, label in ((False, "Tastenkürzel"), (True, "Keyboard shortcuts")):
            with self.subTest(english=english):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = "en" if english else "de"
                for enabled in (False, True):
                    with patch("app.v3_search_routes.enabled", return_value=enabled):
                        index = self.read_index()
                        anchor = index.select_one("#feature-keyboard-help")
                        self.assertEqual("summary", anchor.name)
                        help_panel = index.select_one("#feature-keyboard-help-panel")
                        self.assertIs(anchor, help_panel.find(recursive=False))
                        self.assertEqual(label, help_panel.select_one("summary").get_text(strip=True))
                        self.assertFalse(help_panel.has_attr("open"))
                        self.assertFalse(help_panel.has_attr("tabindex"))
                        self.assertEqual("feature-keyboard-help", help_panel.summary["id"])
                        self.assertEqual("0", help_panel.summary["tabindex"])
                        self.assertIn("Tab", help_panel.get_text(" ", strip=True))
                        space = help_panel.select_one("[data-feature-menu-space]")
                        escape = help_panel.select_one("[data-feature-menu-escape]")
                        self.assertIsNotNone(space)
                        self.assertIsNotNone(escape)
                        self.assertIn("focused menu button" if english else "fokussierten Menüschalter", space.get_text(" ", strip=True))
                        self.assertIn("menu button" if english else "Menüschalter", escape.get_text(" ", strip=True))
                        search = help_panel.select_one("[data-feature-search-shortcut]")
                        self.assertIsNotNone(search)
                        self.assertEqual("palette" if enabled else "local", search["data-feature-search-shortcut"])
                        self.assertIn("command palette" if english and enabled else
                                      "Befehlspalette" if enabled else
                                      "visible, enabled search field" if english else "sichtbare, aktive Suchfeld",
                                      search.get_text(" ", strip=True))
                        keys = search.find_previous_sibling("dt")
                        self.assertIn("/", [key.get_text(strip=True) for key in keys.select("kbd")])
                        self.assertIn("K", keys.get_text(" ", strip=True))
                        self.assertEqual(["dt", "dd"] * 5, [child.name for child in help_panel.dl.find_all(recursive=False)])
                        guard = search.select_one("[data-feature-search-context]").get_text(" ", strip=True)
                        self.assertIn("editable fields" if english else "bearbeitbaren Feldern", guard)
                        self.assertIn("dialog" if english else "Dialog", guard)
                        self.assertIn("AltGr", guard)
                        self.assertIn("composition" if english else "Texteingabe-Komposition", guard)
                        if not enabled:
                            self.assertIn("open the navigation" if english else "Navigation öffnen", search.get_text(" ", strip=True))

    def test_global_keyboard_help_is_visible_link_and_opens_only_on_explicit_request(self):
        target = "/funktionen?help=keyboard#feature-keyboard-help"
        self.assertEqual("/auth/login", urlsplit(self.client.get("/funktionen?help=keyboard").location).path)
        for username in ("index-admin", "index-reader"):
            self.login(username)
            for language, label in (("de", "Tastenkürzel"), ("en", "Keyboard shortcuts")):
                with self.subTest(username=username, language=language):
                    with self.client.session_transaction() as state:
                        state["simpleoffice_language"] = language
                    for source in ("/documents/dashboard", "/funktionen"):
                        response = self.client.get(source)
                        self.assertEqual(200, response.status_code)
                        page = BeautifulSoup(response.data, "html.parser")
                        links = page.select("nav a[data-global-keyboard-help]")
                        self.assertEqual(1, len(links))
                        link = links[0]
                        self.assertEqual(target, link["href"])
                        self.assertEqual(label, link.get_text(strip=True))
                        self.assertIsNone(link.find_parent(id="main-navigation"))
                        self.assertFalse(link.has_attr("accesskey"))
                        self.assertFalse(link.has_attr("tabindex"))
                    for query, opened in (("", False), ("?help=keyboard", True), ("?help=other", False)):
                        response = self.client.get("/funktionen" + query)
                        self.assertEqual(200, response.status_code)
                        self.assertIn("no-store", response.headers["Cache-Control"])
                        panel = BeautifulSoup(response.data, "html.parser").select_one("#feature-keyboard-help-panel")
                        self.assertEqual(opened, panel.has_attr("open"))
                        self.assertFalse(panel.has_attr("tabindex"))
                        self.assertEqual("feature-keyboard-help", panel.summary["id"])
                        self.assertEqual("0", panel.summary["tabindex"])
                        self.assertEqual(label, panel.select_one("summary").get_text(strip=True))
                    child = self.client.get("/kids/lernen/kasse")
                    self.assertEqual(200, child.status_code)
                    kids = BeautifulSoup(child.data, "html.parser")
                    self.assertIn("Play shop" if language == "en" else "Lernkasse", kids.select_one("main h1").get_text())
                    self.assertIsNone(kids.select_one("[data-global-keyboard-help]"))
        # General help remains available to authenticated restricted users but
        # must not turn a denied catalogue entry or direct route into access.
        self.login("index-reader")
        with app.app_context():
            con = database.get_db()
            con.execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES (?,?,0,CURRENT_TIMESTAMP)",
                        (self.users["index-reader"], "documents"))
            con.commit()
        for language, name, denied in (("de", "Dokumentensuche", "Kein Zugriff"), ("en", "Document search", "No access")):
            with self.subTest(language=language, denied=True):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = language
                response = self.client.get("/funktionen?help=keyboard")
                self.assertEqual(200, response.status_code)
                page = BeautifulSoup(response.data, "html.parser")
                self.assertIsNotNone(page.select_one("nav a[data-global-keyboard-help]"))
                self.assertTrue(page.select_one("#feature-keyboard-help-panel").has_attr("open"))
                row = next(item for item in page.select("main li") if name in item.get_text())
                self.assertIn(denied, row.get_text(" ", strip=True))
                self.assertIsNone(row.find("a"))
                self.assertEqual(403, self.client.get("/documents/search").status_code)

    @unittest.skipUnless(os.getenv("SIMPLEOFFICE_FEATURE_INDEX_BROWSER") == "1", "Chromium feature index gate")
    def test_global_keyboard_help_is_reachable_without_opening_navigation_de_en(self):
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        with app.app_context():
            db = database.get_db()
            self.users["index-denied"] = db.execute(
                "INSERT INTO user(username,password,is_admin,created_at,updated_at) "
                "VALUES (?,?,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                ("index-denied", generate_password_hash("synthetische-passphrase")),
            ).lastrowid
            db.execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES (?,?,0,CURRENT_TIMESTAMP)",
                       (self.users["index-denied"], "documents"))
            db.commit()
        app.config["TESTING"] = False
        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                origin = f"http://127.0.0.1:{server.server_port}"
                with sync_playwright() as runtime, runtime.chromium.launch() as browser:
                    for width in (390, 1280, 1440):
                        for language, label, username in (
                            (language, label, username)
                            for language, label in (("de", "Tastenkürzel"), ("en", "Keyboard shortcuts"))
                            for username in ("index-admin", "index-reader", "index-denied")
                        ):
                            with self.subTest(width=width, language=language, username=username), browser.new_context(
                                viewport={"width": width, "height": 850},
                                locale="en-US" if language == "en" else "de-DE",
                                is_mobile=width == 390, has_touch=width == 390,
                                service_workers="block",
                            ) as context:
                                context.route("**/*", lambda route: route.continue_()
                                              if route.request.url.startswith(origin + "/") else route.abort())
                                context.add_init_script("""
                                    (() => {
                                      const trace = [];
                                      window.keyboardHelpEntryTrace = trace;
                                      const label = el => el?.id || el?.tagName || "";
                                      for (const type of ["focusin", "focusout", "keydown", "hashchange"]) {
                                        window.addEventListener(type, ev => {
                                          trace.push([type, label(ev.target), label(document.activeElement)]);
                                          if (trace.length > 24) trace.shift();
                                        }, true);
                                      }
                                    })();
                                """)
                                page = context.new_page()
                                page.goto(origin + "/auth/login")
                                lang = page.locator(f'form[action="/auth/language"] button[name="language"][value="{language}"]')
                                if lang.is_enabled():
                                    lang.click()
                                expect(page.locator("html")).to_have_attribute("lang", language)
                                page.locator("#username").fill(username)
                                page.locator("#password").fill("synthetische-passphrase")
                                page.locator("form").filter(has=page.locator("#password")).locator(
                                    'button[type="submit"]',
                                ).click()
                                source = "/funktionen" if username == "index-denied" else "/documents/dashboard"
                                response = page.goto(origin + source)
                                self.assertEqual(200, response.status)
                                link = page.get_by_role("navigation", name="Main navigation" if language == "en" else "Hauptnavigation").get_by_role(
                                    "link", name=label, exact=True)
                                expect(link).to_be_visible()
                                if width < 1400:
                                    expect(page.locator("#main-navigation")).to_be_hidden()
                                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
                                expected_url = origin + "/funktionen?help=keyboard#feature-keyboard-help"
                                if width == 390:
                                    link.tap()
                                else:
                                    for _ in range(3):
                                        page.keyboard.press("Tab")
                                    expect(link).to_be_focused()
                                    page.keyboard.press("Enter")
                                expect(page).to_have_url(expected_url)
                                panel = page.locator("#feature-keyboard-help-panel")
                                summary = panel.locator("summary")
                                expect(summary).to_have_attribute("id", "feature-keyboard-help")
                                expect(summary).to_have_attribute("tabindex", "0")
                                self.assertIsNone(panel.get_attribute("tabindex"))
                                expect(panel.locator("dl")).to_be_visible()
                                expect(summary).to_have_text(label)
                                expect(panel.locator("[data-feature-menu-space]")).to_contain_text(
                                    "focused menu button" if language == "en" else "fokussierten Menüschalter",
                                )
                                expect(panel.locator("[data-feature-menu-escape]")).to_contain_text(
                                    "menu button" if language == "en" else "Menüschalter",
                                )
                                search_hint = panel.locator("[data-feature-search-shortcut]")
                                expect(search_hint).to_be_visible()
                                palette_available = page.locator("#v3-command-palette").count() == 1
                                expect(search_hint).to_have_attribute(
                                    "data-feature-search-shortcut", "palette" if palette_available else "local",
                                )
                                expect(search_hint.locator("xpath=preceding-sibling::dt[1]").locator("kbd")).to_contain_text(
                                    ["Ctrl" if language == "en" else "Strg", "⌘", "K", "/"],
                                )
                                expect(panel.locator("[data-feature-search-context]")).to_contain_text("AltGr")
                                expect(summary).to_be_in_viewport()
                                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
                                if width == 390:
                                    summary.tap()
                                else:
                                    try:
                                        expect(summary).to_be_focused()
                                    except AssertionError as error:
                                        state = page.evaluate("""() => ({
                                            focused: {id: document.activeElement?.id, tag: document.activeElement?.tagName},
                                            hasFocus: document.hasFocus(), url: location.href, hash: location.hash,
                                            panelOpen: document.getElementById("feature-keyboard-help-panel")?.open,
                                            navigationType: performance.getEntriesByType("navigation")[0]?.type,
                                            trace: window.keyboardHelpEntryTrace
                                        })""")
                                        raise AssertionError(f"{width}px, {language}, direct help focus: {state}") from error
                                    page.keyboard.press("Space")
                                expect(panel.locator("dl")).to_be_hidden()
                                page.goto(origin + "/funktionen")
                                expect(page.locator("#feature-keyboard-help-panel dl")).to_be_hidden()
                                if username == "index-denied":
                                    name = "Document search" if language == "en" else "Dokumentensuche"
                                    row = page.locator("main li").filter(has_text=name)
                                    expect(row).to_have_count(1)
                                    expect(row).to_contain_text("No access" if language == "en" else "Kein Zugriff")
                                    expect(row.locator("a")).to_have_count(0)
                                    denied = page.goto(origin + "/documents/search")
                                    self.assertEqual(403, denied.status)
                                elif username == "index-admin":
                                    child = page.goto(origin + "/kids/lernen/kasse")
                                    self.assertEqual(200, child.status)
                                    expect(page.get_by_role("main").get_by_role(
                                        "heading", name="Play shop" if language == "en" else "Lernkasse",
                                    )).to_be_visible()
                                    expect(page.locator("[data-global-keyboard-help]")).to_have_count(0)
            finally:
                server.shutdown()
                thread.join(timeout=5)

    def test_requires_login_and_dashboard_links_to_index(self):
        self.assertEqual("/auth/login", urlsplit(self.client.get("/funktionen").location).path)
        self.login("index-admin")
        page = BeautifulSoup(self.client.get("/documents/dashboard").data, "html.parser")
        self.assertIsNotNone(page.select_one('main a[href="/funktionen"]'))

    def test_kids_register_has_a_localized_direct_link_without_new_permissions(self):
        target = "/kids/lernen/kasse"
        self.assertEqual("/auth/login", urlsplit(self.client.get(target).location).path)
        self.login("index-reader")
        for language, label in (("de", "Lernkasse"), ("en", "Play shop")):
            with self.subTest(language=language):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = language
                links = self.read_index().select(f'a[href="{target}"]')
                self.assertEqual(1, len(links))
                self.assertEqual(label, links[0].get_text(" ", strip=True))
                response = self.client.get(links[0]["href"])
                self.assertEqual(200, response.status_code)
                self.assertIn("no-store", response.headers["Cache-Control"])
                self.assertIsNotNone(BeautifulSoup(response.data, "html.parser").select_one("main[data-kids-register]"))

    def test_catalogue_targets_are_buildable_local_get_pages(self):
        with app.test_request_context("/funktionen"):
            for _, _, links in SECTIONS:
                for link in links:
                    with self.subTest(endpoint=link.endpoint, args=link.arguments):
                        target = _page_url(link)
                        self.assertIsNotNone(target)
                        self.assertEqual("", urlsplit(target).netloc)

    def test_every_static_menu_page_has_a_catalogue_destination(self):
        nav = (Path(__file__).resolve().parents[1] / "templates/documents/nav.html").read_text(encoding="utf-8")
        menu_pages = set(re.findall(r"<a [^>]+href=\"{{ url_for\('([a-zA-Z0-9._]+)'", nav))
        menu_pages.discard("feature_index.index")
        catalogue = {link.endpoint for _, _, links in SECTIONS for link in links}
        self.assertTrue(menu_pages, "main navigation must have page links")
        self.assertEqual(set(), menu_pages - catalogue)

    def add_employee_profile(self, username):
        with app.app_context():
            ensure_personnel_schema()
            db = database.get_db()
            db.execute(
                "INSERT INTO employee(contact_id,user_id,created_at,updated_at) VALUES (?,?,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                (username + "-contact", self.users[username]),
            )
            db.commit()

    def test_direct_links_include_exact_section_and_clock_view(self):
        self.add_employee_profile("index-admin")
        self.login("index-admin")
        index = self.read_index()
        targets = {a.get_text(strip=True): a["href"] for a in index.select("a[href]")}
        self.assertEqual("/personnel?pwa=clock", targets["Stempeluhr"])
        self.assertEqual("bulk-scan", urlsplit(targets["Massen-Scan"]).fragment)
        self.assertEqual("/documents/accounting/receipts", targets["EÜR-Belege"])
        self.assertEqual(200, self.client.get(targets["Dokumentensuche"]).status_code)

    def test_book_capture_and_page_scanner_use_the_dashboard_targets_and_document_access(self):
        self.login("index-reader")
        selected = {
            "Buch erfassen": "capture-new-book",
            "Buchseiten scannen": "book-scan-heading",
        }
        links = {a.get_text(" ", strip=True): a["href"] for a in self.read_index().select("a[href]")}
        self.assertEqual("capture-new-book", urlsplit(links["Buch erfassen"]).fragment)
        self.assertEqual("", urlsplit(links["Buchseiten scannen"]).fragment)
        for label, target_id in selected.items():
            with self.subTest(label=label):
                response = self.client.get(links[label])
                self.assertEqual(200, response.status_code)
                self.assertIsNotNone(BeautifulSoup(response.data, "html.parser").find(id=target_id))
        with app.app_context():
            db = database.get_db()
            db.execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES (?,?,0,CURRENT_TIMESTAMP)",
                       (self.users["index-reader"], "documents"))
            db.commit()
        index = self.read_index()
        for label in selected:
            with self.subTest(label=label):
                row = next(item for item in index.select("li") if item.get_text(" ", strip=True).startswith(label))
                self.assertIn("Kein Zugriff", row.get_text(" ", strip=True))
                self.assertIsNone(row.find("a"))
                self.assertEqual(403, self.client.get(urlsplit(links[label]).path).status_code)

    def test_component_status_link_is_read_only_for_normal_user(self):
        target = "/setup/optional"
        self.assertEqual("/auth/login", urlsplit(self.client.get(target).location).path)
        for user in ("index-reader", "index-admin"):
            self.login(user)
            for lang, label in (("de", "Komponentenstatus (OCR, Piper, FFmpeg)"),
                                ("en", "Component status (OCR, Piper, FFmpeg)")):
                with self.subTest(user=user, lang=lang):
                    with self.client.session_transaction() as state:
                        state["simpleoffice_language"] = lang
                    with patch("app.optional_local_setup.queue") as queue:
                        link = self.read_index().find("a", href=target + "#component-manager")
                        self.assertIsNotNone(link)
                        self.assertEqual(label, link.get_text(" ", strip=True))
                        response = self.client.get(link["href"])
                        self.assertEqual(200, response.status_code)
                        self.assertIn("no-store", response.headers["Cache-Control"])
                        page = BeautifulSoup(response.data, "html.parser")
                        self.assertIsNotNone(page.select_one("#component-manager-title"))
                        if user == "index-reader":
                            self.assertIsNone(page.select_one('#component-manager button[name="feature"]'))
                            self.assertIsNone(page.select_one('form[action="/setup/optional/install-all"]'))
                            token = page.select_one('form[action="/setup/optional/preference"] [name="_csrf_token"]')["value"]
                            for path, data in (("install", {"feature": "piper-engine"}), ("install-all", {})):
                                self.assertEqual(403, self.client.post(target + "/" + path,
                                    data={"_csrf_token": token, **data}).status_code)
                        queue.assert_not_called()

    def test_statement_sample_has_direct_localized_link_and_same_access_as_target(self):
        target = "/documents/business/bookkeeping/finances/statements/scan-sample"
        self.assertEqual("/auth/login", urlsplit(self.client.get(target).location).path)
        self.login("index-reader")
        for lang, label in (("de", "Kontoauszug fotografieren / Scan-Muster prüfen"),
                            ("en", "Photograph statement / review scan sample")):
            with self.subTest(lang=lang):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = lang
                link = self.read_index().find("a", href=target)
                self.assertIsNotNone(link)
                self.assertEqual(label, link.get_text(" ", strip=True))
                preview = self.client.get(link["href"])
                self.assertEqual(200, preview.status_code)
                self.assertIn("no-store", preview.headers["Cache-Control"])
                page = BeautifulSoup(preview.data, "html.parser")
                camera = page.select_one("section[aria-labelledby='scan-camera-title']")
                self.assertIsNotNone(camera)
                self.assertEqual("environment", camera.select_one("#scan-camera-photo")["capture"])
                self.assertEqual("post", camera.find("form")["method"])
        for feature, status in (("contacts", 403), ("documents", 200)):
            with self.subTest(feature=feature), app.app_context():
                db = database.get_db()
                db.execute("DELETE FROM user_permission WHERE user_id=?", (self.users["index-reader"],))
                db.execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES (?,?,0,CURRENT_TIMESTAMP)",
                           (self.users["index-reader"], feature))
                db.commit()
                index = self.read_index()
                row = next(item for item in index.select("li") if item.get_text(" ", strip=True).startswith(
                    "Photograph statement / review scan sample"))
                if status == 403:
                    self.assertIn("No access", row.get_text(" ", strip=True))
                    self.assertIsNone(row.find("a"))
                else:
                    self.assertEqual(target, row.find("a")["href"])
                self.assertEqual(status, self.client.get(target).status_code)

    def test_statement_pdf_link_matches_both_existing_feature_gates(self):
        target = "/documents/business/bookkeeping/finances/statements/scan-batch"
        self.login("index-reader")
        link = self.read_index().find("a", href=target)
        self.assertIsNotNone(link)
        self.assertEqual("Gespeicherte Auszugs-PDFs prüfen", link.get_text(strip=True))
        preview = self.client.get(target)
        self.assertEqual(200, preview.status_code)
        self.assertIn("no-store", preview.headers["Cache-Control"])
        self.assertIsNone(BeautifulSoup(preview.data, "html.parser").select_one("#batch-review-title"))
        for feature in ("documents", "contacts"):
            with self.subTest(feature=feature), app.app_context():
                db = database.get_db()
                db.execute("DELETE FROM user_permission WHERE user_id=?", (self.users["index-reader"],))
                db.execute(
                    "INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES (?,?,0,CURRENT_TIMESTAMP)",
                    (self.users["index-reader"], feature),
                )
                db.commit()
                row = next(item for item in self.read_index().select("li")
                           if "Gespeicherte Auszugs-PDFs prüfen" in item.get_text())
                self.assertIn("Kein Zugriff", row.get_text(" ", strip=True))
                self.assertIsNone(row.find("a"))
                self.assertEqual(403, self.client.get(target).status_code)

    def test_accounts_and_sources_link_reuses_finance_destination_and_owner_scope(self):
        from app.finance_source_profiles import add_source_profile

        finance = "/documents/business/bookkeeping/finances/"
        target = finance + "source-profiles"
        self.assertEqual(
            ("contact_audit.euer.finance.source_profiles_view", {}),
            app.url_map.bind("localhost").match(target, method="GET"),
        )
        guest = self.client.get(target)
        self.assertEqual((302, "/auth/login"), (guest.status_code, urlsplit(guest.location).path))
        names = {"index-reader": "Nur-Quelle-Reader", "index-admin": "Nur-Quelle-Admin"}
        with app.app_context():
            db = database.get_db()
            ids = {user: add_source_profile(db, self.users[user], "amazon", "private", name)
                   for user, name in names.items()}
        for user, group, label, lang in (
            ("index-reader", "Finanzen", "Konten und Quellen", "de"),
            ("index-admin", "Finance", "Accounts and sources", "en"),
        ):
            with self.subTest(user=user, lang=lang):
                self.login(user)
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = lang
                with patch("app.finance_source_profiles.list_source_profiles") as load_profiles:
                    index = self.read_index()
                    load_profiles.assert_not_called()
                section = next(section for section in index.select("section")
                               if section.find("h2").get_text(strip=True) == group)
                links = section.select(f'a[href="{target}"]')
                self.assertEqual(1, len(links))
                self.assertEqual(label, links[0].get_text(" ", strip=True))
                for marker in (*names.values(), *ids.values()):
                    self.assertNotIn(marker, str(index))
                overview = self.client.get(finance.rstrip("/"))
                self.assertEqual(200, overview.status_code)
                dashboard = BeautifulSoup(overview.data, "html.parser")
                self.assertIsNotNone(dashboard.select_one(f'main a[href="{target}"]'))
                result = self.client.get(links[0]["href"])
                self.assertEqual(200, result.status_code)
                self.assertEqual("GET", result.request.method)
                self.assertEqual("private, no-store", result.headers["Cache-Control"])
                main = BeautifulSoup(result.data, "html.parser").find("main")
                self.assertEqual(label, main.find("h1").get_text(strip=True))
                self.assertEqual([names[user]], [node.get_text(strip=True) for node in main.select(".list-group strong")])
                self.assertEqual([finance + "amazon-preview?source=" + ids[user]],
                                 [link["href"] for link in main.select('a[href*="amazon-preview?source="]')])
        self.login("index-reader")
        with app.app_context():
            db = database.get_db()
            self.assertEqual(2, db.execute("SELECT COUNT(*) FROM finance_source_profile").fetchone()[0])
            db.execute(
                "INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES (?,?,0,CURRENT_TIMESTAMP)",
                (self.users["index-reader"], "contacts"),
            )
            db.commit()
        index = self.read_index()
        entry = next(item for item in index.select("li") if item.get_text(" ", strip=True).startswith("Konten und Quellen"))
        self.assertIn("Kein Zugriff", entry.get_text(" ", strip=True))
        self.assertIsNone(entry.find("a"))
        self.assertEqual(403, self.client.get(target).status_code)

    def test_bank_accounts_direct_link_is_localized_and_retains_finance_gate(self):
        self.login("index-reader")
        target = "/documents/business/bookkeeping/finances"
        for language, label in (("de", "Bankkonten und Buchungen"), ("en", "Bank accounts and bookings")):
            with self.subTest(language=language):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = language
                links = self.read_index().select(f'a[href="{target}#finance-accounts-heading"]')
                self.assertEqual(1, len(links))
                self.assertEqual(label, links[0].get_text(strip=True))
                response = self.client.get(urlsplit(links[0]["href"]).path)
                self.assertEqual(200, response.status_code)
                self.assertEqual("GET", response.request.method)
                self.assertIsNotNone(BeautifulSoup(response.data, "html.parser").select_one("#finance-accounts-heading"))
        self.login("index-reader")
        with app.app_context():
            db = database.get_db()
            db.execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES (?,?,0,CURRENT_TIMESTAMP)",
                       (self.users["index-reader"], "contacts"))
            db.commit()
        entry = next(item for item in self.read_index().select("li")
                     if item.get_text(" ", strip=True).startswith("Bankkonten und Buchungen"))
        self.assertIn("Kein Zugriff", entry.get_text(" ", strip=True))
        self.assertIsNone(entry.find("a"))
        self.assertEqual(403, self.client.get(target).status_code)

    def test_denied_function_is_marked_but_not_linked_and_direct_access_is_denied(self):
        self.login("index-reader")
        with app.app_context():
            db = database.get_db()
            db.execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES (?,?,0,CURRENT_TIMESTAMP)",
                       (self.users["index-reader"], "documents"))
            db.commit()
        index = self.read_index()
        for name, target in (("Dokumentensuche", "/documents/search"), ("Benutzerverwaltung", "/admin/users")):
            with self.subTest(name=name):
                row = next(item for item in index.select("li") if name in item.get_text(" ", strip=True))
                self.assertIn("Kein Zugriff", row.get_text(" ", strip=True))
                self.assertIsNone(row.find("a"))
                self.assertEqual(403, self.client.get(target).status_code)
        for href in ("/personnel", "/personnel?pwa=clock", "/personnel/team-calendar"):
            self.assertIsNone(index.select_one(f'a[href="{href}"]'))
            self.assertEqual(403, self.client.get(href).status_code)

    def test_index_does_not_invent_new_permissions_for_other_modules(self):
        self.login("index-reader")
        with app.app_context():
            db = database.get_db()
            db.executemany(
                "INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES (?,?,0,CURRENT_TIMESTAMP)",
                [(self.users["index-reader"], feature) for feature in ("mail", "projects")],
            )
            db.commit()
        index = self.read_index()
        targets = {a.get_text(strip=True): a["href"] for a in index.select("a[href]")}
        self.assertIn("Chat", targets)
        self.assertIn("Ortstermine", targets)
        self.assertNotIn("Mail", targets)
        self.assertNotIn("Aufgaben", targets)
        for label in ("Chat", "Ortstermine"):
            self.assertEqual(200, self.client.get(targets[label]).status_code)

    def test_drive_uses_documents_and_sync_not_admin_status(self):
        self.login("index-reader")
        row = next(item for item in self.read_index().select("li") if "Google Drive verwalten" in item.get_text())
        self.assertIsNotNone(row.find("a"))
        target = row.find("a")["href"]
        with app.app_context():
            db = database.get_db()
            db.execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES (?,?,0,CURRENT_TIMESTAMP)",
                       (self.users["index-reader"], "sync"))
            db.commit()
        self.assertNotIn(target, [link["href"] for link in self.read_index().select("a[href]")])
        self.assertEqual(403, self.client.get(target).status_code)

    def test_inbox_is_listed_without_a_url_while_list_scope_is_reviewed(self):
        self.login("index-reader")
        with patch("app.v3_capabilities.enabled", side_effect=lambda feature: feature == "v3.inbox"):
            row = next(item for item in self.read_index().select("li") if "Inbox 3.0" in item.get_text())
        self.assertIn("Hier nicht verlinkt", row.get_text(" ", strip=True))
        self.assertIsNone(row.find("a"))

    def test_sftp_link_preserves_the_existing_android_admin_rule(self):
        self.login("index-reader")
        with patch("app.sftp_service.on_android", return_value=True), patch(
            "app.documents_routes_ssh.on_android", return_value=True,
        ):
            index = self.read_index()
            row = next(item for item in index.select("li") if "SFTP-Quellen" in item.get_text(" ", strip=True))
            self.assertIn("Kein Zugriff", row.get_text(" ", strip=True))
            self.assertIsNone(row.find("a"))
            self.assertEqual(403, self.client.get("/documents/sources/ssh").status_code)
        with patch("app.sftp_service.on_android", return_value=False):
            self.assertIsNotNone(self.read_index().select_one('a[href="/documents/sources/ssh"]'))

    def test_profile_state_is_checked_on_every_index_load(self):
        self.login("index-admin")
        self.assertIsNotNone(self.read_index().select_one('a[href="/personnel"]'))
        self.assertIsNone(self.read_index().select_one('a[href="/personnel?pwa=clock"]'))
        self.add_employee_profile("index-reader")
        self.login("index-reader")
        self.assertIsNotNone(self.read_index().select_one('a[href="/personnel?pwa=clock"]'))
        self.assertEqual(200, self.client.get("/personnel?pwa=clock").status_code)
        with app.app_context():
            db = database.get_db()
            db.execute("UPDATE employee SET active=0 WHERE user_id=?", (self.users["index-reader"],))
            db.commit()
        self.assertIsNone(self.read_index().select_one('a[href="/personnel?pwa=clock"]'))
        self.assertEqual(403, self.client.get("/personnel?pwa=clock").status_code)

    def test_staff_planning_is_only_linked_for_admins_or_approvers(self):
        self.add_employee_profile("index-reader")
        self.login("index-reader")
        self.assertIsNone(self.read_index().select_one('a[href="/personnel/hr"]'))
        self.assertEqual(403, self.client.get("/personnel/hr").status_code)
        with app.app_context():
            db = database.get_db()
            db.execute("UPDATE employee SET can_approve=1 WHERE user_id=?", (self.users["index-reader"],))
            db.commit()
        self.assertIsNotNone(self.read_index().select_one('a[href="/personnel/hr"]'))

    @unittest.skipUnless(os.getenv("SIMPLEOFFICE_FEATURE_INDEX_BROWSER") == "1", "Chromium feature index gate")
    def test_mobile_dashboard_index_links_to_clock_terminal_and_blocks_disabled_document_access(self):
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        self.add_employee_profile("index-admin")
        with app.app_context():
            db = database.get_db()
            db.execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES (?,?,0,CURRENT_TIMESTAMP)",
                       (self.users["index-reader"], "documents"))
            db.commit()

        # Use the real login form and session middleware on a disposable instance.
        app.config["TESTING"] = False
        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                origin = f"http://127.0.0.1:{server.server_port}"
                with sync_playwright() as runtime, runtime.chromium.launch() as browser:
                    for username in ("index-admin", "index-reader"):
                        with browser.new_context(
                            viewport={"width": 360, "height": 740},
                            locale="de-DE", is_mobile=True, has_touch=True, service_workers="block",
                        ) as context:
                            context.route("**/*", lambda route: route.continue_()
                                          if route.request.url.startswith(origin + "/") else route.abort())
                            page = context.new_page()
                            page.goto(origin + "/auth/login")
                            # Browser locale does not set SimpleOffice's session language.
                            german = page.locator('form[action="/auth/language"] button[name="language"][value="de"]')
                            if german.is_enabled():
                                german.click()
                            expect(page.locator("html")).to_have_attribute("lang", "de")
                            page.locator("#username").fill(username)
                            page.locator("#password").fill("synthetische-passphrase")
                            page.locator("form").filter(has=page.locator("#password")).locator(
                                'button[type="submit"]',
                            ).click()
                            if username == "index-admin":
                                page.goto(origin + "/documents/dashboard")
                                self.assertGreater(page.locator("nav a").count(), 0)
                                expect(page.locator('nav a[href="/datalogger/serial"]')).to_have_count(0)
                                page.get_by_role("main").get_by_role("link", name="Alle Funktionen", exact=True).press("Enter")
                                expect(page).to_have_url(origin + "/funktionen")
                                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
                                page.get_by_role("main").get_by_role("link", name="Stempeluhr", exact=True).press("Enter")
                                expect(page).to_have_url(origin + "/personnel?pwa=clock")
                                expect(page.get_by_role("heading", name="Stempeluhr")).to_be_visible()
                                page.goto(origin + "/documents/dashboard")
                                page.get_by_role("main").get_by_role("link", name="Alle Funktionen", exact=True).press("Enter")
                                terminal = page.get_by_role("main").get_by_role("link", name="Serielles Terminal", exact=True)
                                expect(terminal).to_have_attribute("href", "/datalogger/serial")
                                terminal.press("Enter")
                                expect(page).to_have_url(origin + "/datalogger/serial")
                                expect(page.get_by_role("heading", name="Serielles Terminal", exact=True)).to_be_visible()
                                page.goto(origin + "/funktionen")
                                register = page.get_by_role("main").get_by_role("link", name="Lernkasse", exact=True)
                                expect(register).to_have_attribute("href", "/kids/lernen/kasse")
                                register.press("Enter")
                                expect(page).to_have_url(origin + "/kids/lernen/kasse")
                                expect(page.get_by_role("main").get_by_role("heading", name="Lernkasse")).to_be_visible()
                                for label, target_id in (("Buch erfassen", "capture-new-book"),
                                                         ("Buchseiten scannen", "book-scan-heading")):
                                    page.goto(origin + "/funktionen")
                                    link = page.get_by_role("main").get_by_role("link", name=label, exact=True)
                                    target = link.get_attribute("href")
                                    link.press("Enter")
                                    expect(page).to_have_url(origin + target)
                                    expect(page.locator("#" + target_id)).to_be_visible()
                                for width in (390, 1280):
                                    with browser.new_context(
                                        viewport={"width": width, "height": 850},
                                        locale="de-DE", is_mobile=width == 390, has_touch=width == 390,
                                        service_workers="block", storage_state=context.storage_state(),
                                    ) as keyboard_context:
                                        keyboard_context.route("**/*", lambda route: route.continue_()
                                                               if route.request.url.startswith(origin + "/")
                                                               else route.abort())
                                        keyboard_context.add_init_script("""
                                            (() => {
                                              const trace = [];
                                              window.featureKeyboardTestTrace = trace;
                                              const label = el => el?.id || el?.tagName || "";
                                              for (const type of ["focusin", "focusout", "keydown", "click", "toggle", "hashchange"]) {
                                                window.addEventListener(type, ev => {
                                                  trace.push([type, label(ev.target), label(document.activeElement)]);
                                                  if (trace.length > 24) trace.shift();
                                                }, true);
                                              }
                                            })();
                                        """)
                                        keyboard_page = keyboard_context.new_page()
                                        keyboard_page.goto(origin + "/funktionen")
                                        self.assertEqual(
                                            width == 390, keyboard_page.evaluate("navigator.maxTouchPoints > 0"),
                                        )
                                        help_panel = keyboard_page.locator("#feature-keyboard-help-panel")
                                        summary = help_panel.locator("summary")
                                        expect(summary).to_have_text("Tastenkürzel")
                                        expect(help_panel.locator("dl")).to_be_hidden()
                                        # The real skip link, not programmatic focus, starts this path.
                                        keyboard_page.keyboard.press("Tab")
                                        skip_link = keyboard_page.get_by_role("link", name="Zum Inhalt springen")
                                        expect(skip_link).to_be_focused()
                                        keyboard_page.keyboard.press("Enter")
                                        expect(keyboard_page).to_have_url(origin + "/funktionen#main-content")
                                        main = keyboard_page.locator("#main-content")
                                        # Wait for the production hashchange handler, not just the URL update.
                                        expect(main).to_have_attribute("tabindex", "-1")
                                        expect(main).to_be_focused()
                                        keyboard_page.keyboard.press("Tab")
                                        expect(summary).to_be_focused()
                                        keyboard_page.keyboard.press("Enter")
                                        expect(help_panel.locator("dl")).to_be_visible()
                                        try:
                                            expect(summary).to_be_focused()
                                        except AssertionError as error:
                                            state = keyboard_page.evaluate("""() => ({
                                                focused: document.activeElement?.id || document.activeElement?.tagName,
                                                trace: window.featureKeyboardTestTrace
                                            })""")
                                            raise AssertionError(f"{width}px, focus after opening shortcut help: {state}") from error
                                        self.assertTrue(keyboard_page.evaluate(
                                            "document.documentElement.scrollWidth <= window.innerWidth",
                                        ))
                                        keyboard_page.keyboard.press("Space")
                                        expect(help_panel.locator("dl")).to_be_hidden()
                                        if width == 1280:
                                            hint = keyboard_page.locator("#feature-keyboard-alt-hint")
                                            expect(hint).to_be_hidden()
                                            keyboard_page.keyboard.down("Alt")
                                            try:
                                                expect(hint).to_be_visible(timeout=2500)
                                                expect(summary).to_be_focused()
                                                self.assertIsNone(help_panel.get_attribute("open"))
                                            finally:
                                                keyboard_page.keyboard.up("Alt")
                                            expect(hint).to_be_hidden()
                                        title = "Gespeicherte Auszugs-PDFs prüfen"
                                        keyboard_page.get_by_role("main").get_by_role(
                                            "link", name=title, exact=True,
                                        ).press("Enter")
                                        expect(keyboard_page.get_by_role("heading", name=title, exact=True)).to_be_visible()
                                        expect(keyboard_page.locator("#batch-review-title")).to_have_count(0)
                                        keyboard_page.goto(origin + "/funktionen")
                                        sources = keyboard_page.get_by_role("main").get_by_role(
                                            "link", name="Konten und Quellen", exact=True,
                                        )
                                        source_path = "/documents/business/bookkeeping/finances/source-profiles"
                                        expect(sources).to_have_attribute("href", source_path)
                                        with keyboard_page.expect_navigation() as navigation:
                                            sources.press("Enter")
                                        self.assertEqual("GET", navigation.value.request.method)
                                        expect(keyboard_page).to_have_url(origin + source_path)
                                        expect(keyboard_page.get_by_role("heading", name="Konten und Quellen",
                                                                         exact=True)).to_be_visible()
                                        keyboard_page.goto(origin + "/funktionen")
                                        bank = keyboard_page.get_by_role("main").get_by_role(
                                            "link", name="Bankkonten und Buchungen", exact=True,
                                        )
                                        bank_path = "/documents/business/bookkeeping/finances#finance-accounts-heading"
                                        expect(bank).to_have_attribute("href", bank_path)
                                        with keyboard_page.expect_navigation() as navigation:
                                            bank.press("Enter")
                                        self.assertEqual("GET", navigation.value.request.method)
                                        expect(keyboard_page).to_have_url(origin + bank_path)
                                        expect(keyboard_page.locator("#finance-accounts-heading")).to_be_visible()
                                        keyboard_page.goto(origin + "/funktionen")
                                        sample = keyboard_page.get_by_role("main").get_by_role(
                                            "link", name="Kontoauszug fotografieren / Scan-Muster prüfen", exact=True)
                                        sample_path = "/documents/business/bookkeeping/finances/statements/scan-sample"
                                        expect(sample).to_have_attribute("href", sample_path)
                                        with keyboard_page.expect_navigation() as navigation:
                                            sample.press("Enter")
                                        self.assertEqual("GET", navigation.value.request.method)
                                        expect(keyboard_page).to_have_url(origin + sample_path)
                                        expect(keyboard_page.get_by_role("heading", name="Kontoauszug-Muster analysieren",
                                                                         exact=True)).to_be_visible()
                                        expect(keyboard_page.locator("#scan-camera-title")).to_be_visible()
                                        keyboard_page.goto(origin + "/funktionen")
                                        components = keyboard_page.get_by_role("main").get_by_role(
                                            "link", name="Komponentenstatus (OCR, Piper, FFmpeg)", exact=True)
                                        expect(components).to_have_attribute("href", "/setup/optional#component-manager")
                                        components.press("Enter")
                                        expect(keyboard_page).to_have_url(origin + "/setup/optional#component-manager")
                                        expect(keyboard_page.locator("#component-manager-title")).to_be_visible()
                            else:
                                page.goto(origin + "/funktionen")
                                row = page.get_by_role("main").get_by_role("listitem").filter(has_text="Dokumentensuche")
                                expect(row).to_contain_text("Kein Zugriff")
                                expect(row.get_by_role("link")).to_have_count(0)
                                self.assertEqual(403, page.goto(origin + "/documents/search").status)
            finally:
                server.shutdown()
                thread.join(timeout=5)
