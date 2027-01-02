"""Private loopback config admission with real temporary filesystem objects."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app import agent_loopback_provider as provider, vision_config


class AgentLoopbackConfigFileTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "vision-service.json"
        patcher = patch.object(vision_config, "settings_path", return_value=self.path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.profile = {"provider": "compatible", "model": "Synthetic-Model"}
        self.settings = {**vision_config.DEFAULTS, "provider": "compatible",
                         "openai_model": "Synthetic-Model", "openai_endpoint": "http://127.0.0.1:12345/v1"}

    def choice(self):
        return provider.configured_loopback(self.profile, {})

    def write_config(self):
        self.path.write_text(json.dumps(self.settings), encoding="utf-8")

    def test_regular_config_and_replacement(self):
        self.write_config()
        first = self.choice()
        self.assertIsNotNone(first)
        self.assertEqual("http://127.0.0.1:12345/v1/chat/completions", first.target)
        replacement = self.path.with_suffix(".tmp")
        replacement.write_text(json.dumps(self.settings), encoding="utf-8")
        replacement.replace(self.path)
        second = self.choice()
        self.assertIsNotNone(second)
        self.assertNotEqual(first.revision, second.revision)

    def test_directory_and_missing_config(self):
        self.assertIsNone(self.choice())
        self.path.mkdir()
        self.assertIsNone(self.choice())

    @unittest.skipUnless(hasattr(os, "mkfifo") and hasattr(os, "O_NONBLOCK"), "POSIX FIFO required")
    def test_fifo_rejected_without_blocking_open(self):
        os.mkfifo(self.path)
        # Fail promptly even if a future regression reintroduces Path.open on a FIFO.
        with patch.object(Path, "open", side_effect=AssertionError("blocking config open")):
            self.assertIsNone(self.choice())
        self.path.unlink()
        self.write_config()
        self.assertIsNotNone(self.choice())

    @unittest.skipUnless(hasattr(os, "mkfifo") and hasattr(os, "O_NONBLOCK"), "POSIX FIFO required")
    def test_regular_path_replaced_by_fifo_during_open(self):
        self.write_config()
        original_open = os.open
        opened = []

        def replace_then_open(path, flags):
            self.assertEqual(self.path, Path(path))
            self.assertTrue(flags & os.O_NONBLOCK)
            self.path.unlink()
            os.mkfifo(self.path)
            fd = original_open(path, flags)
            opened.append(fd)
            return fd

        with patch.object(provider.os, "open", side_effect=replace_then_open):
            self.assertIsNone(self.choice())
        self.assertEqual(1, len(opened))
        with self.assertRaises(OSError):
            os.fstat(opened[0])
