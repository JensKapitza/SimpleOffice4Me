"""Classify actual Electron startup diagnostics without launching a GUI."""
import importlib.util
import errno
import os
from unittest.mock import Mock, patch
import tempfile
import shutil
import subprocess
import unittest
from pathlib import Path


class LinuxStartupDiagnosisTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = Path(__file__).resolve().parents[1] / "desktop/ci/smoke-linux-quick-reveal.py"
        spec = importlib.util.spec_from_file_location("smoke_linux_quick_reveal", source)
        cls.smoke = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.smoke)

    def test_appimage_input_is_distinct_from_unpacked_input(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            artifact = root / "SimpleOffice4Me-Linux-x86_64.AppImage"
            artifact.write_bytes(b"synthetic fixture")
            artifact.chmod(0o700)
            binary = root / "simpleoffice4me"
            binary.write_bytes(b"synthetic fixture")
            binary.chmod(0o700)
            env = {}
            with self.assertRaises(RuntimeError):
                self.smoke.configure_packaged_input(artifact, env)
            with self.assertRaises(RuntimeError):
                self.smoke.configure_packaged_input(binary, env, appimage=True)
            self.assertEqual("appimage-extract-and-run", self.smoke.configure_packaged_input(artifact, env, appimage=True))
            self.assertEqual("1", env["APPIMAGE_EXTRACT_AND_RUN"])
            (root / "resources").mkdir()
            (root / "resources/app.asar").touch()
            self.assertEqual("linux-unpacked", self.smoke.configure_packaged_input(binary, {}))

    def test_exact_appimage_smoke_is_required_before_artifact_upload(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/desktop-build.yml").read_text()
        step = workflow.split("      - name: Start exact installable Linux AppImage", 1)[1]
        before_upload = step.split("      - name: Upload installable Linux AppImage", 1)[0]
        step = before_upload.split("\n      - name:", 1)[0]
        self.assertIn("if: matrix.artifact == 'linux'", step)
        check = 'sha256sum --check "$appimage.sha256"'
        smoke = 'smoke-linux-quick-reveal.py --appimage --ocr --piper "$appimage"'
        self.assertEqual(2, step.count(check))
        self.assertIn(smoke, step)
        self.assertLess(step.index(check), step.index(smoke))
        self.assertLess(step.index(smoke), step.rindex(check))
        self.assertNotIn("continue-on-error", step)
        for package in ("poppler-utils", "tesseract-ocr", "tesseract-ocr-eng", "tesseract-ocr-deu"):
            self.assertIn(package, workflow)
        harness = (Path(__file__).resolve().parents[1] / "desktop/ci/smoke-linux-quick-reveal.py").read_text()
        self.assertIn("simpleoffice_linux_appimage_ocr_tools_and_languages=pass", harness)
        self.assertIn("simpleoffice_linux_appimage_photo_ocr_search=pass", harness)
        self.assertIn("simpleoffice_linux_appimage_raster_ocr_search=pass", harness)
        self.assertIn("simpleoffice_linux_appimage_piper_first_start=pass", harness)
        self.assertIn("simpleoffice_linux_appimage_piper_german_wav=pass", harness)
        self.assertIn("simpleoffice_linux_appimage_piper_after_exit=pass", harness)
        self.assertIn("simpleoffice_linux_appimage_piper_name_collision=pass", harness)


    def test_exact_appimage_seed_sbom_is_required_before_artifact_upload(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/desktop-build.yml").read_text()
        smoke = workflow.index("      - name: Start exact installable Linux AppImage")
        inventory = workflow.index("      - name: Inventory the CPython seed from the exact tested AppImage")
        seed_upload = workflow.index("      - name: Upload exact tested Linux Piper seed SBOM")
        app_upload = workflow.index("      - name: Upload installable Linux AppImage")
        self.assertLess(smoke, inventory)
        self.assertLess(inventory, seed_upload)
        self.assertLess(seed_upload, app_upload)
        step = workflow[inventory:seed_upload]
        check = 'sha256sum --check "$appimage.sha256"'
        extract = '"$appimage" --appimage-extract'
        validation = 'validate --input-file "artifacts/desktop/linux-piper-seed.cdx.$kind"'
        self.assertIn("if: matrix.artifact == 'linux'", step)
        self.assertNotIn("continue-on-error", step)
        self.assertEqual(2, step.count(check))
        self.assertLess(step.index(check), step.index(extract))
        self.assertLess(step.index(extract), step.index(validation))
        self.assertLess(step.index(validation), step.rindex(check))
        self.assertIn('appimage="$(realpath artifacts/linux/SimpleOffice4Me-Linux-x86_64.AppImage)"', step)
        self.assertIn('for kind in json xml', step)
        self.assertIn('--input-version v1_6 --fail-on-errors', step)
        self.assertIn('--artifact "$appimage" --revision "$GITHUB_SHA"', step)
        upload = workflow[seed_upload:app_upload]
        self.assertIn("if-no-files-found: error", upload)
        self.assertIn("path: artifacts/desktop/linux-piper-seed.cdx.*", upload)


    @unittest.skipUnless(all(shutil.which(tool) for tool in ("pdftoppm", "pdftotext", "tesseract")),
                         "local OCR tools required for synthetic fixture")
    def test_raster_only_fixture_has_no_text_layer_and_is_recognizable(self):
        module_path = Path(__file__).resolve().parents[1] / "desktop/ci/linux_ocr_fixture.py"
        spec = importlib.util.spec_from_file_location("linux_ocr_fixture", module_path)
        fixture = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fixture)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            payload = fixture.raster_fixture(root)
            self.assertTrue(payload.startswith(b"%PDF-1.4"))
            self.assertEqual(payload, (root / "ocr-fixture.pdf").read_bytes())
            text = subprocess.run(["pdftotext", str(root / "ocr-fixture.pdf"), "-"],
                                  capture_output=True, check=True, timeout=15).stdout
            self.assertFalse(text.strip())
            recognized = subprocess.run(["tesseract", str(root / "ocr-fixture-pixels.pgm"), "stdout", "-l", "eng"],
                                        capture_output=True, check=True, timeout=15, text=True).stdout
            self.assertIn(fixture.OCR_WORD, recognized.upper())
            picture = root / "synthetic.png"
            picture.write_bytes(fixture.photo_fixture(root))
            recognized_photo = subprocess.run(
                ["tesseract", str(picture), "stdout", "-l", "eng"],
                capture_output=True, check=True, timeout=15, text=True,
            ).stdout
            self.assertIn(fixture.PHOTO_WORD, recognized_photo.upper())
            self.assertNotIn(fixture.OCR_WORD, recognized_photo.upper())
            self.assertNotIn(fixture.PHOTO_WORD, recognized.upper())

    def test_session_owner_cleans_only_after_private_bus_exits(self):
        workspace = Mock()
        workspace.name = "/synthetic/private-profile"
        events = []
        def run(command, *, check):
            self.assertTrue(check)
            self.assertEqual(command[0:2], ["dbus-run-session", "--"])
            self.assertIn("--session-root", command)
            self.assertIn(workspace.name, command)
            self.assertIn("--appimage", command)
            self.assertIn("--ocr", command)
            self.assertIn("--piper", command)
            events.append("bus-exited")
            raise subprocess.CalledProcessError(7, command)
        workspace.cleanup.side_effect = lambda: events.append("cleanup")
        with patch.object(self.smoke.tempfile, "TemporaryDirectory", return_value=workspace), patch.object(
            self.smoke.subprocess, "run", side_effect=run
        ):
            with self.assertRaises(subprocess.CalledProcessError):
                self.smoke.run_isolated_session(Path("/synthetic/SimpleOffice4Me-Linux-x86_64.AppImage"), appimage=True, ocr=True, piper=True)
        self.assertEqual(events, ["bus-exited", "cleanup"])

    def test_cleanup_retries_only_bounded_directory_not_empty(self):
        workspace = Mock()
        workspace.cleanup.side_effect = [OSError(errno.ENOTEMPTY, "late isolated write"), None]
        with patch.object(self.smoke.time, "sleep") as pause:
            self.smoke.cleanup_workspace(workspace)
            self.assertEqual(workspace.cleanup.call_count, 2)
            pause.assert_called_once()
        workspace.cleanup.reset_mock()
        workspace.cleanup.side_effect = OSError(errno.EACCES, "permission denied")
        with self.assertRaises(OSError):
            self.smoke.cleanup_workspace(workspace)
        self.assertEqual(workspace.cleanup.call_count, 1)
        workspace.cleanup.reset_mock()
        workspace.cleanup.side_effect = OSError(errno.ENOTEMPTY, "persistent write")
        with patch.object(self.smoke.time, "sleep"), self.assertRaises(OSError):
            self.smoke.cleanup_workspace(workspace)
        self.assertEqual(workspace.cleanup.call_count, 5)

    @unittest.skipUnless(os.getenv("SIMPLEOFFICE_TEST_REAL_DBUS") == "1" and shutil.which("dbus-run-session"),
                         "run explicitly in the isolated Linux Desktop CI session")
    def test_real_private_bus_child_and_workspace_cleanup(self):
        outer = tempfile.TemporaryDirectory()
        self.addCleanup(outer.cleanup)
        root = Path(outer.name)
        child = root / "synthetic_child.py"
        child.write_text(
            "import os, pathlib, sys\n"
            "assert os.environ.get('DBUS_SESSION_BUS_ADDRESS')\n"
            "root = pathlib.Path(sys.argv[sys.argv.index('--session-root') + 1])\n"
            "(root / 'synthetic-private-state').write_text('ok')\n"
            "pathlib.Path(sys.argv[-1]).write_text(str(root))\n",
            encoding="utf-8",
        )
        receipt = root / "receipt.txt"
        with patch.object(self.smoke, "__file__", str(child)):
            self.smoke.run_isolated_session(receipt)
        workspace_path = Path(receipt.read_text(encoding="utf-8"))
        self.assertTrue(workspace_path.name.startswith("simpleoffice-native-reveal-"))
        self.assertFalse(workspace_path.exists())

    def test_bus_lifetime_is_owned_by_smoke_wrapper_not_workflow(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/desktop-build.yml").read_text()
        calls = [line.strip() for line in workflow.splitlines() if "smoke-linux-quick-reveal.py" in line]
        self.assertEqual(len([line for line in calls if line.startswith("xvfb-run -a python ")]), 2)
        self.assertFalse(any("dbus-run-session -- xvfb-run" in line for line in calls))
        self.assertIn("SIMPLEOFFICE_TEST_REAL_DBUS=1 python", workflow)
        self.assertIn("result.testsRun != 1 or result.skipped", workflow)

    def test_startup_error_variants_keep_failure_classification(self):
        cases = (
            ("Python backend start failed", "backend-start"),
            ("Python-Backend antwortet nicht", "backend-start"),
            ("Python-Backend wurde nicht innerhalb des Startlimits bereit.", "backend-start"),
            ("Python-Backend wurde nicht innerhalb des Startlimits bereit. Letzte HTTP-Antwort: 404.", "backend-start"),
            ("No usable sandbox", "runner-sandbox"),
            ("error while loading shared libraries: libfoo.so.1", "shared-library:libfoo.so.1"),
            ("Traceback (most recent call last)", "backend-traceback"),
            ("Missing X server", "runner-display"),
            ("Unrelated diagnostic", "unclassified"),
        )
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "electron.log"
            for message, expected in cases:
                with self.subTest(message=message):
                    log.write_text(message, encoding="utf-8")
                    self.assertEqual(self.smoke.startup_failure_kind(log), expected)


if __name__ == "__main__":
    unittest.main()
