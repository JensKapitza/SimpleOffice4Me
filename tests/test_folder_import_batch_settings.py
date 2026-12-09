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
