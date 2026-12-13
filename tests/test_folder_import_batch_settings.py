"""Resumable folder metadata has a stable, actor-derived snapshot."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from app.document_store_core import CONTROL_DIR
from app.folder_import_batch_settings import FolderBatchSettings, bind_folder_batch_settings


class FolderImportBatchSettingsTests(unittest.TestCase):
    def test_concurrent_first_requests_converge_without_mixing_values(self):
        with TemporaryDirectory() as root:
            different = tuple(FolderBatchSettings((str(i),), f"state{i}") for i in range(8))
            with ThreadPoolExecutor(max_workers=8) as workers:
                actual = list(workers.map(lambda picked: bind_folder_batch_settings(root, "1" * 32, picked), different))
            self.assertIn(actual[0], different)
            self.assertEqual([actual[0]] * len(different), actual)
            self.assertEqual(actual[0], bind_folder_batch_settings(root, "1" * 32, different[-1]))
            self.assertEqual(different[-1], bind_folder_batch_settings(root, "2" * 32, different[-1]))

    def test_corrupt_state_is_not_silently_overwritten_and_bad_id_is_rejected(self):
        with TemporaryDirectory() as root:
            picked = FolderBatchSettings(("chosen",), "reviewed")
            with self.assertRaises(ValueError):
                bind_folder_batch_settings(root, "../other", picked)
            self.assertFalse((Path(root) / CONTROL_DIR).exists())
            actor_id = "1" * 32
            bind_folder_batch_settings(root, actor_id, picked)
            path = Path(root) / CONTROL_DIR / "folder-import-batch-settings" / f"{actor_id}.json"
            path.write_bytes(b"not-json")
            with self.assertRaises(ValueError):
                bind_folder_batch_settings(root, actor_id, picked)
            self.assertEqual(b"not-json", path.read_bytes())

    def test_ambiguous_snapshot_is_rejected_without_overwriting(self):
        with TemporaryDirectory() as root:
            picked = FolderBatchSettings(("chosen",), "reviewed")
            actor_id = "1" * 32
            bind_folder_batch_settings(root, actor_id, picked)
            path = Path(root) / CONTROL_DIR / "folder-import-batch-settings" / f"{actor_id}.json"
            for raw in (
                b'{"version":true,"tags":[],"state":"new"}',
                b'{"version":1.0,"tags":[],"state":"new"}',
                b'{"version":1,"tags":["first"],"tags":["second"],"state":"new"}',
                b'{"version":1,"tags":[],"state":"new","state":"other"}',
                b'{"version":1,"tags":["\\ud800"],"state":"new"}',
                b'{"version":1,"tags":[],"state":"\\ud800"}',
            ):
                with self.subTest(raw=raw):
                    path.write_bytes(raw)
                    with self.assertRaises(ValueError):
                        bind_folder_batch_settings(root, actor_id, picked)
                    self.assertEqual(raw, path.read_bytes())

    def test_deeply_nested_snapshot_uses_validation_error(self):
        with TemporaryDirectory() as root:
            picked = FolderBatchSettings((), "new")
            actor_id = "1" * 32
            bind_folder_batch_settings(root, actor_id, picked)
            path = Path(root) / CONTROL_DIR / "folder-import-batch-settings" / f"{actor_id}.json"
            raw = b'{"version":1,"tags":' + b'[' * 5000 + b'0' + b']' * 5000 + b',"state":"new"}'
            path.write_bytes(raw)
            with self.assertRaises(ValueError):
                bind_folder_batch_settings(root, actor_id, picked)
            self.assertEqual(raw, path.read_bytes())

    def test_oversized_snapshot_is_rejected_on_read_and_write(self):
        with TemporaryDirectory() as root:
            picked = FolderBatchSettings((), "new")
            actor_id = "1" * 32
            bind_folder_batch_settings(root, actor_id, picked)
            directory = Path(root) / CONTROL_DIR / "folder-import-batch-settings"
            path = directory / f"{actor_id}.json"
            raw = b'{"version":1,"tags":[],"state":"' + b'x' * (1024 * 1024) + b'"}'
            path.write_bytes(raw)
            with self.assertRaises(ValueError):
                bind_folder_batch_settings(root, actor_id, picked)
            self.assertEqual(raw, path.read_bytes())
            with self.assertRaises(ValueError):
                bind_folder_batch_settings(root, "2" * 32, FolderBatchSettings((), "x" * (1024 * 1024)))
            self.assertFalse((directory / f'{"2" * 32}.json').exists())

    def test_unicode_settings_round_trip(self):
        with TemporaryDirectory() as root:
            picked = FolderBatchSettings(("Gr\u00fc\u00dfe", "\U0001f4da"), "\u00dcberpr\u00fcft")
            actor_id = "1" * 32
            self.assertEqual(picked, bind_folder_batch_settings(root, actor_id, picked))
            self.assertEqual(picked, bind_folder_batch_settings(root, actor_id, FolderBatchSettings((), "new")))
