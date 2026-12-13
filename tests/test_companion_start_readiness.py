from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from app import companion_agent as agent


class CompanionStartReadinessTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        agent.install(self.root)
        self.child = Mock(pid=12345)
        self.child.poll.return_value = None
        self.clock = Mock()
        self.clock.monotonic.return_value = 0.0
        self.clock.sleep.side_effect = self.reach_deadline
        self.offline = {"installed": True, "running": False, "pid": 0}
        self.ready = {"installed": True, "running": True, "pid": self.child.pid}

    def reach_deadline(self, _seconds):
        # Simulate the scheduler resuming us at the deadline, after the last
        # unsuccessful poll but with the worker now ready.
        self.clock.monotonic.return_value = 3.0

    def start_with(self, statuses):
        with patch.object(agent.subprocess, "Popen", return_value=self.child), patch.object(
            agent, "status", side_effect=statuses
        ), patch.object(agent, "time", self.clock):
            return agent.start(self.root)

    def assert_state_cleared(self):
        state = agent._read_state(self.root)
        self.assertTrue(state["installed"])
        self.assertEqual(state["pid"], 0)
        self.assertEqual(state["instance_token"], "")

    def test_ready_on_final_probe_is_not_killed(self):
        result = self.start_with([self.offline, self.offline, self.ready])
        self.assertEqual(result, self.ready)
        self.child.terminate.assert_not_called()
        self.assertEqual(agent._read_state(self.root)["pid"], self.child.pid)
        self.clock.sleep.assert_called_once_with(0.1)

    def test_running_without_heartbeat_reports_timeout_and_reaps(self):
        with self.assertRaisesRegex(RuntimeError, "kein best.*Heartbeat"):
            self.start_with([self.offline, self.offline, self.offline])
        self.child.terminate.assert_called_once_with()
        self.child.wait.assert_called_once_with(timeout=2)
        self.assert_state_cleared()

    def test_early_exit_reports_only_exit_code(self):
        self.child.poll.return_value = 7
        with self.assertRaisesRegex(RuntimeError, "Exit-Code 7") as raised:
            self.start_with([self.offline])
        self.assertNotIn("--token", str(raised.exception))
        self.child.terminate.assert_not_called()
        self.clock.sleep.assert_not_called()
        self.assert_state_cleared()

    def test_exit_during_ready_probe_is_not_reported_as_success(self):
        self.child.poll.side_effect = [None, 9, 9, 9]
        with self.assertRaisesRegex(RuntimeError, "Exit-Code 9"):
            self.start_with([self.offline, self.ready])
        self.child.terminate.assert_not_called()
        self.assert_state_cleared()


if __name__ == "__main__":
    unittest.main()
