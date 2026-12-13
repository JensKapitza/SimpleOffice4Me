"""Persistent server-side folder path conflicts and exact resumable replays."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from app.document_store_core import CONTROL_DIR
from app.folder_import_batch_paths import FolderBatchPathConflict, reserve_folder_batch_paths


class FolderImportBatchPathTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.import_id = "a" * 32

    def reserve(self, paths, *, identity="", import_id=None):
        reserve_folder_batch_paths(self.root, import_id or self.import_id,
                                   paths, [identity] * len(paths))

    def test_conflicts_across_batches_in_both_orders(self):
        pairs = [("root/Straße.txt", "root/STRASSE.txt"),
                 ("root/Reports/a.txt", "root/reports/b.txt"),
                 ("root/a", "root/a/b.txt"),
                 ("root/ﬃ/a.txt", "root/FFI/b.txt")]
        for index, (first, second) in enumerate(pairs):
            for reverse in (False, True):
                a, b = (second, first) if reverse else (first, second)
                import_id = f"{index * 2 + int(reverse):032x}"
                self.reserve([a], import_id=import_id)
                with self.subTest(first=a, second=b), self.assertRaises(FolderBatchPathConflict):
                    self.reserve([b], import_id=import_id)
                self.reserve([a], import_id=import_id)

    def test_exact_replay_normalized_separators_and_new_import_are_allowed(self):
        self.reserve(["Root/Reports/a.txt"], identity="1" * 64)
        self.reserve(["Root\\Reports\\a.txt", "Root/Reports/b.txt"], identity="1" * 64)
        self.reserve(["Root/other/a.txt"], identity="1" * 64)
        self.reserve(["Root/reports/a.txt"], identity="2" * 64, import_id="b" * 32)
        with self.assertRaises(FolderBatchPathConflict):
            self.reserve(["Root/Reports/c.txt"], identity="2" * 64)
        with self.assertRaises(FolderBatchPathConflict):
            self.reserve(["Root/Reports/c.txt"])
        self.reserve(["Root/Reports/c.txt"], identity="1" * 64)

    def test_conflicting_batch_rolls_back_all_new_reservations(self):
        self.reserve(["root/a.txt"])
        with self.assertRaises(FolderBatchPathConflict):
            self.reserve(["root/new.txt", "root/A.txt"])
        self.reserve(["root/NEW.txt"])

    def test_concurrent_conflicting_batches_cannot_both_reserve(self):
        def attempt(path):
            try:
                self.reserve([path])
                return True
            except FolderBatchPathConflict:
                return False

        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(attempt, ["root/Reports/a.txt", "root/reports/b.txt"]))
        self.assertEqual(1, sum(results))

    def test_corrupt_database_fails_closed_and_invalid_id_does_not_create_control(self):
        with self.assertRaises(ValueError):
            self.reserve(["root/a.txt"], import_id="../other")
        self.assertFalse((self.root / CONTROL_DIR).exists())
        directory = self.root / CONTROL_DIR / "folder-import-batch-settings"
        directory.mkdir(parents=True)
        database = directory / f"{self.import_id}.paths.sqlite3"
        database.write_bytes(b"not a database")
        with self.assertRaises(OSError):
            self.reserve(["root/a.txt"])
        self.assertEqual(b"not a database", database.read_bytes())
