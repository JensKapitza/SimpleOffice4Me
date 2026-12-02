"""Run the local operator flow against a real temporary station store."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from camera_config_store import CameraConfigStore
from import_camera_plan import main


class TerminalBuffer(io.StringIO):
    def isatty(self):
        return True


class ImportCameraPlanTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.plan = self.root / "plan.json"
        self.plan.write_text(json.dumps({
            "schema": 1, "type": "onvif-camera-setup", "station_id": "door",
            "camera": {"name": "Eingang", "address": "192.168.10.11", "https_port": 8090},
        }), encoding="utf-8")
        self.args = ["door", str(self.root), str(self.plan)]

    def run_operator(self, key="", *, apply=False, interactive=True):
        buffer_type = TerminalBuffer if interactive else io.StringIO
        out, err = buffer_type(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), patch("sys.stdin", buffer_type(key)), \
                patch("socket.socket.connect", side_effect=AssertionError("operator flow must stay offline")):
            code = main(self.args + (["--uebernehmen"] if apply else []))
        return code, out.getvalue(), err.getvalue()

    def test_preview_cancel_and_confirm(self):
        code, output, _ = self.run_operator()
        self.assertEqual(0, code)
        self.assertIn("Bisher: keine Kamera", output)
        self.assertIn("Eingang (192.168.10.11, HTTPS-Port 8090)", output)
        self.assertIsNone(CameraConfigStore(self.root, "door").current())
        self.assertEqual(2, self.run_operator("falsche-station\n", apply=True)[0])
        self.assertEqual(2, self.run_operator("door\n", apply=True, interactive=False)[0])
        self.assertIsNone(CameraConfigStore(self.root, "door").current())
        self.assertEqual(0, self.run_operator("door\n", apply=True)[0])
        self.assertEqual("Eingang", CameraConfigStore(self.root, "door").current().name)

    def test_wrong_station_and_invalid_file_do_not_change_settings(self):
        self.args[0] = "other"
        self.assertEqual(1, self.run_operator("other\n", apply=True)[0])
        self.args[0] = "door"
        self.plan.write_bytes(b"x" * 4097)
        self.assertEqual(1, self.run_operator("door\n", apply=True)[0])
        self.assertFalse((self.root / "camera-config.sqlite3").exists())
