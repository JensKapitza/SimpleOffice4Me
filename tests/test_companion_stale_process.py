from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from app import companion_agent as agent


class CompanionStaleProcessTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        agent.install(self.root)
        self.state = {"installed": True, "pid": os.getpid(), "instance_token": "synthetic", "stop_pending": False}
        agent._write_state(self.root, self.state)

    def test_live_pid_with_unconfirmed_heartbeat_blocks_mutations(self):
        for heartbeat in (None, {"pid": os.getpid(), "instance_token": "synthetic", "heartbeat_at": 0},
                          {"pid": os.getpid(), "instance_token": "other", "heartbeat_at": int(time.time())}):
            with self.subTest(heartbeat=heartbeat):
                path = agent._heartbeat_path(self.root)
                if heartbeat is None:
                    path.unlink(missing_ok=True)
                else:
                    agent._write_json(path, heartbeat)
                before = path.read_bytes() if path.exists() else None
                self.assertFalse(agent.status(self.root)["running"])
                with patch.object(agent.subprocess, "Popen", side_effect=AssertionError("unexpected spawn")):
                    for operation in (agent.start, agent.stop):
                        with self.subTest(operation=operation.__name__), self.assertRaises(agent.CompanionProcessProbeError):
                            operation(self.root)
                        self.assertEqual(agent._read_state(self.root), self.state)
                        self.assertFalse(agent._stop_path(self.root).exists())
                        self.assertEqual(path.read_bytes() if path.exists() else None, before)

    def test_absent_pid_allows_stale_state_cleanup(self):
        with patch.object(agent, "_pid_alive", return_value=False) as probe:
            self.assertFalse(agent.stop(self.root)["running"])
        probe.assert_called_once_with(os.getpid())
        self.assertEqual(agent._read_state(self.root)["pid"], 0)

    def test_probe_failure_preserves_state_without_spawn(self):
        with patch.object(agent, "_pid_alive", side_effect=agent.CompanionProcessProbeError("unavailable")), patch.object(
            agent.subprocess, "Popen", side_effect=AssertionError("unexpected spawn")
        ):
            for operation in (agent.start, agent.stop):
                with self.subTest(operation=operation.__name__), self.assertRaises(agent.CompanionProcessProbeError):
                    operation(self.root)
                self.assertEqual(agent._read_state(self.root), self.state)

    def test_fresh_live_worker_start_is_idempotent(self):
        agent._write_json(agent._heartbeat_path(self.root), {"pid": os.getpid(), "instance_token": "synthetic",
                                                            "heartbeat_at": int(time.time())})
        with patch.object(agent.subprocess, "Popen", side_effect=AssertionError("unexpected spawn")):
            self.assertTrue(agent.start(self.root)["running"])
        self.assertEqual(agent._read_state(self.root), self.state)


if __name__ == "__main__":
    unittest.main()
