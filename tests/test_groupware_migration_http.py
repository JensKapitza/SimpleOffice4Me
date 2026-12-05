"""Authenticated browser-route coverage for LDIF and VTODO migration imports."""
from __future__ import annotations

import base64
import io
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from bs4 import BeautifulSoup

from app import app, db as database
from app.calendar_collections import CalendarCollections
from app.calendar_store import CalendarStore
from app.contact_store import ContactStore
from app.todo_store import TodoStore


LDIF = b"""version: 1

dn: cn=ada,ou=contacts
objectClass: inetOrgPerson
cn: Ada Example
mail: ada@example.test

"""
VTODO = b"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VTODO
UID:move-me@example.test
SUMMARY:Migration task
DUE;VALUE=DATE:20270103
STATUS:NEEDS-ACTION
END:VTODO
END:VCALENDAR
"""
VEVENT = b"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:appointment@example.test
DTSTART:20270103T100000Z
DTEND:20270103T110000Z
SUMMARY:Migration appointment
END:VEVENT
END:VCALENDAR
"""


class GroupwareMigrationHttpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        keys = ("DATABASE", "DOCUMENT_ROOT", "TESTING", "TEST_CSRF_PROTECTION")
        self.saved = {key: app.config.get(key) for key in keys}
        app.config.update(
            TESTING=True, TEST_CSRF_PROTECTION=False,
            DATABASE=str(root / "users.sqlite"), DOCUMENT_ROOT=str(root / "documents"),
        )
        with app.app_context():
            database.ensure_auth_database()
        self.client = app.test_client()
        self.client.post("/auth/register", data={"username": "alice", "password": "alice-password-123"})
        self.client.post("/auth/login", data={"username": "alice", "password": "alice-password-123"})

    def tearDown(self):
        app.config.update(self.saved)

    def test_import_routes_require_login_before_parsing_uploads(self):
        client = app.test_client()
        response = client.post("/documents/contacts/import/ldif/preview", data={
            "ldif_file": (io.BytesIO(LDIF), "contacts.ldif"),
        }, content_type="multipart/form-data")
        self.assertIn(response.status_code, (302, 401))
        self.assertFalse(ContactStore(app.config["DOCUMENT_ROOT"]).contacts("alice"))

    def test_ldif_preview_is_non_mutating_and_import_creates_the_contact(self):
        preview = self.client.post("/documents/contacts/import/ldif/preview", data={
            "source_book": "Old address book",
            "ldif_file": (io.BytesIO(LDIF), "contacts.ldif"),
        }, content_type="multipart/form-data")
        self.assertEqual(200, preview.status_code)
        self.assertIn("No contacts were written", preview.get_data(as_text=True))
        contacts = ContactStore(app.config["DOCUMENT_ROOT"])
        self.assertEqual([], contacts.contacts("alice"))

        imported = self.client.post("/documents/contacts/import/ldif", data={
            "source_book": "Old address book",
            "ldif_file": (io.BytesIO(LDIF), "contacts.ldif"),
        }, content_type="multipart/form-data", follow_redirects=True)
        self.assertEqual(200, imported.status_code)
        self.assertEqual("Ada Example", contacts.contacts("alice")[0]["fields"]["display_name"])

    def test_vtodo_preview_then_explicit_import_and_replay_are_safe(self):
        list_id = TodoStore(app.config["DOCUMENT_ROOT"]).default_list_id("alice")
        preview = self.client.post("/documents/tasks/import/vtodo", data={
            "list_id": list_id, "task_file": (io.BytesIO(VTODO), "tasks.ics"),
        }, content_type="multipart/form-data")
        self.assertEqual(200, preview.status_code)
        self.assertIn("No tasks were written", preview.get_data(as_text=True))
        self.assertEqual([], TodoStore(app.config["DOCUMENT_ROOT"]).items("alice", list_id=list_id))

        expected_counts = (1, 1)
        for expected_count in expected_counts:
            response = self.client.post("/documents/tasks/import/vtodo", data={
                "mode": "import", "list_id": list_id,
                "task_file": (io.BytesIO(VTODO), "tasks.ics"),
            }, content_type="multipart/form-data", follow_redirects=True)
            self.assertEqual(200, response.status_code)
            rows = TodoStore(app.config["DOCUMENT_ROOT"]).items("alice", list_id=list_id)
            self.assertEqual(expected_count, len(rows))
        self.assertEqual(["move-me@example.test"], [row["uid"] for row in rows])

    def test_vtodo_cannot_be_imported_into_another_users_list(self):
        foreign_list = TodoStore(app.config["DOCUMENT_ROOT"]).default_list_id("bob")
        response = self.client.post("/documents/tasks/import/vtodo", data={
            "mode": "import", "list_id": foreign_list,
            "task_file": (io.BytesIO(VTODO), "tasks.ics"),
        }, content_type="multipart/form-data", follow_redirects=True)
        self.assertEqual(200, response.status_code)
        self.assertEqual([], TodoStore(app.config["DOCUMENT_ROOT"]).items("bob", list_id=foreign_list))

    def test_migration_forms_require_an_explicit_owned_target(self):
        root = app.config["DOCUMENT_ROOT"]
        actor = "alice"
        calendars = CalendarCollections(root)
        owned_calendar = calendars.create("Migration Calendar", actor)["calendar_id"]
        other_calendar = calendars.create("Private Calendar", "bob")["calendar_id"]
        todos = TodoStore(root)
        owned_list = todos.create_list({"name": "Migration Tasks"}, actor)["list_id"]
        other_list = todos.create_list({"name": "Private Tasks"}, "bob")["list_id"]
        for page_url, select_id, owner_id, other_id in (
            ("/documents/calendar", "calendar-import-target", owned_calendar, other_calendar),
            ("/documents/tasks", "task-import-list", owned_list, other_list),
            ("/documents/tasks?view=kanban", "task-import-list", owned_list, other_list),
        ):
            with self.subTest(page=page_url):
                page = self.client.get(page_url)
                self.assertEqual(200, page.status_code)
                dom = BeautifulSoup(page.data, "html.parser")
                target = dom.find("select", id=select_id)
                self.assertIsNotNone(target)
                self.assertTrue(target.has_attr("required"))
                options = target.find_all("option", recursive=False)
                self.assertEqual("", options[0]["value"])
                self.assertTrue(options[0].has_attr("selected"))
                self.assertTrue(options[0].has_attr("disabled"))
                self.assertEqual([options[0]], [option for option in options if option.has_attr("selected")])
                self.assertIn(owner_id, [option["value"] for option in options[1:]])
                self.assertNotIn(other_id, [option["value"] for option in options[1:]])
        for endpoint in ("/documents/calendar/import", "/documents/calendar/import/preview"):
            result = self.client.post(endpoint, data={
                "calendar_id": "", "calendar_file": (io.BytesIO(VEVENT), "calendar.ics"),
            }, content_type="multipart/form-data")
            self.assertEqual(302, result.status_code)
        self.assertEqual([], CalendarStore(root).events(actor))
        result = self.client.post("/documents/tasks/import/vtodo", data={
            "list_id": "", "mode": "import", "task_file": (io.BytesIO(VTODO), "tasks.ics"),
        }, content_type="multipart/form-data")
        self.assertEqual(302, result.status_code)
        self.assertEqual([], todos.items(actor))

    def test_calendar_preview_validates_target_ownership_without_writing(self):
        collections = CalendarCollections(app.config["DOCUMENT_ROOT"])
        target = collections.create("Migration calendar", "alice")
        preview = self.client.post("/documents/calendar/import/preview", data={
            "calendar_id": target["calendar_id"],
            "calendar_file": (io.BytesIO(VEVENT), "calendar.ics"),
        }, content_type="multipart/form-data")
        self.assertEqual(200, preview.status_code)
        self.assertIn("Migration calendar", preview.get_data(as_text=True))

        foreign = collections.create("Private", "bob")
        rejected = self.client.post("/documents/calendar/import/preview", data={
            "calendar_id": foreign["calendar_id"],
            "calendar_file": (io.BytesIO(VEVENT), "calendar.ics"),
        }, content_type="multipart/form-data")
        self.assertEqual(302, rejected.status_code)

    def test_timed_ics_duration_import_preserves_end_and_export(self):
        root = app.config["DOCUMENT_ROOT"]
        actor = "alice"
        calendars = CalendarCollections(root)
        calendar_id = calendars.create("SOGo migration", actor)["calendar_id"]
        fixtures = (
            ("absolute", "20270103T100005Z", "", "PT45M2S", "20270103T104507Z"),
            ("floating", "20270103T100000", "", "PT36H", "20270104T220000"),
            ("spring", "20270328T014500", ";TZID=Europe/Berlin", "PT30M", "20270328T011500Z"),
            ("nominal", "20270327T100000", ";TZID=Europe/Berlin", "P1DT2H", "20270328T100000Z"),
            ("autumn", "20271031T024500", ";TZID=Europe/Berlin", "PT30M", "20271031T011500Z"),
        )
        lines = ["BEGIN:VCALENDAR", "VERSION:2.0"]
        for title, start, zone, duration, _ in fixtures:
            lines += ["BEGIN:VEVENT", f"UID:{title}@test.invalid", f"SUMMARY:{title}",
                      f"DTSTART{zone}:{start}", f"DURATION:{duration}", "END:VEVENT"]
        payload = "\r\n".join([*lines, "END:VCALENDAR", ""]).encode("utf-8")
        imported = self.client.post("/documents/calendar/import", data={
            "calendar_id": calendar_id, "calendar_file": (io.BytesIO(payload), "sogo.ics"),
        }, content_type="multipart/form-data")
        self.assertEqual(302, imported.status_code)
        self.assertEqual(len(fixtures), len(CalendarStore(root).events(actor, calendar_id)))
        export = self.client.get("/documents/calendar/export.ics")
        self.assertEqual(200, export.status_code)
        by_title = {row["title"]: row for row in CalendarStore(root).events(actor, calendar_id)}
        for title, _start, _zone, _duration, end in fixtures:
            with self.subTest(title=title):
                stored = by_title[title]
                self.assertNotEqual(stored["start"], stored["end"])
                self.assertIn(f"DTEND:{end}\r\nSUMMARY:{title}", export.text)
        self.assertIn("DTSTART:20270103T100005Z", export.text)
        starts_before_fold = datetime.fromisoformat("2027-10-31T00:40+00:00")
        ends_after_fold = datetime.fromisoformat("2027-10-31T01:20+00:00")
        rows = CalendarStore(root).occurrences(actor, starts_before_fold, ends_after_fold, calendar_id)
        self.assertEqual(["autumn"], [row["title"] for row in rows])
        self.assertEqual("2027-10-31T02:45+02:00", rows[0]["start"])
        self.assertEqual("2027-10-31T02:15+01:00", rows[0]["end"])

    def test_conflicting_timed_ics_duration_does_not_replace_existing_event(self):
        root = app.config["DOCUMENT_ROOT"]
        actor = "alice"
        calendar_id = CalendarCollections(root).create("Migration", actor)["calendar_id"]
        store = CalendarStore(root)
        for payload in (
            VEVENT,
            VEVENT.replace(b"Migration appointment", b"Incorrect replacement").replace(
                b"END:VEVENT", b"DURATION:PT10M\nEND:VEVENT",
            ),
        ):
            self.client.post("/documents/calendar/import", data={
                "calendar_id": calendar_id, "calendar_file": (io.BytesIO(payload), "sogo.ics"),
            }, content_type="multipart/form-data")
        events = store.events(actor, calendar_id)
        self.assertEqual(1, len(events))
        self.assertEqual("Migration appointment", events[0]["title"])
        self.assertEqual("2027-01-03T11:00+00:00", events[0]["end"])

    def test_sogo_all_day_import_round_trips_through_export_and_web_edit(self):
        root = app.config["DOCUMENT_ROOT"]
        actor = "alice"
        calendars = CalendarCollections(root)
        calendar_id = calendars.create("SOGo migration", actor)["calendar_id"]
        calendars.activate(actor, "synthetic-dav-password", actor)
        token = base64.b64encode(b"alice:synthetic-dav-password").decode("ascii")
        auth = {"Authorization": f"Basic {token}"}
        store = CalendarStore(root)
        events = (
            ("birthday", "20270328", "20270329", "RRULE:FREQ=YEARLY;COUNT=4\r\nEXDATE;VALUE=DATE:20280328"),
            ("workshop", "20271030", "20271101", "DTEND;VALUE=DATE:20271101"),
            ("holiday", "20271222", "20271225", "DURATION:P3D"),
        )
        lines = ["BEGIN:VCALENDAR", "VERSION:2.0"]
        for title, start, _end, extra in events:
            lines += ["BEGIN:VEVENT", f"UID:{title}@test.invalid", f"SUMMARY:{title}",
                      f"DTSTART;VALUE=DATE:{start}", extra, "END:VEVENT"]
        payload = "\r\n".join([*lines, "END:VCALENDAR", ""]).encode("utf-8")
        for _ in range(2):
            imported = self.client.post("/documents/calendar/import", data={
                "calendar_id": calendar_id, "calendar_file": (io.BytesIO(payload), "sogo.ics"),
            }, content_type="multipart/form-data")
            self.assertEqual(302, imported.status_code)
        by_title = {row["title"]: row for row in store.events(actor, calendar_id)}
        self.assertEqual(3, len(by_title))
        page = self.client.get("/documents/calendar?month=2027-03")
        self.assertEqual(200, page.status_code)
        dom = BeautifulSoup(page.data, "html.parser")
        export = self.client.get("/documents/calendar/export.ics")
        self.assertEqual(200, export.status_code)
        iso_date = lambda v: f"{v[:4]}-{v[4:6]}-{v[6:]}"
        for title, begin, end, _extra in events:
            with self.subTest(title=title):
                stored = by_title[title]
                self.assertEqual(iso_date(begin), stored["start"])
                self.assertEqual(iso_date(end), stored["end"])
                self.assertIn(f"DTSTART;VALUE=DATE:{begin}", export.text)
                self.assertIn(f"DTEND;VALUE=DATE:{end}", export.text)
                edit_url = f'/documents/calendar/{stored["event_id"]}'
                form = dom.select_one(f'form[action="{edit_url}"]')
                self.assertIsNotNone(form)
                start_input = form.select_one('[name="start"]')
                end_input = form.select_one('[name="end"]')
                self.assertEqual("date", start_input["type"])
                self.assertEqual("date", end_input["type"])
                changed = self.client.post(edit_url, data={
                    "title": f"Edited {title}", "reason": stored["reason"], "start": start_input["value"],
                    "end": end_input["value"], "calendar_id": calendar_id,
                })
                self.assertEqual(302, changed.status_code)
                resource = f'/caldav/calendars/alice/{calendar_id}/{stored["event_id"]}.ics'
                dav = self.client.get(resource, headers=auth)
                self.assertEqual(200, dav.status_code)
                self.assertIn(f"SUMMARY:Edited {title}", dav.text)
                self.assertIn(f"UID:{title}@test.invalid", dav.text)
                self.assertIn(f"DTSTART;VALUE=DATE:{begin}", dav.text)
                self.assertIn(f"DTEND;VALUE=DATE:{end}", dav.text)
                if title == "birthday":
                    self.assertIn("RRULE:FREQ=YEARLY;COUNT=4", dav.text)
                    self.assertIn("EXDATE;VALUE=DATE:20280328", dav.text)
