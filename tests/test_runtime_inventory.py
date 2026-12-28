import os
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from bs4 import BeautifulSoup

from app import app, optional_local_setup as optional
from tests.http_api_fixture import PublicHttpTestCase
from app.runtime_inventory import _tool_version, clear_runtime_inventory, runtime_inventory


class RuntimeInventoryTest(unittest.TestCase):
    def tearDown(self):
        clear_runtime_inventory()

    def test_version_probe_is_allowlisted_bounded_and_secret_free(self):
        completed = subprocess.CompletedProcess(["/usr/bin/gs", "--version"], 0, stdout="10.05.1\n", stderr="")
        with app.app_context(), patch("app.runtime_inventory.shutil.which", return_value="/usr/bin/gs"), patch(
            "app.runtime_inventory.subprocess.run", return_value=completed,
        ) as run, patch.dict(os.environ, {"SECRET_TOKEN": "must-not-leak"}, clear=False):
            result = _tool_version("Ghostscript", "Ghostscript", ("gs", "--version"))
        self.assertEqual("available", result["status"])
        self.assertEqual("10.05.1", result["version"])
        arguments, options = run.call_args
        self.assertEqual(("/usr/bin/gs", "--version"), arguments[0])
        self.assertFalse(options["check"])
        self.assertEqual(4, options["timeout"])
        self.assertNotIn("SECRET_TOKEN", options["env"])

    def test_failed_version_probe_is_error_not_version_text(self):
        for code, stdout, stderr in (
            (1, "Version 7.0", "Library unavailable: /private/test-path"),
            (127, "", "error while loading shared libraries"),
            (-9, "Version 7.0", ""),
        ):
            with self.subTest(code=code), patch("app.runtime_inventory.shutil.which", return_value="/usr/bin/gs"), patch(
                "app.runtime_inventory.subprocess.run",
                return_value=subprocess.CompletedProcess(["gs", "--version"], code, stdout, stderr),
            ):
                result = _tool_version("Ghostscript", "Ghostscript", ("gs", "--version"))
                self.assertEqual("error", result["status"])
                self.assertEqual("", result["version"])
                self.assertEqual("gs", result["command"])
        # Several valid version commands report their version on stderr.
        with patch("app.runtime_inventory.shutil.which", return_value="/usr/bin/java"), patch(
            "app.runtime_inventory.subprocess.run",
            return_value=subprocess.CompletedProcess(["java", "-version"], 0, "", "OpenJDK 21.0\n"),
        ):
            result = _tool_version("Java", "Java", ("java", "-version"))
            self.assertEqual("available", result["status"])
            self.assertEqual("OpenJDK 21.0", result["version"])

    def test_ffmpeg_tools_are_separate_and_apk_needs_no_ffplay(self):
        from app.runtime_inventory import EXTERNAL_TOOLS

        commands = {entry[2] for entry in EXTERNAL_TOOLS}
        self.assertTrue({("ffmpeg", "-version"), ("ffprobe", "-version"), ("ffplay", "-version")} <= commands)
        with patch.dict(os.environ, {"SIMPLEOFFICE_ANDROID": "1"}), patch(
            "app.runtime_inventory.resolve_command"
        ) as resolve, patch("app.runtime_inventory.subprocess.run") as run:
            result = _tool_version("FFplay", "FFplay", ("ffplay", "-version"))
        self.assertEqual("not_required", result["status"])
        self.assertEqual("", result["version"])
        resolve.assert_not_called()
        run.assert_not_called()

    def test_inventory_lists_registered_modules_and_missing_tools(self):
        clear_runtime_inventory()
        with app.app_context(), patch("app.runtime_inventory.shutil.which", return_value=None), \
                patch("app.component_runtime.shutil.which", return_value=None):
            inventory = runtime_inventory()
        names = {row["name"] for row in inventory["modules"]}
        self.assertIn("documents", names)
        self.assertIn("admin", names)
        self.assertTrue(all(tool["status"] == "missing" for tool in inventory["tools"]))
        self.assertEqual("SimpleOffice4Me", inventory["system"]["application"])


class RuntimeInventoryComponentHTTPTest(PublicHttpTestCase):
    def test_inventory_upload_availability_is_current_not_shared_cached(self):
        clear_runtime_inventory()
        self.addCleanup(clear_runtime_inventory)
        with patch.dict(app.config, UPLOAD_LIMIT_MIB=0, UPLOAD_STAGING_AVAILABLE=True), patch(
            "app.runtime_inventory.shutil.which", return_value=None
        ), patch("app.component_runtime.shutil.which", return_value=None), patch(
            "app.documents_routes_staged_upload.document_staging_available", side_effect=[True, False, False]
        ) as available, patch(
            "app.documents_routes_folder_staged_upload.folder_staging_available", side_effect=[False, True, True]
        ) as folder_available:
            with self.client.session_transaction() as state:
                state["simpleoffice_language"] = "de"
            first = self.client.get("/admin/inventory")
            second = self.client.get("/admin/inventory")
            with self.client.session_transaction() as state:
                state["simpleoffice_language"] = "en"
            english = self.client.get("/admin/inventory")
        self.assertEqual(200, first.status_code)
        self.assertEqual(200, second.status_code)
        self.assertIn("V1-Einzeldatei: ressourcenbasiert", first.get_data(as_text=True))
        self.assertNotIn("V1-Einzeldatei: ressourcenbasiert", second.get_data(as_text=True))
        self.assertIn("Fortsetzbarer Einzeldateipfad derzeit nicht verfügbar", second.get_data(as_text=True))
        self.assertEqual(3, available.call_count)
        self.assertIn("Fortsetzbarer Browser-Ordnerpfad derzeit nicht verfügbar", first.get_data(as_text=True))
        self.assertIn("V1-Browser-Ordner: große Dateien ressourcenbasiert", second.get_data(as_text=True))
        self.assertIn("Native Android-SAF hängt von der installierten App-Bridge", second.get_data(as_text=True))
        self.assertEqual(3, folder_available.call_count)
        self.assertEqual(200, english.status_code)
        self.assertIn("V1 browser folder: large files storage-based", english.get_data(as_text=True))
        self.assertIn("Native Android SAF depends on the installed app bridge", english.get_data(as_text=True))
        self.assertIn("Resumable single-file path currently unavailable", english.get_data(as_text=True))

    def test_ffmpeg_component_reports_each_detection_without_running_or_installing(self):
        member = app.test_client()
        self._register(self.client, "component-probe-viewer")
        self._login(member, "component-probe-viewer")
        for client, language, apk, detected, expected in (
            (self.client, "de", False, {"ffmpeg", "ffplay"}, ("detected", "missing", "detected")),
            (member, "en", False, {"ffmpeg", "ffprobe", "ffplay"}, ("detected", "detected", "detected")),
            (self.client, "de", True, {"ffmpeg", "ffprobe"}, ("detected", "detected", "not_required")),
        ):
            with client.session_transaction() as state:
                state["simpleoffice_language"] = language
            with self.subTest(language=language, apk=apk), patch.dict(os.environ, {"SIMPLEOFFICE_ANDROID": "1" if apk else "0"}), patch.object(
                optional, "resolve_command", side_effect=lambda name, *_: "/synthetic/" + name if name in detected else None,
            ), patch.object(optional._WORKERS, "submit") as submit, patch(
                "app.optional_ocr_runtime.host_available", return_value=False
            ), patch.object(optional, "hand_override", return_value=""):
                response = client.get("/setup/optional")
                self.assertEqual(200, response.status_code)
                self.assertIn("no-store", response.headers["Cache-Control"])
                card = BeautifulSoup(response.data, "html.parser").select_one("#ffmpeg-runtime")
                self.assertIsNotNone(card)
                indicators = [card.select_one(f'[data-ffmpeg-tool="{name}"]') for name in ("ffmpeg", "ffprobe", "ffplay")]
                self.assertTrue(all(indicators))
                self.assertEqual(expected, tuple(item["data-detection"] for item in indicators))
                self.assertIn("nicht funktionsgeprüft" if language == "de" else "not function-tested",
                              card.get_text(" ", strip=True))
                self.assertNotIn("/synthetic/", str(card))
                self.assertNotIn("System-Piper gefunden", card.get_text(" ", strip=True))
                self.assertNotIn("System Piper found", card.get_text(" ", strip=True))
                if client is member or apk:
                    self.assertIsNone(card.select_one("form"))
                self.assertFalse(optional._job_file(Path(app.config["DOCUMENT_ROOT"])).exists())
                submit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
