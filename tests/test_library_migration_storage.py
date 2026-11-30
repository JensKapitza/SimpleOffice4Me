"""The generic library migration writes real catalog objects, never a second catalog."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch

from app.library.migration_csv import MAX_DATA_ROWS, CsvMigrationError
from app.library.migration_service import commit_import, preview_import
from app.object_store import ObjectStore, atomic_json_write
from tests.test_library_migration_csv import BOOKS, MAPPING


class LibraryMigrationStorageTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.objects = ObjectStore(self.root)

    def test_preview_writes_nothing_even_before_store_initialization(self):
        report, rows = preview_import(self.root, BOOKS, MAPPING, "owner", "7", "collection")
        self.assertEqual(3, report["new"])
        self.assertEqual([], list(self.root.iterdir()))
        self.assertEqual(3, len(rows))
        # A legacy unnumbered item must not get a sequence from preview.
        self.objects.directory.mkdir(parents=True)
        old = self.objects.directory / "legacy.json"
        old.write_text('{"object_id": "legacy", "name": "Ein altes Buch"}', encoding="utf-8")
        before = old.read_bytes()
        preview_import(self.root, BOOKS, MAPPING, "owner", "7", "collection")
        self.assertEqual(before, old.read_bytes())
        self.assertFalse(self.objects.sequence_path.exists())

    def test_row_limit_rejects_preview_and_commit_before_creating_catalog_objects(self):
        content = ("Title\n" + "".join(f"Book {index}\n" for index in range(MAX_DATA_ROWS + 1))).encode()
        mapping = {"title": "Title"}
        for action in (preview_import, commit_import):
            with self.subTest(action=action.__name__), self.assertRaisesRegex(CsvMigrationError, "too_many_rows"):
                action(self.root, content, mapping, "owner", "7", "collection")
            self.assertEqual([], list(self.objects.iter_owned_inventory("owner")))

    def test_same_isbn_is_two_copies_and_replay_keeps_manual_changes(self):
        report = commit_import(self.root, BOOKS, MAPPING, "owner", "7", "collection")
        self.assertEqual(3, report["created"])
        entries = list(self.objects.iter_owned_inventory("owner"))
        self.assertEqual(3, len(entries))
        self.assertEqual({1, 2, 3}, {entry["sequence_id"] for entry in entries})
        first, second = sorted((row for row in entries if row["identifier"]), key=lambda row: row["location"])
        self.assertEqual(first["fields"]["library_edition_id"], second["fields"]["library_edition_id"])
        self.assertNotEqual(first["fields"]["library_copy_id"], second["fields"]["library_copy_id"])
        self.assertEqual(("Kinderzimmer", "Wohnzimmer"), (first["location"], second["location"]))
        self.assertEqual(("R-01", "R-07"),
                         (first["fields"]["library_location_code"], second["fields"]["library_location_code"]))
        self.assertEqual("Unser Atlas", first["fields"]["handwritten_title"])
        self.assertNotIn("library_import_fingerprint", first)
        self.assertTrue(all(not row["share_inventory"] for row in entries))
        self.objects.update(first["object_id"], {**first, "name": "Später korrigiert"}, "owner")
        report = commit_import(self.root, BOOKS, MAPPING, "owner", "7", "collection")
        self.assertEqual(3, report["already_imported"])
        self.assertEqual(0, report["created"])
        self.assertEqual("Später korrigiert", self.objects.object(first["object_id"])["name"])
        self.assertEqual(4, self.objects.create({"name": "Nächster Eintrag", "type": "book"}, "owner")["sequence_id"])

    def test_changed_input_does_not_overwrite_and_requires_valid_only_confirmation(self):
        commit_import(self.root, BOOKS, MAPPING, "owner", "7", "collection")
        changed = BOOKS.replace(b"Kinderzimmer", b"Flur") + b"fixture-04,Neu,,,,\n"
        self.assertRaisesRegex(CsvMigrationError, "confirm_valid_only", commit_import,
                               self.root, changed, MAPPING, "owner", "7", "collection")
        self.assertEqual(3, len(list(self.objects.iter_owned_inventory("owner"))))
        report = commit_import(self.root, changed, MAPPING, "owner", "7", "collection", valid_only=True)
        self.assertEqual(1, report["created"])
        self.assertEqual(1, report["changed_source_record"])
        self.assertFalse(any(item["location"] == "Flur" for item in self.objects.iter_owned_inventory("owner")))

    def test_other_owner_does_not_match_or_overwrite_existing_objects(self):
        commit_import(self.root, BOOKS, MAPPING, "owner", "7", "collection")
        report, _ = preview_import(self.root, BOOKS, MAPPING, "other", "8", "collection")
        self.assertEqual(3, report["new"])
        self.assertEqual(3, commit_import(self.root, BOOKS, MAPPING, "other", "8", "collection")["created"])
        a = {row["object_id"] for row in self.objects.iter_owned_inventory("owner")}
        b = {row["object_id"] for row in self.objects.iter_owned_inventory("other")}
        self.assertEqual((3, 3, set()), (len(a), len(b), a & b))

    def test_concurrent_confirmation_only_creates_one_set(self):
        simultaneous = Barrier(2)
        def work():
            simultaneous.wait(timeout=5)
            return commit_import(self.root, BOOKS, MAPPING, "owner", "7", "collection")
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(work) for _ in range(2)]
            outcomes = [job.result(timeout=10) for job in jobs]
        self.assertEqual([0, 3], sorted(outcome["created"] for outcome in outcomes))
        self.assertEqual([0, 3], sorted(outcome["already_imported"] for outcome in outcomes))
        self.assertEqual(3, json.loads(self.objects.sequence_path.read_text(encoding="utf-8"))["last"])

    def test_retry_after_partial_io_failure_does_not_duplicate_saved_books(self):
        saved = 0
        def can_write(path, item):
            nonlocal saved
            if item.get("library_import_fingerprint"):
                saved += 1
                if saved == 2:
                    raise OSError("synthetic write interruption")
            return atomic_json_write(path, item)
        with patch("app.object_store.atomic_json_write", side_effect=can_write), self.assertRaises(OSError):
            commit_import(self.root, BOOKS, MAPPING, "owner", "7", "collection")
        self.assertEqual(1, len(list(self.objects.iter_owned_inventory("owner"))))
        outcome = commit_import(self.root, BOOKS, MAPPING, "owner", "7", "collection")
        self.assertEqual((2, 1), (outcome["created"], outcome["already_imported"]))
        ids = {item["sequence_id"] for item in self.objects.iter_owned_inventory("owner")}
        self.assertEqual(3, len(ids))

    def test_same_unkeyed_rows_are_distinct_and_stay_replayable(self):
        unkeyed = b"Title\nTestatlas\nTestatlas\n"
        mapping = {"title": "Title"}
        first = commit_import(self.root, unkeyed, mapping, "owner", "7", "collection")
        replay = commit_import(self.root, unkeyed, mapping, "owner", "7", "collection")
        self.assertEqual((2, 2), (first["created"], replay["already_imported"]))
        entries = list(self.objects.iter_owned_inventory("owner"))
        self.assertEqual(2, len({entry["fields"]["library_edition_id"] for entry in entries}))
