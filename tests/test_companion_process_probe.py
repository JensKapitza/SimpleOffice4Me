from __future__ import annotations

import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from app import companion_agent as agent


class CompanionProcessProbeTests(unittest.TestCase):
    def windows_probe(self, stdout, returncode=0):
        completed = subprocess.CompletedProcess([], returncode, stdout, "")
        with patch.object(agent.os, "name", "nt"), patch.object(agent.subprocess, "run", return_value=completed) as run:
            result = agent._pid_alive(123)
        self.assertIn("CSV", run.call_args.args[0])
        return result

    def test_windows_pid_is_the_exact_csv_field(self):
        self.assertTrue(self.windows_probe('"python, worker.exe","123","Console","1","12,345 K"\r\n'))
        for stdout in ('"python123.exe","9123","Console","1","123 K"\r\n',
                       '"python.exe","1234","Console","1","123 K"\r\n',
                       'INFO: No tasks are running which match the specified criteria.\r\n'):
            with self.subTest(stdout=stdout):
                self.assertFalse(self.windows_probe(stdout))

    def test_failed_windows_query_is_not_a_negative_process_result(self):
        for failure in (OSError("synthetic private detail"), subprocess.TimeoutExpired("private detail", 5),
                        UnicodeError("private detail")):
            with self.subTest(failure=type(failure)), patch.object(agent.os, "name", "nt"), patch.object(
                agent.subprocess, "run", side_effect=failure
            ):
                with self.assertRaises(RuntimeError) as raised:
                    agent._pid_alive(123)
                self.assertNotIn("private detail", str(raised.exception))
        with self.assertRaises(RuntimeError):
            self.windows_probe('"python.exe","123","Console","1","123 K"', returncode=1)

    @unittest.skipIf(os.name == "nt", "POSIX process probe")
    def test_posix_process_presence_and_permission_denial(self):
        self.assertTrue(agent._pid_alive(os.getpid()))
        with patch.object(agent.os, "kill", side_effect=PermissionError):
            self.assertTrue(agent._pid_alive(123))
        with patch.object(agent.os, "kill", side_effect=ProcessLookupError):
            self.assertFalse(agent._pid_alive(123))
        with patch.object(agent.os, "kill", side_effect=OSError("private detail")):
            with self.assertRaises(RuntimeError) as raised:
                agent._pid_alive(123)
            self.assertNotIn("private detail", str(raised.exception))

    def test_unavailable_probe_does_not_spawn_or_clear_existing_instance(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            agent.install(root)
            state = {"version": agent.STATE_VERSION, "installed": True, "pid": 123,
                     "instance_token": "synthetic", "stop_pending": False}
            agent._write_state(root, state)
            agent._write_json(agent._heartbeat_path(root), {"pid": 123, "instance_token": "synthetic",
                                                            "heartbeat_at": int(time.time())})
            with patch.object(agent, "_pid_alive", side_effect=RuntimeError("probe unavailable")), patch.object(
                agent.subprocess, "Popen"
            ) as spawn:
                for operation in (agent.start, agent.stop):
                    with self.subTest(operation=operation.__name__), self.assertRaises(RuntimeError):
                        operation(root)
                spawn.assert_not_called()
            self.assertEqual(agent._read_state(root), state)
            self.assertFalse(agent._stop_path(root).exists())
            self.assertTrue(agent.status(root, check_process=False)["running"])


if __name__ == "__main__":
    unittest.main()
