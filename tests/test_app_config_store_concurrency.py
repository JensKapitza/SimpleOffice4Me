"""Concurrent config writes must not lose settings or resurrect removed secrets."""
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from app import app_config_store as store
from app import file_lock
from app.file_lock import exclusive_file_lock


class AppConfigStoreConcurrencyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "app-config.json"
        patcher = patch.object(store, "settings_path", return_value=self.path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.lock_path = self.path.with_name(self.path.name + ".lock")

    def _overlap(self, first, second):
        loaded = threading.Event()
        release = threading.Event()
        original_load = store._load

        def pause_first_load():
            snapshot = original_load()
            if not loaded.is_set():
                loaded.set()
                if not release.wait(10):
                    raise RuntimeError("Timed out waiting to release first writer")
            return snapshot

        with patch.object(store, "_load", side_effect=pause_first_load):
            with ThreadPoolExecutor(max_workers=2) as pool:
                first_task = pool.submit(first)
                try:
                    self.assertTrue(loaded.wait(10))
                    # Observe the actual OS lock, not a mock. If the old code
                    # has no lock, deliberately finish the second write first
                    # to reproduce a stale-snapshot overwrite deterministically.
                    with exclusive_file_lock(self.lock_path, blocking=False) as acquired:
                        unlocked = acquired
                    second_task = pool.submit(second)
                    if unlocked:
                        second_task.result(timeout=10)
                finally:
                    release.set()
                first_task.result(timeout=10)
                second_task.result(timeout=10)
        return unlocked

    def test_parallel_puts_keep_both_sections(self):
        unlocked = self._overlap(
            lambda: store.put("federation", {"label": "new"}),
            lambda: store.put("vision", {"timeout": 30}),
        )
        self.assertEqual("new", store.get("federation", "label"))
        self.assertEqual(30, store.get("vision", "timeout"))
        self.assertFalse(unlocked)

    def test_parallel_discard_does_not_resurrect_secret(self):
        store.put("federation", {"token_enc": "fixture", "directory_token_enc": "other"})
        unlocked = self._overlap(
            lambda: store.put("federation", {"label": "new"}),
            lambda: store.discard_secret("federation", "token"),
        )
        self.assertFalse(store.secret_configured("federation", "token"))
        self.assertEqual("other", store.get("federation", "directory_token_enc"))
        self.assertEqual("new", store.get("federation", "label"))
        self.assertFalse(unlocked)

    def test_parallel_clear_marker_is_not_overwritten(self):
        store.put("federation", {"token_enc": "fixture", "directory_token_enc": "other"})
        unlocked = self._overlap(
            lambda: store.put("federation", {"label": "new"}),
            lambda: store.put("federation", {"token_enc": ""}),
        )
        self.assertFalse(store.secret_configured("federation", "token"))
        self.assertEqual("other", store.get("federation", "directory_token_enc"))
        self.assertEqual("new", store.get("federation", "label"))
        self.assertFalse(unlocked)

    def test_discard_preserves_parallel_update(self):
        store.put("federation", {"token_enc": "fixture"})
        unlocked = self._overlap(
            lambda: store.discard_secret("federation", "token"),
            lambda: store.put("vision", {"timeout": 30}),
        )
        self.assertFalse(store.secret_configured("federation", "token"))
        self.assertEqual(30, store.get("vision", "timeout"))
        self.assertFalse(unlocked)

    def test_sidecar_is_locked_across_processes_until_write_finishes(self):
        script = (
            "import runpy, sys; from pathlib import Path\n"
            "lock = runpy.run_path(sys.argv[1])['exclusive_file_lock']\n"
            "with lock(Path(sys.argv[2]), blocking=False) as acquired:\n"
            "    print(int(acquired))\n"
        )
        observed = []
        original_dump = store._dump

        def probe_lock():
            result = subprocess.run(
                [sys.executable, "-c", script, str(file_lock.__file__), str(self.lock_path)],
                check=True, capture_output=True, text=True, timeout=15,
            )
            return result.stdout.strip()

        def check_and_dump(data):
            observed.append(probe_lock())
            original_dump(data)

        with patch.object(store, "_dump", side_effect=check_and_dump):
            store.put("vision", {"timeout": 30})
        self.assertEqual(["0"], observed)
        self.assertEqual("1", probe_lock())

    def test_failed_write_releases_lock_without_changing_configuration(self):
        store.put("vision", {"timeout": 30})
        before = self.path.read_bytes()
        with patch.object(store, "_atomic_write", side_effect=OSError("synthetic failure")):
            with self.assertRaises(OSError):
                store.put("vision", {"timeout": 60})
            with self.assertRaises(OSError):
                store.put("federation", {"label": "new"})
        self.assertEqual(before, self.path.read_bytes())
        with exclusive_file_lock(self.lock_path, blocking=False) as acquired:
            self.assertTrue(acquired)
        self.assertEqual({"timeout": 60}, store.put("vision", {"timeout": 60}))


if __name__ == "__main__":
    unittest.main()
