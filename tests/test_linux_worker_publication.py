"""The worker CLI must not replace a report with an already invalid sample."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

from simpleoffice_linux_worker_readiness import main, publish_worker_readiness


@unittest.skipUnless(os.name == "posix", "Linux worker POSIX fixture")
class LinuxWorkerPublicationTest(unittest.TestCase):
    def test_cli_preserves_previous_report_if_sample_expires_before_publication(self):
        dump = json.dump
        for after_write in (119, 120, 99):
            with self.subTest(after_write=after_write), tempfile.TemporaryDirectory() as work:
                target = Path(work) / "worker.json"
                publish_worker_readiness(target, now=98)
                original = target.read_bytes()
                inode = target.stat().st_ino
                clock = 100

                def write_and_advance(*args, **kwargs):
                    nonlocal clock
                    result = dump(*args, **kwargs)
                    clock = after_write
                    return result

                with patch("sys.argv", ["worker", "--output", str(target)]), patch(
                    "simpleoffice_linux_worker_readiness.time.time", side_effect=lambda: clock,
                ), patch("simpleoffice_linux_worker_readiness.json.dump", side_effect=write_and_advance):
                    if after_write == 119:
                        main()
                        self.assertEqual(100, json.loads(target.read_bytes())["checked_at"])
                        self.assertNotEqual(inode, target.stat().st_ino)
                    else:
                        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as failure:
                            main()
                        self.assertEqual(1, failure.exception.code)
                        self.assertEqual(original, target.read_bytes())
                        self.assertEqual(inode, target.stat().st_ino)
                self.assertEqual([target], list(Path(work).iterdir()))
