"""Practical Work→customer entitlement transfer in a real browser."""
import importlib.util
import tempfile
import threading
import unittest
from pathlib import Path

from werkzeug.serving import make_server

from app import app
from app.contact_store import ContactStore
from app.customer_time_account import CustomerTimeAccountStore
from app.db import ensure_auth_database
from app.project_store import ProjectStore
from app.todo_store import TodoStore
from tests.test_customer_time_work_sources import ACTOR, OPEN, PRIVATE, seed_work


@unittest.skipUnless(importlib.util.find_spec("playwright"), "install the optional web-export extra")
class WorkTimeBrowserTest(unittest.TestCase):
    def test_assign_existing_task_and_import_with_csrf(self):
        from playwright.sync_api import expect, sync_playwright

        with tempfile.TemporaryDirectory() as work:
            saved = {k: app.config.get(k) for k in ("DATABASE", "DOCUMENT_ROOT", "TESTING", "TEST_CSRF_PROTECTION")}
            self.addCleanup(app.config.update, saved)
            root = Path(work) / "documents"
            app.config.update(TESTING=True, TEST_CSRF_PROTECTION=False, DATABASE=str(Path(work) / "users.sqlite"), DOCUMENT_ROOT=str(root))
            with app.app_context():
                ensure_auth_database()
            client = app.test_client()
            credentials = {"username": ACTOR, "password": "synthetic-browser-password"}
            client.post("/auth/register", data=credentials)
            client.post("/auth/login", data=credentials)
            with client.session_transaction() as session:
                session["simpleoffice_language"] = "de"
            contact_id = ContactStore(root).upsert({"display_name": "TEST Work Kunde"}, ACTOR)["contact_id"]
            _, task, entry = seed_work(root, "", title="TEST existing unassigned task")
            ledger = CustomerTimeAccountStore(root)
            ledger.open_period(contact_id, actor=ACTOR, **OPEN)
            cookie_name = app.config.get("SESSION_COOKIE_NAME", "session")
            cookie = client.get_cookie(cookie_name)
            self.assertIsNotNone(cookie)
            app.config["TEST_CSRF_PROTECTION"] = True
            server = make_server("127.0.0.1", 0, app, threaded=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_port}"
            account = f"{base}/documents/business/contacts/{contact_id}/time-account"
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch()
                    try:
                        context = browser.new_context(viewport={"width": 1024, "height": 576}, service_workers="block")
                        context.add_cookies([{"name": cookie_name, "value": cookie.value, "url": base}])
                        page = context.new_page()
                        page.goto(account)
                        expect(page.locator("#work-selection")).to_have_count(0)
                        page.get_by_role("link", name="Aufgaben und Kundenzuordnung prüfen").click()
                        page.locator(f"#task-{task['id']} summary").first.click()
                        page.locator(f"#account-contact-{task['id']}").select_option(contact_id)
                        page.locator(f"form[action='/documents/todo/{task['id']}'] button[type=submit]").click()
                        expect(page).to_have_url(base + "/documents/tasks")
                        assigned = next(row for row in TodoStore(root).items(ACTOR) if row["id"] == task["id"])
                        self.assertEqual(contact_id, assigned["contact_id"])
                        self.assertEqual(entry["entry_id"], assigned["time_entries"][0]["entry_id"])
                        page.goto(account)
                        for width, height in ((390, 844), (1024, 576), (1440, 900)):
                            page.set_viewport_size({"width": width, "height": height})
                            self.assertTrue(page.locator("#work-time-import").evaluate("n => n.scrollWidth <= n.clientWidth + 1"))
                            self.assertTrue(page.locator("main").evaluate("n => n.scrollWidth <= n.clientWidth + 1"))
                        page.set_viewport_size({"width": 1024, "height": 576})
                        source = page.locator("#work-selection option").filter(has_text="TEST existing unassigned task")
                        expect(source).to_have_count(1)
                        self.assertIn("0:15", source.inner_text())
                        page.locator("#work-selection").select_option(source.get_attribute("value"))
                        description = "TEST public service text\n" + "Long synthetic service description. " * 10
                        page.locator("#work-description").fill(description)
                        page.locator("#work-description").press("Tab")
                        expect(page.get_by_role("button", name="Work-Zeit verbindlich übernehmen")).to_be_focused()
                        before_tasks = TodoStore(root).path.read_bytes()
                        before_projects = ProjectStore(root).path.read_bytes()
                        page.get_by_role("button", name="Work-Zeit verbindlich übernehmen").press("Enter")
                        expect(page.locator("#time-remaining")).to_have_text("35:45")
                        expect(page.locator("#work-selection")).to_have_count(0)
                        page.reload()
                        expect(page.locator("#time-remaining")).to_have_text("35:45")
                        expect(page.locator("#time-entries article .text-break").first).to_have_text(description)
                        self.assertNotIn(PRIVATE, page.content())
                        self.assertEqual(before_tasks, TodoStore(root).path.read_bytes())
                        self.assertEqual(before_projects, ProjectStore(root).path.read_bytes())
                        booked = ledger.periods(contact_id)[0]["entries"][0]
                        self.assertEqual(entry["entry_id"], booked["source"]["entry_id"])
                        self.assertNotIn(PRIVATE, str(booked))
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join(timeout=5)
