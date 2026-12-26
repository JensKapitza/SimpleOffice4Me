"""Period navigation uses the existing authorization and agenda filters."""
from __future__ import annotations

from datetime import datetime, timedelta

from bs4 import BeautifulSoup

from app import app
from app.calendar_store import CalendarStore
from app.contact_store import ContactStore
from app.settings_store import SettingsStore
from app.todo_store import TodoStore
from app.v3_workboard import WorkboardService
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

    def test_calendar_time_change_orders_offsets_without_rewriting_display(self):
        root = app.config["DOCUMENT_ROOT"]
        SettingsStore(root).save({"v3": {"v3.workboard": True}}, "owner")
        contacts, calendar = ContactStore(root), CalendarStore(root)
        contact = contacts.upsert({"display_name": "Musterkunde"}, "owner")["contact_id"]
        other = contacts.upsert({"display_name": "Anderer Musterkunde"}, "owner")["contact_id"]

        def add(title, start, end, customer=contact, actor="owner"):
            return calendar.add(title, "synthetic appointment", start, end, customer, actor,
                                metadata={"project_id": "projekt-a"})["event_id"]

        # Start and end are the original source values, not normalized fixture
        # offsets. A and Z represent one instant; B is 45 minutes later.
        originals = {
            "B, nach der Zeitumstellung": ("2026-10-25T02:15+01:00", "2026-10-25T02:35+01:00"),
            "Z, gleicher Zeitpunkt in UTC": ("2026-10-25T00:30+00:00", "2026-10-25T00:50+00:00"),
            "A, vor der Zeitumstellung": ("2026-10-25T02:30+02:00", "2026-10-25T02:50+02:00"),
            "Ganztägiger Kontrolltermin": ("2026-10-25", "2026-10-26"),
            "Kontrolltermin ohne Offset": ("2026-10-25T10:00", "2026-10-25T10:30"),
        }
        originals["Floating zwischen den Terminen"] = ("2026-10-25T01:00", "2026-10-25T01:20")
        early = "Kalendarischer Tag vor der UTC-Grenze"
        originals[early] = ("2026-10-25T00:15+02:00", "2026-10-25T00:35+02:00")
        ids = {title: add(title, *bounds) for title, bounds in originals.items()}
        todos = TodoStore(root)
        task = "Aufgabe mit Offset"
        task_start, task_end = "2026-10-25T02:20+01:00", "2026-10-25T02:25+01:00"
        ids[task] = todos.add(task, "owner", {
            "contact_id": contact, "project_id": "projekt-a", "start": task_start, "due": task_end,
        })["id"]
        originals[task] = (task_start, task_end)
        add("Termin eines anderen Kunden", "2026-10-25T03:00+01:00", "2026-10-25T03:15+01:00", other)
        add("Nicht freigegebener Termin", "2026-10-25T03:15+01:00", "2026-10-25T03:30+01:00",
            actor="outsider")
        before = {path: path.read_bytes() for path in (calendar.path, contacts.contacts_path, todos.path)}
        filters = {"contact_id": contact, "project_id": "projekt-a"}
        day = "Ganztägiger Kontrolltermin"
        floating = "Floating zwischen den Terminen"
        late = "Kontrolltermin ohne Offset"
        a, b, z = ("A, vor der Zeitumstellung", "B, nach der Zeitumstellung", "Z, gleicher Zeitpunkt in UTC")
        cases = [
            ("2026-10-25", 1, [day, z, floating, b, task, a, late], [day, a, floating, z, task, b, late]),
            ("2026-10-24", 7, [day, early, z, floating, b, task, a, late],
             [day, early, a, floating, z, task, b, late]),
        ]
        for date, days, baseline, expected in cases:
            with self.subTest(date=date, days=days):
                lower = datetime.fromisoformat(date)
                rows = WorkboardService(root).agenda(
                    "owner", lower, lower + timedelta(days=days), **filters,
                )
                response = self.client.get("/workboard-v3", query_string={"date": date, "days": days, **filters})
                self.assertEqual(200, response.status_code)
                page = BeautifulSoup(response.data, "html.parser")
                cards = page.select("article .card-body")
                shown = [card.select_one("strong").get_text(strip=True) for card in cards]
                for title in (day, floating, task, late):
                    self.assertEqual(baseline.index(title), shown.index(title), title)
                self.assertEqual(expected, shown)
                self.assertEqual(expected, [row["title"] for row in rows])
                for card, row in zip(cards, rows, strict=True):
                    title = row["title"]
                    start, end = originals[title]
                    projected = (start + "T00:00", end + "T00:00") if len(start) == 10 else (start, end)
                    self.assertEqual(projected, (row["start"], row["end"]))
                    self.assertEqual(projected, tuple(card.select_one(f'input[name="{key}"]')["value"]
                                                      for key in ("start", "end")))
                    self.assertIn(ids[title], card.select_one('form[method="post"]')["action"])
                    if title != task:
                        stored = calendar.get(ids[title], "owner")
                        self.assertEqual((start, end), (stored["start"], stored["end"]))
        for path, content in before.items():
            self.assertEqual(content, path.read_bytes())
