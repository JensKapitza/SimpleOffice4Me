from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import companion_agent
from app.file_lock import exclusive_file_lock


class CompanionLifecycleLockTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.lock = self.root / ".simpleoffice-meta" / ".companion-agent.lock"
        companion_agent.install(self.root)

    def test_busy_operations_do_not_read_state_or_spawn_a_worker(self):
        with exclusive_file_lock(self.lock) as acquired:
            self.assertTrue(acquired)
            with patch.object(companion_agent, "_read_state", side_effect=AssertionError("state read")), patch.object(
                companion_agent.subprocess, "Popen", side_effect=AssertionError("worker spawn")
            ):
                for operation in (companion_agent.install, companion_agent.start, companion_agent.stop):
                    with self.subTest(operation=operation.__name__):
                        with self.assertRaisesRegex(RuntimeError, "Companion-Agent"):
                            operation(self.root)
        self.assertTrue(companion_agent.status(self.root)["installed"])

    def test_read_only_status_does_not_wait_for_lifecycle_lock(self):
        with exclusive_file_lock(self.lock):
            self.assertTrue(companion_agent.status(self.root)["installed"])

    def test_lock_released_after_exception(self):
        with patch.object(companion_agent, "_write_state", side_effect=OSError("synthetic failure")):
            with self.assertRaises(OSError):
                companion_agent.install(self.root)
        self.assertTrue(companion_agent.install(self.root)["installed"])
        self.assertFalse(companion_agent.stop(self.root)["running"])

    def test_independent_roots_are_not_blocked(self):
        with exclusive_file_lock(self.lock), tempfile.TemporaryDirectory() as other:
            self.assertTrue(companion_agent.install(other)["installed"])


if __name__ == "__main__":
    unittest.main()
