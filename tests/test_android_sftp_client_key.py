"""Concurrency regression for the shared Android SFTP client key."""
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app import android_sftp_import as importer


class AndroidSftpClientKeyTests(unittest.TestCase):
    def test_concurrent_first_use_waits_for_complete_key(self):
        partial = threading.Event()
        release = threading.Event()
        second_started = threading.Event()
        second_initialize = threading.Event()

        def initialize(path):
            if path.exists():
                second_initialize.set()
                return
            path.write_bytes(b"partial")
            partial.set()
            if not release.wait(5):
                raise TimeoutError("test did not release first key writer")
            path.write_bytes(b"complete")

        def read_key(path):
            data = Path(path).read_bytes()
            if data != b"complete":
                raise ValueError("incomplete private key")
            return data

        def second_call(root):
            second_started.set()
            return importer._key(root)

        library = SimpleNamespace(PKey=SimpleNamespace(from_path=read_key))
        with tempfile.TemporaryDirectory() as root, \
                patch.object(importer.sftp_setup, "initialize", side_effect=initialize), \
                patch.object(importer.sftp_setup, "dependency", return_value=library), \
                ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(importer._key, root)
            try:
                self.assertTrue(partial.wait(5))
                second = pool.submit(second_call, root)
                self.assertTrue(second_started.wait(5))
                self.assertFalse(second_initialize.wait(.5), "second request reached a partial key")
            finally:
                release.set()
            self.assertEqual(first.result(timeout=5), b"complete")
            self.assertEqual(second.result(timeout=5), b"complete")
            self.assertTrue(second_initialize.is_set())

    def test_initialization_failure_releases_lock_for_retry(self):
        library = SimpleNamespace(PKey=SimpleNamespace(from_path=lambda path: Path(path).read_bytes()))
        with tempfile.TemporaryDirectory() as root, \
                patch.object(importer.sftp_setup, "initialize", side_effect=OSError("failed write")), \
                patch.object(importer.sftp_setup, "dependency", return_value=library):
            with self.assertRaises(OSError):
                importer._key(root)
        with tempfile.TemporaryDirectory() as root, \
                patch.object(importer.sftp_setup, "initialize", side_effect=lambda path: path.write_bytes(b"key")), \
                patch.object(importer.sftp_setup, "dependency", return_value=library):
            self.assertEqual(importer._key(root), b"key")
