"""Authenticated browser-route coverage for LDIF and VTODO migration imports."""
from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path

from app import app, db as database
from app.calendar_collections import CalendarCollections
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
