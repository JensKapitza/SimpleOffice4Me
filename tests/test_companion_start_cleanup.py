from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from app import companion_agent


class CompanionStartCleanupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        companion_agent.install(self.root)
        self.children = []
        real_popen = subprocess.Popen

        def capture(*args, **kwargs):
            child = real_popen(*args, **kwargs)
            if "tools.background_worker" in args[0]:
                self.children.append(child)
                self.addCleanup(self.reap, child)
            return child

        capture_patch = patch.object(companion_agent.subprocess, "Popen", side_effect=capture)
        capture_patch.start()
        self.addCleanup(capture_patch.stop)

    @staticmethod
    def reap(child):
        if child.poll() is None:
            child.kill()
        child.wait(timeout=5)

    def test_timeout_reaps_the_worker_and_clears_its_state(self):
        with patch.object(companion_agent, "status", return_value={"installed": True, "running": False}):
            with self.assertRaises(RuntimeError):
                companion_agent.start(self.root)
        self.assertEqual(len(self.children), 1)
        self.assertIsNotNone(self.children[0].poll())
        state = companion_agent._read_state(self.root)
        self.assertTrue(state["installed"])
        self.assertEqual(state["pid"], 0)
        self.assertEqual(state["instance_token"], "")
        self.assertFalse(companion_agent.status(self.root)["running"])

    def test_state_write_failure_reaps_worker_and_keeps_installation(self):
        with patch.object(companion_agent, "_write_state", side_effect=OSError("synthetic write failure")):
            with self.assertRaisesRegex(OSError, "synthetic write failure"):
                companion_agent.start(self.root)
        self.assertEqual(len(self.children), 1)
        self.assertIsNotNone(self.children[0].poll())
        self.assertTrue(companion_agent.status(self.root)["installed"])
        self.assertFalse(companion_agent.status(self.root)["running"])

    def test_successful_start_preserves_worker(self):
        result = companion_agent.start(self.root)
        self.assertEqual(len(self.children), 1)
        self.assertTrue(result["running"])
        self.assertEqual(result["pid"], self.children[0].pid)
        self.assertIsNone(self.children[0].poll())

    def test_successful_start_preserves_worker_with_leading_dash_in_token(self):
        with patch.object(companion_agent.secrets, "token_urlsafe", return_value="-fixture_token"):
            self.test_successful_start_preserves_worker()

    def test_failure_does_not_clear_another_instance_state(self):
        replacement = {"installed": True, "pid": 67890, "instance_token": "replacement"}

        def fail_probe(*args, **kwargs):
            if not self.children:
                return {"installed": True, "running": False}
            companion_agent._write_state(self.root, replacement)
            raise OSError("synthetic probe failure")

        with patch.object(companion_agent, "status", side_effect=fail_probe):
            with self.assertRaisesRegex(OSError, "synthetic probe failure"):
                companion_agent.start(self.root)
        self.assertIsNotNone(self.children[0].poll())
        self.assertEqual(companion_agent._read_state(self.root), replacement)

    def test_termination_escalates_to_kill_on_timeout(self):
        child = Mock()
        child.poll.return_value = None
        child.wait.side_effect = [subprocess.TimeoutExpired("synthetic worker", 2), 0]
        companion_agent._terminate_failed_start(child)
        child.terminate.assert_called_once_with()
        child.kill.assert_called_once_with()
        self.assertEqual(child.wait.call_count, 2)

    def test_failed_kill_wait_does_not_expose_command_line(self):
        child = Mock()
        child.poll.return_value = None
        child.wait.side_effect = subprocess.TimeoutExpired("synthetic private instance token", 2)
        with self.assertRaisesRegex(RuntimeError, "Companion-Agent konnte nicht beendet werden") as raised:
            companion_agent._terminate_failed_start(child)
        self.assertNotIn("synthetic private instance token", str(raised.exception))
        self.assertTrue(raised.exception.__suppress_context__)


if __name__ == "__main__":
    unittest.main()
