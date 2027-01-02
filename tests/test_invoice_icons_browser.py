"""Browser checks for readable invoice actions and narrow layouts."""
from __future__ import annotations

import importlib.util
import json
import tempfile
import threading
import unittest
from datetime import date, timedelta
from pathlib import Path

from werkzeug.serving import make_server

from app import app
from app.db import ensure_auth_database
from app.contact_store import ContactStore
from app.document_store import CONTROL_DIR


@unittest.skipUnless(importlib.util.find_spec("playwright"), "install the optional web-export extra")
class InvoiceIconsBrowserTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.root = self.base / "documents"
        self.saved = {
            key: app.config.get(key)
            for key in ("DATABASE", "DOCUMENT_ROOT", "TESTING", "TEST_CSRF_PROTECTION")
        }
        app.config.update(
            TESTING=True,
            TEST_CSRF_PROTECTION=False,
            DATABASE=str(self.base / "users.sqlite"),
            DOCUMENT_ROOT=str(self.root),
        )
        with app.app_context():
            ensure_auth_database()
        self.client = app.test_client()
        credentials = {"username": "invoice-icon-browser", "password": "browser-test-password"}
        self.client.post("/auth/register", data=credentials)
        self.client.post("/auth/login", data=credentials)
        # Suite asserts German UI strings ("Verknüpfen", "Herunterladen", ...):
        # pin the session to German before the cookie is captured for the
        # browser (app default is English).
        with self.client.session_transaction() as session:
            session["simpleoffice_language"] = "de"
        contact = ContactStore(self.root).upsert(
            {"display_name": "Icon Browser Customer"}, "invoice-icon-browser",
        )
        self.contact_id = contact["contact_id"]
        self._write_invoice()
        cookie = self.client.get_cookie(app.config.get("SESSION_COOKIE_NAME", "session"))
        self.assertIsNotNone(cookie)
        self.cookie = cookie.value
        self.server = make_server("127.0.0.1", 0, app, threaded=True)
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server_thread.join(timeout=5)
        app.config.update(self.saved)
        self.temp.cleanup()

    def _write_invoice(self):
        issue = date.today()
        due = issue + timedelta(days=14)
        invoice = {
            "invoice_id": "invoice-icon-test",
            "invoice_number": "2026-ICON-0001",
            "contact_id": self.contact_id,
            "status": "open",
            "issue_date": issue.isoformat(),
            "service_date": issue.isoformat(),
            "due_date": due.isoformat(),
            "currency": "EUR",
            "payment_terms": "14 Tage",
            "buyer": {"name": "Icon Browser Customer", "label": "Icon Browser Customer\nExample Street 1"},
            "seller": {
                "name": "Example Ltd", "street": "Street 1", "postal": "12345",
                "city": "Berlin", "country": "DE", "iban": "",
            },
            "lines": [{"description": "Reinigung <b>Nord</b>", "quantity": "2", "unit": "C62",
                       "net_unit_price": "50.00", "vat_rate": "19", "net_total": "100.00",
                       "gross_total": "119.00", "internal_reference": "not for preview"}],
            "totals": {
                "net": "100.00", "tax": "19.00", "gross": "119.00", "due": "119.00",
                "vat_groups": {"19": {"basis": "100.00", "tax": "19.00"}},
            },
            "payments": [], "write_offs": [], "credit_notes": [],
            "zugferd": {
                "status": "validated", "version": "2.5.2", "profile": "EN16931",
                "pdfa_pipeline": "pdfa3_created", "validation": {"details": []},
            },
            "document_id": "document-icon-test",
        }
        directory = self.root / CONTROL_DIR / "invoices"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "invoice-icon-test.json").write_text(json.dumps(invoice), encoding="utf-8")

    def test_inline_positions_are_private_and_not_embedded_in_overview(self):
        path = "/documents/business/invoices/invoice-icon-test/positions.json"
        direct = self.client.get(path)
        self.assertEqual(direct.status_code, 200)
        self.assertIn("no-store", direct.headers["Cache-Control"])
        self.assertNotIn("internal_reference", direct.get_json()["positions"][0])
        self.assertEqual(302, app.test_client().get(path).status_code)
        other = app.test_client()
        other_credentials = {"username": "not-invoice-owner", "password": "unrelated-browser-password"}
        approved = self.client.post("/auth/register", data=other_credentials)
        self.assertEqual(302, approved.status_code)
        other.post("/auth/login", data=other_credentials)
        self.assertEqual(403, other.get(path).status_code)
        self.assertEqual(404, self.client.get("/documents/business/invoices/missing/positions.json").status_code)
        html = self.client.get("/documents/business/invoices").get_data(as_text=True)
        self.assertNotIn("Reinigung", html)
        self.assertIn(path, html)

    def test_inline_positions_expand_with_keyboard_without_leaving_filtered_list(self):
        from playwright.sync_api import expect, sync_playwright

        path = "/documents/business/invoices/invoice-icon-test/positions.json"
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                context = browser.new_context(**playwright.devices["Pixel 7"], service_workers="block")
                context.add_cookies([{
                    "name": app.config.get("SESSION_COOKIE_NAME", "session"),
                    "value": self.cookie, "url": self.base_url,
                }])
                page = context.new_page()
                requests = []
                page.on("request", lambda req: requests.append(req.method) if req.url.endswith(path) else None)
                overview = self.base_url + "/documents/business/invoices?status=open"
                page.goto(overview)
                self.assertEqual([], requests)
                panel = page.locator("[data-invoice-inline]")
                invoice = panel.locator("xpath=ancestor::details[1]/summary")
                with page.expect_response(lambda response: response.url.endswith(path)) as pending:
                    invoice.press("Enter")
                self.assertEqual(200, pending.value.status)
                line = panel.locator("details").first
                expect(line.locator("summary")).to_have_text("1. Reinigung <b>Nord</b>")
                expect(line.locator("b")).to_have_count(0)
                line.locator("summary").press("Enter")
                expect(line.get_by_text("119.00 EUR", exact=True)).to_be_visible()
                expect(page).to_have_url(overview)
                invoice.press("Enter")
                invoice.press("Enter")
                expect(panel.locator("[data-position-status]")).to_contain_text("1")
                self.assertEqual(["GET"], requests)
            finally:
                browser.close()

    def test_invoice_detail_default_does_not_fetch_until_selected_and_survives_reload(self):
        from playwright.sync_api import expect, sync_playwright

        suffix = "/documents/business/invoices/invoice-icon-test/positions.json"
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                context = browser.new_context(**playwright.devices["Pixel 7"], service_workers="block")
                context.add_cookies([{
                    "name": app.config.get("SESSION_COOKIE_NAME", "session"),
                    "value": self.cookie, "url": self.base_url,
                }])
                page = context.new_page()
                requests = []
                page.on("request", lambda req: requests.append(req.method) if req.url.endswith(suffix) else None)
                page.goto(self.base_url + "/documents/business/invoices?status=open")
                form = page.locator("[data-record-default-form]")
                expect(form).to_be_visible()
                panel = page.locator("[data-invoice-inline]")
                row = panel.locator("xpath=ancestor::details[1]")
                self.assertFalse(row.evaluate("(row) => row.open"))
                form.locator("select").select_option("detail")
                form.get_by_role("button", name="Nur jetzt anwenden").click()
                expect(panel.locator("[data-record-load]")).to_be_visible()
                expect(form.get_by_role("status")).to_contain_text("Standard bleibt unverändert")
                self.assertEqual([], requests)
                page.reload()
                expect(form.locator("select")).to_have_value("simple")
                self.assertFalse(row.evaluate("(row) => row.open"))
                form.locator("select").select_option("detail")
                form.get_by_role("button", name="Speichern").click()
                expect(panel.locator("[data-record-load]")).to_be_visible()
                self.assertTrue(row.evaluate("(row) => row.open"))
                self.assertEqual([], requests)
                page.reload()
                expect(form.locator("select")).to_have_value("detail")
                expect(panel.locator("[data-record-load]")).to_be_visible()
                self.assertEqual([], requests)
                with page.expect_response(lambda response: response.url.endswith(suffix)) as pending:
                    panel.locator("[data-record-load]").click()
                self.assertEqual(200, pending.value.status)
                expect(panel.locator("[data-position-status]")).to_contain_text("1")
                self.assertEqual(["GET"], requests)
                form.locator("select").select_option("simple")
                form.get_by_role("button", name="Speichern").click()
                expect(panel).not_to_be_visible()
            finally:
                browser.close()

    def test_invoice_position_fields_apply_to_lazy_rows_and_survive_reload(self):
        from playwright.sync_api import expect, sync_playwright

        suffix = "/documents/business/invoices/invoice-icon-test/positions.json"
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                context = browser.new_context(**playwright.devices["Pixel 7"], service_workers="block")
                context.add_cookies([{
                    "name": app.config.get("SESSION_COOKIE_NAME", "session"),
                    "value": self.cookie, "url": self.base_url,
                }])
                page = context.new_page()
                requests = []
                page.on("request", lambda req: requests.append(req.method) if req.url.endswith(suffix) else None)
                overview = self.base_url + "/documents/business/invoices?status=open"
                page.goto(overview)
                prefs = page.locator("[data-record-fields-panel]")
                prefs.locator("summary").click()
                prefs.locator('input[value="vat"]').uncheck()
                prefs.locator('input[value="unitPrice"]').uncheck()
                prefs.locator('button[type="submit"]').click()
                page.reload()
                prefs.locator("summary").click()
                expect(prefs.locator('input[value="vat"]')).not_to_be_checked()
                self.assertEqual([], requests)
                panel = page.locator("[data-invoice-inline]")
                with page.expect_response(lambda response: response.url.endswith(suffix)) as pending:
                    panel.locator("xpath=ancestor::details[1]/summary").press("Enter")
                self.assertEqual(200, pending.value.status)
                panel.locator("[data-position-list] summary").press("Enter")
                expect(panel.locator('[data-record-field="quantity"]')).to_be_visible()
                expect(panel.locator('[data-record-field="vat"]')).to_be_hidden()
                expect(panel.locator('[data-record-field="unitPrice"]')).to_be_hidden()
                prefs.locator("[data-record-fields-reset]").click()
                expect(panel.locator('[data-record-field="vat"]')).to_be_visible()
                expect(panel.locator('[data-record-field="unitPrice"]')).to_be_visible()
                self.assertEqual(["GET"], requests)
                expect(page).to_have_url(overview)
            finally:
                browser.close()

    def test_invoice_actions_are_labeled_and_visible_on_mobile_in_dark_mode(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            scenarios = (
                (playwright.chromium, {"viewport": {"width": 1280, "height": 900}}, "desktop"),
                (playwright.chromium, playwright.devices["Pixel 7"], "android"),
                (playwright.webkit, playwright.devices["iPhone 14"], "iphone"),
            )
            for browser_type, options, label in scenarios:
                with self.subTest(platform=label):
                    self._check_invoice_pages(browser_type, options)

    def _check_invoice_pages(self, browser_type, options):
        browser = browser_type.launch()
        context_options = {**options, "color_scheme": "dark"}
        context = browser.new_context(**context_options)
        context.add_cookies([{
            "name": app.config.get("SESSION_COOKIE_NAME", "session"),
            "value": self.cookie,
            "url": self.base_url,
        }])
        try:
            page = context.new_page()
            invoice_url = "/documents/business/invoices/invoice-icon-test"
            billing_url = f"/documents/business/contacts/{self.contact_id}/billing"
            draft_url = f"/documents/business/contacts/{self.contact_id}/invoice"
            pages = (
                ("/documents/business/invoices", "Rechnungsübersicht"),
                (billing_url, "Abrechnung und Guthaben"),
                (draft_url, "Rechnungsentwurf anlegen"),
                (invoice_url, "Rechnung 2026-ICON-0001"),
            )
            for url, heading_text in pages:
                self.assertEqual(200, page.goto(self.base_url + url).status)
                page.wait_for_function("document.documentElement.dataset.bsTheme === 'dark'")
                heading = page.get_by_role("heading", level=1, name=heading_text)
                self.assertTrue(heading.is_visible(), url)
                self.assertNotEqual("rgba(0, 0, 0, 0)", heading.evaluate("node => getComputedStyle(node).color"))
                bounds = heading.bounding_box()
                self.assertIsNotNone(bounds)
                self.assertLessEqual(bounds["x"] + bounds["width"], page.evaluate("window.innerWidth") + 1)
                scroller = page.locator(".table-responsive").first
                self.assertIn(
                    scroller.evaluate("node => getComputedStyle(node).overflowX"),
                    {"auto", "scroll"},
                )
                if url == billing_url:
                    actions = page.get_by_role("group", name="Rechnungsaktionen")
                    action = actions.get_by_role("link", name="Neue Rechnung", exact=True)
                    self.assertTrue(action.is_visible())
                    self.assertEqual(draft_url, action.get_attribute("href"))
                    for label in ("Alle Rechnungen als ZIP", "Kundenakte als ZIP"):
                        link = actions.get_by_role("link", name=label, exact=True)
                        self.assertTrue(link.is_visible())
                        self.assertTrue(link.get_attribute("href").startswith("/documents/business/"))
                if url == "/documents/business/invoices":
                    action = page.get_by_role("link", name="Öffnen", exact=True).first
                    self.assertEqual(invoice_url, action.get_attribute("href"))
                    action.press("Enter")
                    page.wait_for_url(self.base_url + invoice_url)
                if url == invoice_url:
                    panel = page.locator("#invoice-relationships")
                    self.assertIn("Verknüpfte Rechnungen", panel.inner_text())
                    self.assertTrue(panel.get_by_role("button", name="Verknüpfen", exact=True).is_visible())
                    actions = page.get_by_role("group", name="Rechnungsaktionen")
                    download = actions.get_by_role("link", name="Herunterladen", exact=True)
                    self.assertTrue(download.is_visible())
                    self.assertEqual(invoice_url + "/download", download.get_attribute("href"))
                    pdf = actions.get_by_role("link", name="PDF-Dokument", exact=True)
                    self.assertTrue(pdf.is_visible())
                    self.assertEqual("/documents/document-icon-test", pdf.get_attribute("href"))
                    self.assertTrue(actions.get_by_role("link", name="EÜR", exact=True).is_visible())
        finally:
            context.close()
            browser.close()

    def test_invoice_address_modes_hide_and_disable_inactive_inputs(self):
        from playwright.sync_api import sync_playwright
        from app.contact_extensions import ContactCRMStore

        ContactCRMStore(self.root).save(self.contact_id, {
            "addresses": [{"type": "billing", "street": "TEST Street 1",
                           "postal": "00000", "city": "TEST City", "country": "DE"}],
        }, "invoice-icon-browser")

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            context = browser.new_context(viewport={"width": 360, "height": 800})
            context.add_cookies([{
                "name": app.config.get("SESSION_COOKIE_NAME", "session"),
                "value": self.cookie,
                "url": self.base_url,
            }])
            try:
                page = context.new_page()
                page.on("dialog", lambda dialog: dialog.accept())
                for width in (320, 360, 390, 430, 1024, 1280, 1440, 1920):
                    page.set_viewport_size({"width": width, "height": 576 if width == 1024 else 900})
                    page.goto(f"{self.base_url}/documents/business/contacts/{self.contact_id}/invoice")
                    mode = page.locator("#invoice-address-mode")
                    mode.select_option("free_text")
                    self.assertTrue(page.locator("#invoice-existing-address").is_hidden())
                    self.assertTrue(page.locator("#invoice-manual-address").is_hidden())
                    self.assertTrue(page.locator("#invoice-address-select").is_disabled())
                    self.assertTrue(page.locator("#save-billing-address").is_disabled())
                    self.assertTrue(page.locator("#billing-free-text").is_visible())
                    self.assertTrue(page.locator("#billing-free-text").is_enabled())
                    self.assertTrue(page.locator("#billing-street").is_disabled())
                    mode.select_option("manual")
                    self.assertTrue(page.locator("#invoice-existing-address").is_hidden())
                    self.assertTrue(page.locator("#invoice-manual-address").is_visible())
                    self.assertTrue(page.locator("#invoice-address-select").is_disabled())
                    self.assertTrue(page.locator("#save-billing-address").is_enabled())
                    self.assertTrue(page.locator("#billing-street").is_enabled())
                    self.assertTrue(page.locator("#billing-free-text").is_disabled())
                    self.assertTrue(page.locator("#billing-postal").get_attribute("required") is not None)
                    mode.select_option("existing")
                    self.assertTrue(page.locator("#invoice-existing-address").is_visible())
                    self.assertTrue(page.locator("#invoice-manual-address").is_hidden())
                    self.assertTrue(page.locator("#invoice-address-select").is_enabled())
            finally:
                context.close()
                browser.close()

    def test_work_invoice_draft_round_trip_and_rejected_form(self):
        from io import BytesIO
        from pypdf import PdfWriter
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.datastructures import FileStorage
        from app.business_documents import save_business_settings, save_template, invoices
        from app.project_store import ProjectStore
        from app.todo_store import TodoStore

        actor = "invoice-icon-browser"
        project = ProjectStore(self.root).create_project({"title": "TEST - Fakturama"}, actor)
        pid = project["project_id"]
        todos = TodoStore(self.root)
        todos.migrate_project_tasks([project], actor)
        task = todos.add("TEST - Remote-Support", actor, {"project_id": pid, "list_id": "project-" + pid})
        todos.book_time(task["id"], 15, "TEST - private note", actor, "2026-12-31")
        todos.update(task["id"], {"status": "completed"}, actor)
        from app.customer_time_account import CustomerTimeAccountStore
        from app.customer_time_work_sources import work_candidates, import_work_source
        reserved = todos.add("TEST - Covered support", actor, {"project_id": pid, "list_id": "project-" + pid, "contact_id": self.contact_id})
        todos.book_time(reserved["id"], 15, "TEST - confidential covered note", actor, "2026-12-31")
        todos.update(reserved["id"], {"status": "completed"}, actor)
        ledger = CustomerTimeAccountStore(self.root)
        ledger.open_period(self.contact_id, month="2026-12", allocation="36:00", cadence="15", rollover="initial", expected_entry_count="0", actor=actor)
        selected, = work_candidates(self.root, self.contact_id, "2026-12", actor)
        import_work_source(self.root, self.contact_id, "2026-12", selected["selection"], "TEST covered service", actor)
        self.assertEqual(2145, ledger.periods(self.contact_id)[0]["remaining_minutes"])
        template = BytesIO()
        writer = PdfWriter()
        for _ in range(3):
            writer.add_blank_page(width=595, height=842)
        writer.write(template)
        template.seek(0)
        save_template(self.root, FileStorage(template, filename="TEST-template.pdf"), "TEST template", actor)
        save_business_settings(self.root, {
            "seller_name": "TEST Seller", "seller_street": "TEST Street 1",
            "seller_postal": "00000", "seller_city": "TEST City", "seller_country": "DE",
            "seller_iban": "DE" + str(98 - int("0" * 18 + "131400") % 97).zfill(2) + "0" * 18,
        }, actor)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            context = browser.new_context(viewport={"width": 1024, "height": 576})
            context.add_cookies([{
                "name": app.config.get("SESSION_COOKIE_NAME", "session"),
                "value": self.cookie, "url": self.base_url,
            }])
            try:
                page = context.new_page()
                page.goto(f"{self.base_url}/documents/projects/{pid}")
                page.locator("#abrechnung summary").click()
                page.get_by_role("link", name="Rechnungsentwurf erstellen").click()
                page.get_by_role("button", name="Kunden auswählen").click()
                page.locator("#load-project-lines").click()
                expect(page.locator("#project-results button")).to_have_count(1)
                expect(page.locator("#project-results")).not_to_contain_text("Covered support")
                expect(page.locator("#project-results")).not_to_contain_text("private note")
                page.locator("#project-results button").click()
                row = page.locator("#invoice-lines tbody tr").first
                expect(row.locator('[name="line_unit"]')).to_have_value("HUR")
                expect(row.locator(".line-qty")).to_have_value("0.25")
                expect(row.locator(".line-description")).to_have_value("TEST - Remote-Support (2026-12-31)")
                page.locator("#load-project-lines").click()
                expect(page.locator("#project-results")).to_contain_text("Keine weiteren")
                description = "TEST - Remote-Support am 31.12.2026\nTEST - Technische Arbeiten"
                row.locator(".line-description").fill(description)
                row.locator(".line-net").fill("40")
                page.locator("#billing-street").fill("TEST Street 2")
                page.locator("#billing-postal").fill("00000")
                page.locator("#billing-city").fill("TEST City")
                page.locator("#billing-country").fill("1A")
                page.locator('button[value="save_draft"]').click()
                expect(page.get_by_text("Das Land muss als zweistelliger ISO-Code angegeben werden.")).to_be_visible()
                expect(row.locator(".line-description")).to_have_value(description)
                expect(row.locator(".line-net")).to_have_value("40")
                expect(page.locator("#billing-street")).to_have_value("TEST Street 2")
                self.assertEqual([], [item for item in invoices(self.root) if item["status"] == "draft"])
                page.locator("#billing-country").fill("DE")
                expect(page.locator("#sum-gross")).to_contain_text("11,90")
                page.locator('button[value="save_draft"]').click()
                expect(page.get_by_text("Bearbeitbarer Entwurf – keine Rechnung")).to_be_visible()
                draft, = [item for item in invoices(self.root) if item["status"] == "draft"]
                self.assertEqual(("10.00", "1.90", "11.90"),
                                 tuple(draft["totals"][key] for key in ("net", "tax", "gross")))
                self.assertEqual(description, draft["lines"][0]["description"])
                self.assertEqual(pid, draft["lines"][0]["project_id"])
                page.goto(f"{self.base_url}/documents/business/invoices")
                page.goto(f"{self.base_url}/documents/business/contacts/{self.contact_id}/invoice?invoice_id={draft['invoice_id']}")
                expect(row.locator(".line-description")).to_have_value(description)
                expect(row.locator(".object-name")).to_contain_text(draft["lines"][0]["project_source_id"][:8])
                expect(row.locator('[name="line_unit"]')).to_have_value("HUR")
                expect(page.locator("#sum-gross")).to_contain_text("11,90")
                row.locator(".line-description").fill("TEST - unsaved edit")
                page.locator("#invoice-back").click()
                dialog = page.locator("#invoice-leave-dialog")
                expect(dialog).to_be_visible()
                expect(dialog.locator('[data-leave="save"]')).to_be_enabled()
                dialog.locator('[data-leave="stay"]').click()
                expect(dialog).not_to_be_visible()
                expect(row.locator(".line-description")).to_have_value("TEST - unsaved edit")
                page.locator("#invoice-back").click()
                dialog.locator('[data-leave="discard"]').click()
                expect(page).to_have_url(f"{self.base_url}/documents/business/invoices")
                retained, = [item for item in invoices(self.root) if item["status"] == "draft"]
                self.assertEqual(description, retained["lines"][0]["description"])
                page.goto(f"{self.base_url}/documents/business/invoices/{draft['invoice_id']}")
                page.get_by_role("link", name="Entwurf verwerfen").click()
                expect(page.get_by_role("heading", name="Gespeicherten Entwurf verwerfen?")).to_be_visible()
                page.get_by_role("link", name="Entwurf behalten").click()
                self.assertEqual(1, len([item for item in invoices(self.root) if item["status"] == "draft"]))
                page.get_by_role("link", name="Entwurf verwerfen").click()
                page.get_by_role("button", name="Entwurf verwerfen").click()
                expect(page.get_by_role("heading", name="Verworfener Entwurf – keine Rechnung")).to_be_visible()
                expect(page.get_by_text("TEST - Technische Arbeiten", exact=False)).to_be_visible()
                expect(page.locator("dd").filter(has_text="11.90 EUR")).to_be_visible()
                self.assertEqual([], [item for item in invoices(self.root) if item["status"] == "draft"])
                page.get_by_role("link", name="Verworfene Entwürfe").click()
                expect(page.get_by_text(draft["invoice_number"], exact=False)).to_be_visible()
                page.goto(f"{self.base_url}/documents/projects/{pid}")
                page.locator("#abrechnung summary").click()
                page.get_by_role("link", name="Rechnungsentwurf erstellen").click()
                page.get_by_role("button", name="Kunden auswählen").click()
                page.locator("#load-project-lines").click()
                expect(page.locator("#project-results button")).to_have_count(1)
                expect(page.locator("#project-results")).to_contain_text("Remote-Support")
                expect(page.locator("#project-results")).not_to_contain_text("Covered support")
            finally:
                context.close()
                browser.close()

    def test_fakturama_catalog_master_and_negative_draft(self):
        from io import BytesIO
        from pypdf import PdfWriter
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.datastructures import FileStorage
        from app.business_documents import save_business_settings, save_template, invoices
        from app.contact_extensions import ContactCRMStore

        actor = "invoice-icon-browser"
        ContactCRMStore(self.root).save(self.contact_id, {
            "customer_number": "TEST-K-123", "payment_days": "30",
            "payment_terms": "TEST netto 30", "roles": ["customer"],
            "addresses": [{"type": "billing", "street": "TEST Street 1",
                           "postal": "00000", "city": "TEST City", "country": "DE"}],
        }, actor)
        template = BytesIO()
        writer = PdfWriter()
        for _ in range(3):
            writer.add_blank_page(width=595, height=842)
        writer.write(template)
        template.seek(0)
        save_template(self.root, FileStorage(template, filename="TEST-template.pdf"), "TEST template", actor)
        save_business_settings(self.root, {
            "seller_name": "TEST Seller", "seller_street": "TEST Street 1", "seller_postal": "00000",
            "seller_city": "TEST City", "seller_country": "DE",
            "seller_iban": "DE" + str(98 - int("0" * 18 + "131400") % 97).zfill(2) + "0" * 18,
        }, actor)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            context = browser.new_context(viewport={"width": 1024, "height": 576})
            context.add_cookies([{"name": app.config.get("SESSION_COOKIE_NAME", "session"),
                                  "value": self.cookie, "url": self.base_url}])
            try:
                page = context.new_page()
                page.goto(f"{self.base_url}/documents/objects")
                form = page.locator("#new-object-form")
                form.locator('[name="name"]').fill("TEST Support")
                form.locator('[name="type"]').fill("Leistung")
                form.locator('[name="identifier"]').fill("TEST-ARTICLE")
                form.locator("#new-use-invoice").check()
                form.locator('[name="invoice_unit"]').select_option("HUR")
                description = "TEST Tätigkeit 31.12.2026\nTEST lang"
                form.locator('[name="invoice_description"]').fill(description)
                form.locator('[name="net_price"]').fill("60")
                form.locator('[name="vat_rate"]').fill("19")
                form.locator('button[type="submit"]').click()
                expect(page.locator("#object-edit-form")).to_be_visible()
                object_url = page.url
                expect(page.locator('[name="invoice_unit"]')).to_have_value("HUR")
                expect(page.locator('[name="invoice_description"]')).to_have_value(description)
                page.goto(f"{self.base_url}/documents/business/invoices/new")
                page.locator("#customer-search").fill("TEST-K-123")
                page.locator('form[role="search"]').get_by_role("button", name="Suchen", exact=True).click()
                expect(page.get_by_text("Kundennr.: TEST-K-123")).to_be_visible()
                page.get_by_role("button", name="Kunden auswählen").click()
                expect(page.locator('[name="payment_days"]')).to_have_value("30")
                page.locator("#catalog-search").fill("TEST-ARTICLE")
                page.locator("#catalog-results button").click()
                row = page.locator("#invoice-lines tbody tr").first
                expect(row.locator('[name="line_unit"]')).to_have_value("HUR")
                expect(row.locator(".line-description")).to_have_value(description)
                expect(row.locator(".line-net")).to_have_value("60.00")
                page.locator("#add-manual-line").click()
                deduction = page.locator("#invoice-lines tbody tr").nth(1)
                deduction.locator(".line-description").fill("TEST Abzug")
                deduction.locator(".line-net").fill("-35")
                expect(page.locator("#sum-gross")).to_contain_text("29,75")
                page.locator('button[value="save_draft"]').click()
                expect(page.get_by_text("Bearbeitbarer Entwurf – keine Rechnung")).to_be_visible()
                draft, = [item for item in invoices(self.root) if item["status"] == "draft"]
                self.assertEqual(("25.00", "4.75", "29.75"),
                                 tuple(draft["totals"][key] for key in ("net", "tax", "gross")))
                page.goto(object_url)
                page.locator('[name="status"]').select_option("inactive")
                page.locator("#object-edit-form button[type=submit]").click()
                expect(page.get_by_text("Nicht für neue Rechnungspositionen verfügbar.", exact=False)).to_be_visible()
                crm = ContactCRMStore(self.root).record(self.contact_id)
                crm["addresses"][0]["street"] = "TEST Current Street 2"
                ContactCRMStore(self.root).save(self.contact_id, crm, actor)
                page.goto(f"{self.base_url}/documents/business/contacts/{self.contact_id}/invoice?invoice_id={draft['invoice_id']}")
                expect(page.locator("#invoice-address-mode")).to_have_value("snapshot")
                expect(page.locator("#invoice-snapshot-address")).to_contain_text("TEST Street 1")
                expect(row.locator(".object-name")).to_contain_text("Artikel nicht verfügbar")
                expect(row.locator('[name="line_unit"]')).to_have_value("HUR")
                expect(row.locator(".line-description")).to_have_value(description)
                expect(deduction.locator(".line-net")).to_have_value("-35.00")
                page.locator('button[value="save_draft"]').click()
                expect(page.get_by_text("Bearbeitbarer Entwurf – keine Rechnung")).to_be_visible()
                retained, = [item for item in invoices(self.root) if item["status"] == "draft"]
                self.assertEqual(draft["lines"], retained["lines"])
                self.assertEqual(draft["buyer"], retained["buyer"])
                page.goto(f"{self.base_url}/documents/business/contacts/{self.contact_id}/invoice?invoice_id={draft['invoice_id']}")
                page.locator("#invoice-address-mode").select_option("existing")
                current = page.locator("#invoice-address-select option").filter(has_text="TEST Current Street 2")
                page.locator("#invoice-address-select").select_option(current.get_attribute("value"))
                page.locator('button[value="save_draft"]').click()
                expect(page.get_by_text("Bearbeitbarer Entwurf – keine Rechnung")).to_be_visible()
                updated, = [item for item in invoices(self.root) if item["status"] == "draft"]
                self.assertEqual("TEST Current Street 2", updated["buyer"]["street"])

            finally:
                context.close()
                browser.close()

    def test_invoice_draft_form_reflows_and_recalculates_at_mobile_widths(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            context = browser.new_context(viewport={"width": 430, "height": 900})
            context.add_cookies([{
                "name": app.config.get("SESSION_COOKIE_NAME", "session"),
                "value": self.cookie,
                "url": self.base_url,
            }])
            try:
                page = context.new_page()
                url = f"{self.base_url}/documents/business/contacts/{self.contact_id}/invoice"
                page.on("dialog", lambda dialog: dialog.accept())
                for width in (320, 360, 390, 430, 1024, 1280, 1440, 1920):
                    with self.subTest(width=width):
                        page.set_viewport_size({"width": width, "height": 576 if width == 1024 else 900})
                        page.goto(url)
                        page.locator("#invoice-lines").wait_for(state="attached")
                        invoice_stylesheet = page.locator(
                            'head link[rel="stylesheet"][href*="invoice-draft.css"]'
                        )
                        self.assertEqual(1, invoice_stylesheet.count())
                        self.assertEqual(0, page.locator("body style").count())
                        self.assertLessEqual(
                            page.evaluate("document.documentElement.scrollWidth"), width + 1,
                            "invoice form causes page-level horizontal scrolling",
                        )
                        self.assertFalse(page.locator("#invoice-lines thead").is_visible())

                        page.get_by_role("button", name="+ freie Position").click()
                        row = page.locator("#invoice-lines tbody tr").first
                        row.locator(".line-description").fill("TEST - Beratung am 31.12.2026\nTEST - Fahrtzeit separat")
                        self.assertIn("\n", row.locator(".line-description").input_value())
                        row.locator(".line-qty").fill("2")
                        row.locator(".line-net").fill("10")
                        row.locator(".line-vat").fill("19")
                        self.assertIn("20,00", page.locator("#sum-net").inner_text())
                        self.assertIn("3,80", page.locator("#sum-tax").inner_text())
                        self.assertIn("23,80", page.locator("#sum-gross").inner_text())
                        for selector in (".line-description", ".line-qty", "select[name='line_unit']",
                                         ".line-net", ".line-vat", ".move-line-up", ".remove-line"):
                            bounds = row.locator(selector).bounding_box()
                            self.assertIsNotNone(bounds, f"{selector} is not visible at {width}px")
                            self.assertGreaterEqual(bounds["x"], -1, f"{selector} extends left at {width}px: {bounds}")
                            self.assertLessEqual(
                                bounds["x"] + bounds["width"], width + 1,
                                f"{selector} extends right at {width}px: {bounds}",
                            )
                        self.assertEqual("Menge", row.locator(".line-qty").get_attribute("aria-label"))
                        if width >= 1024:
                            self.assertGreaterEqual(row.locator(".line-qty").bounding_box()["width"], 80)
                            self.assertGreaterEqual(row.locator(".line-net").bounding_box()["width"], 80)
                        label = page.locator("#invoice-lines td:nth-child(2)").evaluate(
                            "node => getComputedStyle(node, '::before').content"
                        )
                        self.assertIn("Menge", label)
            finally:
                context.close()
                browser.close()


if __name__ == "__main__":
    unittest.main()
