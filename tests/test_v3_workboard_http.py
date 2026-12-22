"""Period navigation uses the existing authorization and agenda filters."""
from __future__ import annotations

from bs4 import BeautifulSoup

from app import app
from app.calendar_store import CalendarStore
from app.contact_store import ContactStore
from app.settings_store import SettingsStore
from app.todo_store import TodoStore
from tests.http_api_fixture import PublicHttpTestCase


class WorkboardPeriodHttpTests(PublicHttpTestCase):
    def test_change_period_retains_all_active_filters_and_no_writes(self):
        root = app.config["DOCUMENT_ROOT"]
        settings = SettingsStore(root)
        settings.save({"v3": {"v3.workboard": True}}, "owner")
        contacts, calendar, todos = ContactStore(root), CalendarStore(root), TodoStore(root)
        first = contacts.upsert({"display_name": "Musterkunde A"}, "owner")["contact_id"]
        other = contacts.upsert({"display_name": "Musterkunde B"}, "owner")["contact_id"]
        foreign = contacts.upsert({"display_name": "Nicht sichtbarer Kunde"}, "outsider")["contact_id"]

        def event(title, day, contact, project, actor="owner"):
            calendar.add(title, "synthetic appointment", f"2026-10-{day}T08:00:00", f"2026-10-{day}T09:00:00",
                         contact, actor, metadata={"project_id": project})

        event("Erster Zeitraum für A", "01", first, "projekt-a")
        event("Neuer Zeitraum für A", "12", first, "projekt-a")
        event("Anderes Projekt von A", "12", first, "projekt-b")
        event("B im selben Projekt", "12", other, "projekt-a")
        event("Privater Termin i. d. Auswahl", "12", first, "projekt-a", "outsider")
        event("Privater Termin für C", "12", foreign, "projekt-a", "outsider")
        todos.add("Offene Aufgabe von A", "owner", {
            "contact_id": first, "project_id": "projekt-a", "status": "needs-action",
            "start": "2026-10-12T10:00:00",
        })
        records = {path: path.read_bytes() for path in (calendar.path, contacts.contacts_path, todos.path)}

        def load(**query):
            reply = self.client.get("/workboard-v3", query_string=query)
            self.assertEqual(200, reply.status_code)
            return BeautifulSoup(reply.data, "html.parser")

        def period_payload(page, *, start, days):
            form = page.select_one("form[method=get]:has(#workboard-date)")
            self.assertIsNotNone(form)
            payload = {field["name"]: field["value"] for field in form.select("input[type=hidden]")}
            return {**payload, "date": start, "days": days}

        def titles(page):
            return [node.get_text(strip=True) for node in page.select("article .card-body strong")]

        current_filters = {"contact_id": first, "project_id": "projekt-a", "status": "active"}
        original = load(date="2026-10-01", days=1, **current_filters)
        self.assertEqual(["Erster Zeitraum für A"], titles(original))
        moved = period_payload(original, start="2026-10-12", days=7)
        self.assertEqual({**current_filters, "date": "2026-10-12", "days": 7}, moved)
        narrowed = load(**moved)
        self.assertEqual(["Neuer Zeitraum für A"], titles(narrowed))
        self.assertEqual("2026-10-12", narrowed.select_one("#workboard-date")["value"])
        self.assertEqual("7", narrowed.select_one("#workboard-days option[selected]")["value"])

        # Deliberately requesting a private identifier must not reveal records.
        inaccessible = load(**{**moved, "contact_id": foreign})
        self.assertEqual([], titles(inaccessible))
        self.assertNotIn("Nicht sichtbarer Kunde", inaccessible.get_text())
        self.assertNotIn("Privater Termin", inaccessible.get_text())
        # Filtering still works for the other visible contact, and no empty
        # filters are introduced when opening the workboard without a filter.
        other_page = load(**{**moved, "contact_id": other})
        self.assertEqual(["B im selben Projekt"], titles(other_page))
        unfiltered = load(date="2026-10-12", days=7)
        self.assertEqual({"date": "2026-10-12", "days": 7},
                         period_payload(unfiltered, start="2026-10-12", days=7))
        self.assertEqual({"Neuer Zeitraum für A", "Anderes Projekt von A", "B im selben Projekt",
                          "Offene Aufgabe von A"}, set(titles(unfiltered)))
        for path, before in records.items():
            self.assertEqual(before, path.read_bytes())
