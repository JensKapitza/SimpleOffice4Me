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
