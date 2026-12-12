from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.companion_agent import status


class CompanionHeartbeatTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.control = self.root / ".simpleoffice-meta"
        self.control.mkdir()
        self.state = {"installed": True, "pid": 12345, "instance_token": "synthetic-instance"}
        self.heartbeat = {"pid": 12345, "instance_token": "synthetic-instance", "heartbeat_at": 1000}
        clock = patch("app.companion_agent.time.time", return_value=1000)
        clock.start()
        self.addCleanup(clock.stop)

    def write(self, state=None, heartbeat=None):
        for name, value in (("companion-agent.json", {**self.state, **(state or {})}),
                            ("companion-agent-heartbeat.json", {**self.heartbeat, **(heartbeat or {})})):
            (self.control / name).write_text(json.dumps(value), encoding="utf-8")

    def assert_offline(self):
        with patch("app.companion_agent._pid_alive") as probe:
            for check_process in (False, True):
                result = status(self.root, check_process=check_process)
                self.assertFalse(result["running"])
                self.assertEqual(0, result["pid"])
                self.assertEqual(0, result["heartbeat_at"])
            probe.assert_not_called()

    def test_valid_fresh_heartbeat_and_process_check(self):
        self.write(heartbeat={"heartbeat_at": 985})
        with patch("app.companion_agent._pid_alive", return_value=True) as probe:
            self.assertTrue(status(self.root, check_process=False)["running"])
            probe.assert_not_called()
            self.assertTrue(status(self.root)["running"])
            probe.assert_called_once_with(12345)
        with patch("app.companion_agent._pid_alive", return_value=False):
            self.assertFalse(status(self.root)["running"])

    def test_stale_future_or_wrong_instance(self):
        for heartbeat in ({"heartbeat_at": 984}, {"heartbeat_at": 1001}, {"instance_token": "other"}):
            with self.subTest(heartbeat=heartbeat):
                self.write(heartbeat=heartbeat)
                self.assert_offline()

    def test_invalid_pid_never_matches_or_probes(self):
        for pid in (True, 12345.9, "12345", 2**64, float("inf"), float("nan"), 0, -1):
            with self.subTest(pid=pid):
                self.write(state={"pid": pid}, heartbeat={"pid": pid})
                self.assert_offline()
        self.write(heartbeat={"pid": "12345"})
        self.assert_offline()

    def test_invalid_timestamp_never_matches_or_raises(self):
        for value in ("1000", 1000.9, True, float("inf"), float("nan"), None):
            with self.subTest(value=value):
                self.write(heartbeat={"heartbeat_at": value})
                self.assert_offline()

    def test_non_string_instance_token_does_not_match(self):
        self.write(state={"instance_token": 123}, heartbeat={"instance_token": "123"})
        self.assert_offline()


if __name__ == "__main__":
    unittest.main()
