import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from app.library.catalog_export import owned_book_catalog
from app.library.catalog_json_preview import add_catalog_json_copies, preview_catalog_json
from app.library.migration_csv import CsvMigrationError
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
