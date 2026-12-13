"""Import format separation must preserve already-issued CSV identities."""
import hashlib
import unittest

from app.library.migration_csv import OWNED_JSON_KEYSPACE, edition_identity, import_plan


class LibraryImportIdentityDomainTests(unittest.TestCase):
    def test_colliding_source_labels_and_keys_are_independent(self):
        source = "own-json.v1." + hashlib.sha256(b"umzug").hexdigest()[:48]
        mapping = {"copy_key": "ID", "title": "Title", "isbn": "ISBN"}
        csv_data = b"ID,Title,ISBN\nbook-1,CSV atlas,9783161484100\n"
        json_data = b"ID,Title,ISBN\nbook-1,Atlas,9783161484100\n"
        stored = {}
        csv_entry, = import_plan(csv_data, mapping, "owner", source, stored.get)
        csv_group = edition_identity("owner", source, csv_entry)
        self.assertEqual(csv_entry.identity, "94f4965c-4996-5a18-b7c0-9f237b0edd9e")
        self.assertEqual(csv_group, ("afc9fcdd-27ed-5f87-939d-7f3c72223e44",
                                     "904f57dd-b661-5058-b145-172ce3641cb2"))
        stored[csv_entry.identity] = csv_entry.row.fingerprint()
        json_entry, = import_plan(json_data, mapping, "owner", source, stored.get, keyspace=OWNED_JSON_KEYSPACE)
        self.assertEqual(json_entry.state, "new")
        self.assertNotEqual(json_entry.identity, csv_entry.identity)
        json_group = edition_identity("owner", source, json_entry, keyspace=OWNED_JSON_KEYSPACE)
        self.assertTrue(set(csv_group).isdisjoint(json_group))
        stored[json_entry.identity] = json_entry.row.fingerprint()
        csv_replay, = import_plan(csv_data, mapping, "owner", source, stored.get)
        json_replay, = import_plan(json_data, mapping, "owner", source, stored.get, keyspace=OWNED_JSON_KEYSPACE)
        self.assertEqual((csv_replay.state, json_replay.state), ("already_imported", "already_imported"))
        self.assertEqual((csv_replay.identity, json_replay.identity), (csv_entry.identity, json_entry.identity))
