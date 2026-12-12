import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from app.library.catalog_export import owned_book_catalog
from app.library.catalog_json_preview import add_catalog_json_copies, preview_catalog_json
from app.library.migration_csv import CsvMigrationError
from app.library.migration_service import commit_import
from app.object_store import ObjectStore


class JsonConfirmServiceTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.objects = ObjectStore(self.root)
        for location in ("Regal A", "Regal B"):
            self.objects.create({"name": "Atlas", "type": "book", "location": location,
                                 "fields": {"isbn": "9783161484100"}}, "source-owner")
        self.catalog = owned_book_catalog(self.root, "source-owner")

    def add(self, actor="target"):
        return add_catalog_json_copies(self.root, json.dumps(self.catalog).encode(), actor, actor, "umzug")

    def test_import_adds_only_new_private_copies_and_is_repeatable(self):
        self.assertEqual(self.add(), {"created": 2})
        new = list(self.objects.iter_owned_inventory("target"))
        self.assertEqual({row["location"] for row in new}, {"Regal A", "Regal B"})
        self.assertEqual({row["identifier"] for row in new}, {"9783161484100"})
        self.assertFalse(any(row.get("share_inventory") for row in new))
        self.assertEqual(self.add(), {"already_imported": 2})
        self.assertEqual(new, list(self.objects.iter_owned_inventory("target")))
        counts, _ = preview_catalog_json(self.root, json.dumps(self.catalog).encode(), "target", "target", "umzug")
        self.assertEqual(counts, {"already_imported": 2})

    def test_description_roundtrip_preserves_text_and_replay(self):
        description = "Erste Zeile\nZweite Zeile: <Buch> & Text"
        self.objects.create({"name": "Beschreibung", "type": "book", "description": description,
                             "fields": {"internal_note": "not exported"}}, "source-owner")
        self.catalog = owned_book_catalog(self.root, "source-owner")
        self.assertEqual(self.catalog["version"], 3)
        book = next(row for row in self.catalog["books"] if row["title"] == "Beschreibung")
        self.assertEqual(book["description"], description)
        self.assertNotIn("internal_note", json.dumps(self.catalog))
        self.assertEqual(self.add(), {"created": 3})
        restored = next(row for row in self.objects.iter_owned_inventory("target")
                        if row["name"] == "Beschreibung")
        self.assertEqual(restored["description"], description)
        self.assertEqual(self.add(), {"already_imported": 3})

    def test_page_count_roundtrip_preserves_text_and_conflict(self):
        self.objects.create({"name": "Page count", "type": "book",
                             "fields": {"page_count": "245", "pages": "22-40"}}, "source-owner")
        self.catalog = owned_book_catalog(self.root, "source-owner")
        book = next(row for row in self.catalog["books"] if row["title"] == "Page count")
        self.assertEqual(book["metadata"], {"page_count": "245"})
        self.assertEqual(self.add(), {"created": 3})
        before = list(self.objects.iter_owned_inventory("target"))
        restored = next(row for row in before if row["name"] == "Page count")
        self.assertEqual(restored["fields"]["page_count"], "245")
        self.assertEqual(self.add(), {"already_imported": 3})
        book["metadata"]["page_count"] = "246"
        with self.assertRaisesRegex(CsvMigrationError, "confirm_valid_only"):
            self.add()
        self.assertEqual(before, list(self.objects.iter_owned_inventory("target")))

    def test_version_one_replay_without_description_keeps_identity(self):
        self.catalog["version"] = 1
        self.assertEqual(self.add(), {"created": 2})
        before = list(self.objects.iter_owned_inventory("target"))
        self.catalog["version"] = 2
        self.assertEqual(self.add(), {"already_imported": 2})
        self.assertEqual(before, list(self.objects.iter_owned_inventory("target")))

    def test_description_added_to_v1_source_requires_review_without_overwrite(self):
        self.catalog["version"] = 1
        self.assertEqual(self.add(), {"created": 2})
        before = list(self.objects.iter_owned_inventory("target"))
        self.catalog["version"] = 2
        self.catalog["books"][0]["description"] = "Nachträglich ergänzt"
        counts, _ = preview_catalog_json(
            self.root, json.dumps(self.catalog).encode(), "target", "target", "umzug")
        self.assertEqual(counts, {"changed_source_record": 1, "already_imported": 1})
        with self.assertRaisesRegex(CsvMigrationError, "confirm_valid_only"):
            self.add()
        self.assertEqual(before, list(self.objects.iter_owned_inventory("target")))

    def test_csv_source_label_cannot_alias_json_source(self):
        source = "own-json.v1." + hashlib.sha256(b"umzug").hexdigest()[:48]
        key = self.catalog["books"][0]["source_id"]
        csv = f"ID,Title,ISBN\n{key},CSV Atlas,9783161484100\n".encode()
        mapping = {"copy_key": "ID", "title": "Title", "isbn": "ISBN"}
        self.assertEqual(commit_import(self.root, csv, mapping, "target", "target", source), {"created": 1})
        original, = self.objects.iter_owned_inventory("target")
        self.assertEqual(self.add(), {"created": 2})
        copies = list(self.objects.iter_owned_inventory("target"))
        self.assertEqual(len(copies), 3)
        self.assertIn(original, copies)
        for book in copies:
            if book != original:
                for field in ("library_work_id", "library_edition_id", "library_copy_id"):
                    self.assertNotEqual(book["fields"][field], original["fields"][field])
        self.assertEqual(self.add(), {"already_imported": 2})
        self.assertEqual(commit_import(self.root, csv, mapping, "target", "target", source),
                         {"already_imported": 1})

    def test_same_catalog_does_not_duplicate_existing_own_copies(self):
        self.assertEqual(self.add("source-owner"), {"already_in_own_catalog": 2})
        self.assertEqual(self.catalog, owned_book_catalog(self.root, "source-owner"))

    def test_one_conflicting_row_blocks_all_creation(self):
        self.catalog["books"].append(dict(self.catalog["books"][0], title="Different title"))
        with self.assertRaisesRegex(CsvMigrationError, "confirm_valid_only"):
            self.add()
        self.assertFalse(list(self.objects.iter_owned_inventory("target")))

    def test_changed_source_cannot_overwrite_earlier_copy(self):
        self.add()
        before = list(self.objects.iter_owned_inventory("target"))
        self.catalog["books"][0]["title"] = "Titel nachträglich geändert"
        with self.assertRaisesRegex(CsvMigrationError, "confirm_valid_only"):
            self.add()
        self.assertEqual(before, list(self.objects.iter_owned_inventory("target")))

    def test_equal_count_but_different_copy_needs_fresh_preview(self):
        from app.library.catalog_json_preview import plan_fingerprint

        content = json.dumps(self.catalog).encode()
        owner = "source-owner"
        paths = {book["location"]: self.objects.directory / f'{book["source_id"]}.json'
                 for book in self.catalog["books"]}
        first = paths["Regal A"]
        saved = first.read_bytes()
        first.unlink()
        pending = []
        counts, _ = preview_catalog_json(self.root, content, owner, owner, "umzug", pending=pending)
        self.assertEqual(counts, {"new": 1, "already_in_own_catalog": 1})
        first.write_bytes(saved)
        paths["Regal B"].unlink()
        with self.assertRaisesRegex(CsvMigrationError, "preview_changed"):
            add_catalog_json_copies(self.root, content, owner, owner, "umzug", approved_plan=plan_fingerprint(pending))
        self.assertEqual({row["location"] for row in self.objects.iter_owned_inventory(owner)}, {"Regal A"})
