import tempfile
import unittest
from pathlib import Path

from app.calendar_collections import CalendarCollections
from app.calendar_store import CalendarStore
from app.contact_store import ContactStore
from app.ldif_contacts import convert_ldif


ICS = """BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:shared-source@example.test
DTSTART:20270103T100000Z
DTEND:20270103T110000Z
SUMMARY:Migration
DESCRIPTION:Calendar migration
END:VEVENT
END:VCALENDAR
"""

LDIF = b"""version: 1

dn: cn=ada,ou=contacts
objectClass: mozillaAbPersonAlpha
cn:: QWRhIE3DvGxsZXI=
givenName: Ada
sn:: TcO8bGxlcg==
mail: ada@example.test
mozillaSecondEmail: other@example.test
telephoneNumber: 123
mobile: 456
description: line
 continued
street: Teststrasse 1
l: Berlin
xCustomAttribute: custom

"""


class MigrationImportsTest(unittest.TestCase):
    def test_all_day_duration_validation_leaves_calendar_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            collections = CalendarCollections(directory)
            calendar_id = collections.create("DATE events", "alice")["calendar_id"]
            store = CalendarStore(directory)
            base = ICS.replace("DTSTART:20270103T100000Z", "DTSTART;VALUE=DATE:20270103")
            end = "DTEND:20270103T110000Z"
            for bad in (end, "DTEND;VALUE=DATE:20270103", "DTEND;VALUE=DATE:20270102",
                        "DURATION:PT24H", "DURATION:P0D", "DURATION:P999999999W",
                        "DURATION:P1D\nDTEND;VALUE=DATE:20270104"):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    store.import_ics(base.replace(end, bad), "alice", calendar_id)
                self.assertEqual([], store.events("alice", calendar_id))
            store.import_ics(base.replace(end, "DURATION:P1W"), "alice", calendar_id)
            self.assertEqual("2027-01-10", store.events("alice", calendar_id)[0]["end"])

    def test_calendar_uid_is_scoped_and_sync_journal_updated(self):
        with tempfile.TemporaryDirectory() as directory:
            collections = CalendarCollections(directory)
            store = CalendarStore(directory)
            a = collections.create("A", "alice")["calendar_id"]
            b = collections.create("B", "alice")["calendar_id"]
            _, old_token = collections.sync_changes(a, "alice")
            self.assertEqual(1, store.import_ics(ICS, "alice", a))
            self.assertEqual(1, store.import_ics(ICS, "alice", b))
            self.assertEqual(1, store.import_ics(ICS.replace("SUMMARY:Migration", "SUMMARY:Updated"), "alice", a))
            self.assertEqual(["Updated"], [item["title"] for item in store.events("alice", a)])
            self.assertEqual(["Migration"], [item["title"] for item in store.events("alice", b)])
            self.assertEqual([], store.events("alice", "default"))
            changes, new_token = collections.sync_changes(a, "alice", old_token)
            self.assertNotEqual(old_token, new_token)
            self.assertTrue(any(change["resource"] == store.events("alice", a)[0]["event_id"] + ".ics" for change in changes))
            collections.update_sharing(a, {"bob": "edit"}, "alice")
            with self.assertRaises(ValueError):
                store.import_ics(ICS, "bob", a)

    def test_calendar_dav_uid_conflict_is_not_overwritten(self):
        from app.caldav import _parse_ics

        with tempfile.TemporaryDirectory() as directory:
            collections = CalendarCollections(directory)
            target = collections.create("A", "alice")["calendar_id"]
            collections.put_event(target, "other.ics", _parse_ics(ICS), "alice")
            store = CalendarStore(directory)
            with self.assertRaisesRegex(ValueError, "UID conflicts"):
                store.import_ics(ICS, "alice", target)
            self.assertEqual(1, len(store.events("alice", target)))

    def test_ldif_preview_and_idempotent_import(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ContactStore(directory)
            cards, preview = convert_ldif(LDIF, "alice", "SOGo personal")
            self.assertFalse(Path(directory, ".simpleoffice-meta").exists())
            self.assertEqual(1, preview["total"])
            self.assertEqual("Ada Müller", preview["rows"][0]["name"])
            self.assertIn("xcustomattribute", preview["retained_attributes"])
            self.assertEqual(1, store.import_vcards(cards, "alice"))
            self.assertEqual(1, store.import_vcards(cards, "alice"))
            contacts = store.contacts("alice")
            self.assertEqual(1, len(contacts))
            self.assertIn("SOGo personal", contacts[0]["groups"])
            exported = store.export_vcards("alice")
            self.assertIn("other@example.test", exported)
            self.assertIn("X-LDIF-XCUSTOMATTRIBUTE:custom", exported)
            other, _ = convert_ldif(LDIF, "bob", "SOGo personal")
            self.assertNotEqual(cards, other)
            self.assertEqual(1, store.import_vcards(other, "bob"))
            self.assertEqual(1, len(store.contacts("bob")))

    def test_compact_ldif_and_vcard_birthdays_survive_import_and_retry(self):
        from app.contact_birthdays import normal_birthday

        fixtures = (
            (b"birthdate: 19960415", None, "1996-04-15", "1996-04-15"),
            (b"birthmonth: 2\nbirthday: 29", None, "--02-29", "--02-29"),
            (None, "--0229", "--02-29", "--02-29"),
            (b"birthdate: 19990229", None, "19990229", ""),
        )
        for field, compact, stored, projected in fixtures:
            with self.subTest(field=field, vcard=compact), tempfile.TemporaryDirectory() as directory:
                store = ContactStore(directory)
                if field is not None:
                    ldif = b"dn: cn=Fixture,dc=example\ncn: Fixture\n" + field + b"\n\n"
                    cards, _ = convert_ldif(ldif, "alice", "SOGo birthday fixture")
                else:
                    cards = ("BEGIN:VCARD\r\nVERSION:4.0\r\nUID:fixture-compact\r\n"
                             f"FN:Fixture\r\nBDAY:{compact}\r\nEND:VCARD\r\n")
                self.assertEqual(1, store.import_vcards(cards, "alice"))
                first, = store.contacts("alice")
                self.assertEqual(1, store.import_vcards(cards, "alice"))
                result, = store.contacts("alice")
                self.assertEqual(first["contact_id"], result["contact_id"])
                self.assertEqual(stored, result["fields"]["birthday"])
                self.assertEqual(projected, normal_birthday(result["fields"]["birthday"]))

    def test_ldif_rejects_external_values_changes_and_distribution_lists(self):
        for suffix in (
            b"jpegPhoto:< file:///etc/passwd\n",
            b"changetype: modify\n",
            b"member: cn=other\n",
            b"userPassword: secret\n",
            b"photo:: invalid!\n",
        ):
            with self.subTest(suffix=suffix), self.assertRaises(ValueError):
                convert_ldif(LDIF.rstrip(b"\n") + b"\n" + suffix + b"\n", "alice", "Book")


TASKS = """BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VTODO
UID:task-one@example.test
SUMMARY:First task
DUE;VALUE=DATE:20270103
STATUS:NEEDS-ACTION
END:VTODO
BEGIN:VTODO
UID:task-two@example.test
SUMMARY:Second task
STATUS:COMPLETED
COMPLETED:20261202T090000Z
END:VTODO
BEGIN:VEVENT
UID:event@example.test
SUMMARY:Event
DTSTART:20270103T100000Z
END:VEVENT
END:VCALENDAR
"""


class VTodoBatchImportTest(unittest.TestCase):
    def test_preview_commit_skip_and_conflict(self):
        from app.todo_store import TodoStore

        with tempfile.TemporaryDirectory() as directory:
            store = TodoStore(directory)
            list_id = store.default_list_id("alice")
            preview = store.import_vtodo_batch(TASKS, "alice", list_id)
            self.assertEqual(2, preview["new"])
            self.assertEqual(1, preview["ignored_events"])
            self.assertFalse(store.path.exists())
            _, old_token = store.sync_changes("alice", list_id=list_id)
            self.assertEqual(2, store.import_vtodo_batch(TASKS, "alice", list_id, preview=False)["imported"])
            items = {item["uid"]: item for item in store.items("alice", list_id=list_id)}
            self.assertEqual("2027-01-03", items["task-one@example.test"]["due"])
            self.assertEqual("completed", items["task-two@example.test"]["status"])
            changes, _ = store.sync_changes("alice", old_token, list_id)
            self.assertEqual(2, len(changes))
            self.assertEqual(2, store.import_vtodo_batch(TASKS, "alice", list_id, preview=False)["already_imported"])
            changed = TASKS.replace("First task", "Changed elsewhere")
            self.assertEqual(1, store.import_vtodo_batch(changed, "alice", list_id)["conflicts"])
            with self.assertRaisesRegex(ValueError, "UID conflicts"):
                store.import_vtodo_batch(changed, "alice", list_id, preview=False)
            self.assertEqual("First task", next(item["title"] for item in store.items("alice") if item["uid"] == "task-one@example.test"))

    def test_foreign_target_and_duplicate_uid_rejected(self):
        from app.todo_store import TodoStore

        with tempfile.TemporaryDirectory() as directory:
            store = TodoStore(directory)
            target = store.create_list({"name": "Private"}, "alice")["list_id"]
            with self.assertRaises(ValueError):
                store.import_vtodo_batch(TASKS, "bob", target, preview=False)
            duplicate = TASKS.replace("task-two@example.test", "task-one@example.test")
            with self.assertRaises(ValueError):
                store.import_vtodo_batch(duplicate, "alice", target, preview=False)
            self.assertEqual([], store.items("alice", list_id=target))
