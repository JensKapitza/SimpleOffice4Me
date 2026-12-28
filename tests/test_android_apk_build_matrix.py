import os
import shutil
import subprocess
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from xml.etree import ElementTree


class AndroidApkBuildMatrixTest(unittest.TestCase):
    def test_audio_and_pdf_workers_stay_private_in_the_same_apk(self):
        manifest = ElementTree.parse("android/apk/app/src/main/AndroidManifest.xml")
        android = "{http://schemas.android.com/apk/res/android}"
        boundaries = {
            ".AndroidBroadcastReceiveService": ("foregroundServiceType", "mediaPlayback"),
            ".AndroidPdfOcrRenderService": ("isolatedProcess", "true"),
        }
        services = manifest.findall("application/service")
        for name, (boundary, value) in boundaries.items():
            with self.subTest(service=name):
                entries = [svc for svc in services if svc.get(android + "name") == name]
                self.assertEqual(len(entries), 1)
                self.assertEqual(entries[0].get(android + "exported"), "false")
                self.assertEqual(entries[0].get(android + boundary), value)

    def test_gradle_exposes_only_the_verified_arm64_runtime_profile(self):
        text = Path("android/apk/app/build.gradle").read_text(encoding="utf-8")
        self.assertIn("'arm64-v8a': '3.14'", text)
        self.assertNotIn("'armeabi-v7a': '3.11'", text)
        self.assertIn("SIMPLEOFFICE_ANDROID_ABI", text)
        self.assertIn("SIMPLEOFFICE_ANDROID_PYTHON", text)
        self.assertIn("abiFilters androidAbi", text)
        self.assertIn("version = pythonRuntimeVersion", text)

    def test_android_apk_uses_audited_pdf_and_no_selector_engine(self):
        gradle = Path("android/apk/app/build.gradle").read_text(encoding="utf-8")
        self.assertIn("install 'pypdf==7.4.2'", gradle)
        self.assertNotIn("soupsieve", gradle)
        self.assertNotIn("beautifulsoup4", gradle)

    def test_apk_version_comes_from_project_metadata(self):
        gradle = Path("android/apk/app/build.gradle").read_text(encoding="utf-8")
        project = Path("pyproject.toml").read_text(encoding="utf-8")
        self.assertRegex(
            project,
            r'(?ms)^\[project\].*?^version\s*=\s*["\x27]\d+\.\d+\.\d+["\x27]',
        )
        self.assertIn("file('../../../pyproject.toml')", gradle)
        self.assertIn("versionCode appVersionCode", gradle)
        self.assertIn("versionName appVersionName", gradle)
        self.assertIn("SIMPLEOFFICE_BUILD_DATE", gradle)
        self.assertIn("SIMPLEOFFICE_BUILD_SEQUENCE", gradle)
        self.assertIn("daysSinceEpoch * 10000L + buildSequence", gradle)
        self.assertIn("calculatedVersionCode > 2_100_000_000L", gradle)
        self.assertIn("def appVersionName = \"${versionMajor}.${buildDate}.${buildSequence}\"", gradle)
        self.assertIn("include 'pyproject.toml'", gradle)
        self.assertNotIn("versionName '1.0.7'", gradle)
        self.assertNotIn("versionCode 8", gradle)

    def test_date_based_android_codes_increase_across_builds_and_days(self):
        from datetime import date

        epoch = date(2020, 1, 1)

        def code(day, sequence):
            return (date.fromisoformat(day) - epoch).days * 10000 + sequence

        self.assertLess(2_000_000, code("2026-10-21", 1))
        self.assertLess(code("2026-10-21", 1), code("2026-10-21", 2))
        self.assertLess(code("2026-10-21", 9999), code("2026-10-22", 1))
        self.assertLess(code("2026-10-22", 1), 2_100_000_000)

    def test_ci_publishes_only_verified_arm64_apk(self):
        text = Path(".github/workflows/android-apk-build.yml").read_text(encoding="utf-8")
        self.assertIn("abi: arm64-v8a", text)
        self.assertIn("python: '3.14'", text)
        self.assertNotIn("abi: armeabi-v7a", text)
        self.assertNotIn("ARM32", text)
        self.assertIn("simpleoffice4me-android-installable", text)
        self.assertIn("page-size: '16'", text)
        self.assertIn("workflow_dispatch:", text)
        self.assertIn("pull_request:", text)
        self.assertIn("push:", text)
        self.assertIn("- main", text)
        self.assertIn("\'android/apk/**\'", text)
        self.assertIn("\'.github/workflows/android-apk-build.yml\'", text)
        self.assertIn("\'tests/test_android_apk_build_matrix.py\'", text)
        self.assertIn("\'tests/test_android_native_integration.py\'", text)
        self.assertIn("assets/simpleoffice/pyproject.toml", text)
        self.assertIn("Verify APK package date version and Android versionCode", text)
        self.assertIn("versionCode=\'$EXPECTED_CODE\'", text)
        self.assertIn("SIMPLEOFFICE_BUILD_SEQUENCE=${{ github.run_number }}", text)
        self.assertIn("date -u +%Y%m%d", text)
        self.assertIn("VERSIONED_OUTPUT", text)
        self.assertIn("SIMPLEOFFICE_BUILD_DATE", text)
        self.assertIn("SIMPLEOFFICE_BUILD_SEQUENCE", text)

    def test_main_pushes_supersede_only_their_own_apk_build_queue(self):
        directory = Path(".github/workflows")
        workflow = (directory / "android-apk-build.yml").read_text(encoding="utf-8")
        group, cancel = workflow.split("\nconcurrency:\n", 1)[1].split("\n\n", 1)[0].splitlines()
        self.assertEqual(
            group,
            "  group: ${{ github.workflow }}-${{ github.event_name }}-"
            "${{ github.event.pull_request.number || "
            "(github.event_name == 'workflow_dispatch' && github.run_id) || github.ref }}",
        )
        self.assertEqual(
            cancel,
            "  cancel-in-progress: ${{ github.event_name == 'pull_request' || "
            "(github.event_name == 'push' && github.ref == 'refs/heads/main') }}",
        )
        release = (directory / "android-apk-release.yml").read_text(encoding="utf-8")
        self.assertIn("  cancel-in-progress: false", release)

    def test_inventory_only_prs_rebuild_the_android_webview_assets(self):
        workflow = Path(".github/workflows/android-apk-build.yml").read_text(encoding="utf-8")
        pr_filters = workflow.split("  pull_request:\n", 1)[1].split("  push:\n", 1)[0]
        for pattern in ("app/inventory.py", "static/js/inventory*.js", "templates/inventory/**"):
            self.assertIn(f"      - '{pattern}'", pr_filters)
        for path in ("static/js/inventory_nfc.js", "templates/inventory/index.html"):
            self.assertIn(f"grep -F 'assets/simpleoffice/{path}' /tmp/apk-files.txt", workflow)
            self.assertTrue(Path(path).is_file())

    @unittest.skipUnless(shutil.which("git") and shutil.which("bash"), "needs git and bash")
    def test_shared_device_source_changes_run_native_provider_acceptance(self):
        from fnmatch import fnmatchcase
        from textwrap import dedent

        workflow = Path(".github/workflows/android-apk-build.yml").read_text(encoding="utf-8")
        pr_filters = workflow.split("  pull_request:\n", 1)[1].split("  push:\n", 1)[0]
        patterns = [line.strip()[3:-1] for line in pr_filters.splitlines() if line.strip().startswith("- '")]
        shell = workflow.split("id: contacts-acceptance\n", 1)[1].split("      - name:", 1)[0]
        gate = dedent(shell.split("        run: |\n", 1)[1])
        paths = {
            "app/android_device_sources.py": True,
            "app/android_managed_snapshot.py": True,
            "app/android_sync_baseline.py": True,
            "app/android_sync_contact_update.py": True,
            "app/android_sync_calendar_import.py": True,
            "templates/android/device_sources.html": True,
            "static/js/android_managed_calendar_selection.js": True,
            "app/android_image_ocr.py": False,
        }
        with TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "github-output"

            def git(*args):
                subprocess.run(
                    ["git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=CI fixture",
                     "-c", "user.email=ci@example.invalid", "-c", "commit.gpgsign=false", *args],
                    cwd=root, check=True, capture_output=True, timeout=10,
                )

            git("init", "-q")
            git("commit", "-q", "--allow-empty", "-m", "base")
            for path, should_run in paths.items():
                with self.subTest(path=path):
                    if should_run:
                        self.assertTrue(any(fnmatchcase(path, pattern) for pattern in patterns))
                    fixture = root / path
                    fixture.parent.mkdir(parents=True, exist_ok=True)
                    fixture.write_text("synthetic\n", encoding="utf-8")
                    git("add", "--", path)
                    git("commit", "-q", "-m", path)
                    output.write_text("", encoding="utf-8")
                    subprocess.run(
                        ["bash", "-c", 'export GITHUB_OUTPUT="$1"\n' + gate, "provider-gate", str(output)],
                        cwd=root, check=True, capture_output=True, timeout=10,
                    )
                    self.assertEqual(output.read_text(encoding="utf-8"), "needed=true\n" if should_run else "")

    @unittest.skipUnless(shutil.which("git") and shutil.which("bash"), "needs git and bash")
    def test_native_pdf_changes_select_required_emulator_acceptance(self):
        from fnmatch import fnmatchcase
        from textwrap import dedent

        workflow = Path(".github/workflows/android-apk-build.yml").read_text(encoding="utf-8")
        pr_filters = workflow.split("  pull_request:\n", 1)[1].split("  push:\n", 1)[0]
        patterns = [line.strip()[3:-1] for line in pr_filters.splitlines() if line.strip().startswith("- '")]
        step = workflow.split("id: nfc-fallback\n", 1)[1].split("\n      -", 1)[0]
        gate = dedent(step.split("        run: |\n", 1)[1])
        java = "android/apk/app/src/main/java/de/simpleoffice4me/android/"
        cases = {
            java + "AndroidPdfRenderer.java": {"pdf-reader=true", "pdf-ocr=true", "needed=true"},
            java + "PdfRasterGeometry.java": {"pdf-reader=true", "pdf-ocr=true", "needed=true"},
            java + "PdfOcrRaster.java": {"pdf-ocr=true", "needed=true"},
            java + "AndroidContentInsets.java": {"content-insets=true", "needed=true"},
            "tools/android_nfc_fallback_acceptance.py": {"content-insets=true", "pdf-reader=true", "folder-picker=true", "staged-file-picker=true", "staged-folder-picker=true", "needed=true"},
            "tools/run_android_nfc_fallback_acceptance.sh": {"content-insets=true", "pdf-ocr=true", "folder-picker=true", "staged-file-picker=true", "staged-folder-picker=true", "needed=true"},
            "tools/android_staged_file_picker_acceptance.py": {"staged-file-picker=true", "staged-folder-picker=true", "needed=true"},
            "tools/android_staged_picker_diagnostics.py": {"staged-file-picker=true", "needed=true"},
            "tests/test_android_staged_file_picker_acceptance.py": {"staged-file-picker=true", "needed=true"},
            "app/documents_routes_staged_upload.py": {"staged-file-picker=true", "needed=true"},
            "app/upload_document_finalize.py": {"staged-file-picker=true", "staged-folder-picker=true", "needed=true"},
            "app/upload_document_publish.py": {"staged-file-picker=true", "staged-folder-picker=true", "needed=true"},
            "app/upload_staging.py": {"staged-file-picker=true", "staged-folder-picker=true", "needed=true"},
            "app/upload_staging_runtime.py": {"staged-file-picker=true", "staged-folder-picker=true", "needed=true"},
            "static/js/document_staged_upload_ui.js": {"staged-file-picker=true", "needed=true"},
            "static/js/staged_upload_client.js": {"staged-file-picker=true", "needed=true"},
            "static/js/stream_sha256.js": {"staged-file-picker=true", "staged-folder-picker=true", "needed=true"},
            "templates/documents/_staged_upload.html": {"staged-file-picker=true", "needed=true"},
            java + "AndroidFolderImportTask.java": {"folder-picker=true", "staged-folder-picker=true", "needed=true"},
            java + "FolderStagedTransfer.java": {"staged-folder-picker=true"},
            java + "AndroidFolderStageApi.java": {"staged-folder-picker=true"},
            "tools/android_staged_folder_picker_acceptance.py": {"staged-folder-picker=true"},
            "tests/test_android_staged_folder_picker_acceptance.py": {"staged-folder-picker=true"},
            "tests/test_android_folder_stage_contract.py": {"staged-folder-picker=true"},
            "tools/android_folder_picker_acceptance.py": {"folder-picker=true", "staged-folder-picker=true", "needed=true"},
            "app/documents_routes_folder_staged_upload.py": {"staged-folder-picker=true"},
            "app/folder_import_staged_plan.py": {"staged-folder-picker=true"},
            "app/folder_import_batch_settings.py": {"staged-folder-picker=true"},
            "app/folder_import_batch_paths.py": {"staged-folder-picker=true"},
            "app/documents_routes_upload.py": {"folder-picker=true", "staged-folder-picker=true", "needed=true"},
            "templates/documents/index.html": {"folder-picker=true", "staged-folder-picker=true", "needed=true"},
            "static/js/document_reader.js": {"pdf-reader=true", "needed=true"},
            "docs/unrelated.md": set(),
        }
        with TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "github-output"

            def git(*args):
                subprocess.run(
                    ["git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=CI fixture",
                     "-c", "user.email=ci@example.invalid", "-c", "commit.gpgsign=false", *args],
                    cwd=root, check=True, capture_output=True, timeout=10,
                )

            git("init", "-q")
            git("commit", "-q", "--allow-empty", "-m", "base")
            for path, expected in cases.items():
                with self.subTest(path=path):
                    if {"staged-file-picker=true", "staged-folder-picker=true"} & expected:
                        self.assertTrue(any(fnmatchcase(path, pattern) for pattern in patterns), path)
                    fixture = root / path
                    fixture.parent.mkdir(parents=True, exist_ok=True)
                    fixture.write_text("synthetic\n", encoding="utf-8")
                    git("add", "--", path)
                    git("commit", "-q", "-m", path)
                    output.write_text("", encoding="utf-8")
                    subprocess.run(
                        ["bash", "-c", gate], env={**os.environ, "GITHUB_OUTPUT": str(output)},
                        cwd=root, check=True, capture_output=True, timeout=10,
                    )
                    self.assertEqual(expected, set(output.read_text(encoding="utf-8").splitlines()))

    def test_edge_to_edge_android_content_has_single_root_insets_handler(self):
        base = Path("android/apk/app/src/main/java/de/simpleoffice4me/android")
        helper = (base / "AndroidContentInsets.java").read_text(encoding="utf-8")
        self.assertIn("Build.VERSION.SDK_INT < 35", helper)
        self.assertIn("WindowInsets.Type.systemBars()", helper)
        self.assertIn("WindowInsets.Type.displayCutout()", helper)
        self.assertIn("WindowInsets.Type.ime()", helper)
        self.assertIn("bottomPadding(bars.bottom, keyboard.bottom)", helper)
        for activity in ("MainActivity.java", "BootstrapActivity.java"):
            with self.subTest(activity=activity):
                source = (base / activity).read_text(encoding="utf-8")
                self.assertEqual(1, source.count("AndroidContentInsets.apply(root);"))

    def test_content_insets_acceptance_measures_visible_system_frames(self):
        from tools.android_nfc_fallback_acceptance import system_content_bounds, assert_measured_content

        closed_dump = """
            InsetsSource id=a0000 type=statusBars frame=[0,0][1080,63] visible=true flags= sideHint=TOP
            InsetsSource id=b0001 type=navigationBars frame=[0,2260][1080,2400] visible=true flags= sideHint=BOTTOM
            InsetsSource id=3 type=ime frame=[0,1300][1080,2400] visible=false flags= sideHint=BOTTOM
            InsetsSource id=27 type=displayCutout frame=[0,0][1080,78] visible=true flags= sideHint=TOP
            InsetsSource id=c0005 type=mandatorySystemGestures frame=[0,0][1080,109] visible=true flags= sideHint=TOP
            mSource=InsetsSource id=a0000 type=statusBars frame=[0,0][1080,99] visible=true flags=
        """
        safe = system_content_bounds(closed_dump, 1080, 2400, keyboard=False)
        self.assertEqual((0, 78, 1080, 2260), safe)
        assert_measured_content(safe, safe, (1080, 2182))
        # The old "positive margin" test would pass all of these overlaps;
        # accessibility clipping alone can also conceal a full-size WebView.
        for bounds, viewport in (
                ((0, 1, 1080, 2399), (1080, 2398)),
                ((0, 63, 1080, 2260), (1080, 2197)),
                ((0, 156, 1080, 2120), (1080, 1964)),
                (safe, (1080, 2400))):
            with self.subTest(bounds=bounds, viewport=viewport), self.assertRaises(AssertionError):
                assert_measured_content(bounds, safe, viewport)
        open_dump = closed_dump.replace("visible=false", "visible=true")
        opened = system_content_bounds(open_dump, 1080, 2400, keyboard=True)
        self.assertEqual((0, 78, 1080, 1300), opened)
        assert_measured_content(opened, opened, (1080, 1222))
        with self.assertRaises(AssertionError):
            assert_measured_content((0, 78, 1080, 1160), opened, (1080, 1082))
        self.assertEqual(safe, system_content_bounds(closed_dump, 1080, 2400, keyboard=False))
        for dump, keyboard in (
                (closed_dump.replace("type=statusBars", "type=systemGestures"), False),
                (closed_dump.replace("type=navigationBars", "type=systemGestures"), False),
                (open_dump, False), (closed_dump, True),
                (closed_dump + "\nInsetsSource id=11 type=statusBars frame=[0,0][1080,50] visible=true", False)):
            with self.subTest(keyboard=keyboard), self.assertRaises(AssertionError):
                system_content_bounds(dump, 1080, 2400, keyboard=keyboard)

    def test_bootstrap_geometry_is_observed_before_launch_in_disposable_native_runner(self):
        base = Path("android/apk/app/src/androidTest/java/de/simpleoffice4me/android")
        observer = (base / "AndroidBootstrapInsetsAcceptance.java").read_text(encoding="utf-8")
        driver = (base / "ManagedContactsProviderAcceptance.java").read_text(encoding="utf-8")
        self.assertIn('arguments.getString("bootstrap_insets")', driver)
        self.assertIn("AndroidBootstrapInsetsAcceptance.verify(this, result)", driver)
        self.assertIn('result.putString("simpleoffice_android_bootstrap_insets", "pass")', driver)
        self.assertLess(observer.index("registerActivityLifecycleCallbacks(observer)"),
                        observer.index("target.startActivity(intent)"))
        for check in ("onActivityPostCreated", "activity instanceof BootstrapActivity",
                      "addOnPreDrawListener", "getRootWindowInsets()", "getCurrentWindowMetrics()",
                      "getLocationOnScreen(location)", "safe.contains(status)", "safe.contains(progress)",
                      "measured.await", "removeOnPreDrawListener", "return true; // Never block"):
            self.assertIn(check, observer)
        runner = Path("tools/run_android_nfc_fallback_acceptance.sh").read_text(encoding="utf-8")
        native = runner.split('tadb install "$apk"', 1)[1].split('if [[ -n "$contact_preview_apk" ]]', 1)[0]
        self.assertIn('GITHUB_ACTIONS', runner.split('pdf_ocr_apk=', 1)[0])
        self.assertLess(native.index('-e bootstrap_insets yes'), native.index('pm clear'))
        self.assertLess(native.index('airplane-mode enable'), native.index('-e bootstrap_insets yes'))
        self.assertIn('"${emulator_pid:-}"', native)
        self.assertIn('"$target" == "$avd"', native)
        self.assertLess(native.index("newly provisioned disposable CI AVD"), native.index("pm clear"))
        self.assertIn("simpleoffice_android_bootstrap_insets=pass", native)
        self.assertIn("INSTRUMENTATION_CODE: -1", native)
        workflow = Path(".github/workflows/android-apk-build.yml").read_text(encoding="utf-8")
        self.assertIn("AndroidBootstrapInsetsAcceptance.java", workflow)
        self.assertIn("SIMPLEOFFICE_ANDROID_BOOTSTRAP_INSETS_TEST_APK", workflow)
        self.assertIn("steps.nfc-fallback.outputs.content-insets == 'true'", workflow.split(
            "Build contact and bootstrap fixture instrumentation APK", 1)[1].split("working-directory",1)[0])

    def test_native_camera_routing_changes_run_android_capture_acceptance(self):
        workflow = Path(".github/workflows/android-apk-build.yml").read_text(encoding="utf-8")
        photo_gate = workflow.split('photo_capture_changed="$(git diff', 1)[1].split(')"', 1)[0]
        for path in (
            "android/apk/app/src/main/java/de/simpleoffice4me/android/MainActivity.java",
            "android/apk/app/src/main/java/de/simpleoffice4me/android/AndroidPhotoCapture.java",
            "android/apk/app/src/test/java/de/simpleoffice4me/android/AndroidPhotoCaptureTest.java",
        ):
            with self.subTest(path=path):
                self.assertIn(path, photo_gate)
        self.assertIn("SIMPLEOFFICE_ANDROID_VERIFY_PHOTO_CAPTURE", workflow)
        self.assertIn("tools/android_photo_capture_acceptance.py", workflow)

    def test_shared_provider_driver_reruns_both_audio_acceptance_modes(self):
        workflow = Path(".github/workflows/android-apk-build.yml").read_text(encoding="utf-8")
        driver = "android/apk/app/src/androidTest/java/de/simpleoffice4me/android/ManagedContactsProviderAcceptance.java"
        for mode in ("audio_rtp", "audio_protected"):
            with self.subTest(mode=mode):
                gate = workflow.split(f'{mode}="$(git diff', 1)[1].split(')"', 1)[0]
                self.assertIn(driver, gate)

    def test_apk_job_downloads_and_hash_verifies_all_native_python_wheels(self):
        for workflow_name in ("android-apk-build.yml", "ubuntu-26-compat.yml"):
            text = (Path(".github/workflows") / workflow_name).read_text(encoding="utf-8")
            for package in ("Pillow", "cryptography", "cffi", "argon2-cffi-bindings"):
                self.assertIn(f"android-cp314-arm64-{package}-wheel", text)
                self.assertIn(f"{package}-SHA256SUMS", text)



@unittest.skipUnless(all(shutil.which(tool) for tool in ("bash", "timeout", "tr", "grep")), "needs Linux shell tools")
class AndroidContactsRunnerTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("unzip"), "needs the instrumentation archive reader")
    def test_sftp_deadline_fails_even_when_a_partial_result_has_success_markers(self):
        from zipfile import ZipFile

        with TemporaryDirectory() as directory:
            top = Path(directory)
            path_dir = top / "bin"
            path_dir.mkdir()
            for tool in ("tr", "grep", "unzip", "cmp", "dirname", "tail"):
                (path_dir / tool).symlink_to(shutil.which(tool))
            timeout = path_dir / "timeout"
            timeout.write_text("""#!/bin/bash
limit="$1"
shift
if [[ "$*" == *"am instrument"* ]] && [[ "$limit" != 360 ]]; then exit 2; fi
exec "$@"
""", encoding="utf-8")
            timeout.chmod(0o700)
            adb = path_dir / "adb"
            adb.write_text("""#!/bin/bash
[[ "$1 $2" == '-s emulator-5566' ]] || exit 10
shift 2
case "$*" in
  'shell getprop sys.boot_completed') echo 1 ;;
  'shell getprop ro.hardware') echo ranchu ;;
  'shell getprop ro.product.cpu.abilist') echo "x86_64,arm64-v8a" ;;
  'shell pm list packages de.simpleoffice4me.android'|install*|logcat*) ;;
  'shell input keyevent KEYCODE_WAKEUP'|'shell wm dismiss-keyguard') ;;
  'shell am instrument -w -r -e disposable yes -e sftp yes '*)
    printf '%s\n' 'INSTRUMENTATION_RESULT: simpleoffice_sftp_apk=pass' 'INSTRUMENTATION_CODE: -1'
    exit "$TEST_STATUS" ;;
  *) exit 10 ;;
esac
""", encoding="utf-8")
            adb.chmod(0o700)
            app_apk, test_apk = top / "app.apk", top / "test.apk"
            app_apk.touch()
            with ZipFile(test_apk, "w") as archive:
                archive.write("tests/test_android_sftp_integration.py", "assets/test_android_sftp_integration.py")
            command = [shutil.which("bash"), "tools/run_android_contacts_provider_acceptance.sh",
                       str(app_apk), str(test_apk), "emulator-5566"]
            env = {**os.environ, "PATH": str(path_dir), "ANDROID_HOME": "", "ANDROID_SDK_ROOT": "",
                   "SIMPLEOFFICE_ANDROID_SFTP_ACCEPTANCE": "1"}
            for status, expected in ((0, 0), (124, 1)):
                with self.subTest(status=status):
                    result = subprocess.run(command, env={**env, "TEST_STATUS": str(status)}, text=True,
                                            capture_output=True, timeout=10)
                    self.assertEqual(expected, result.returncode, result.stderr)
                    if status:
                        self.assertIn("exceeded the 360s deadline", result.stderr)

    def test_resolves_sdk_adb_without_path_and_enforces_instrumentation_verdict(self):
        with TemporaryDirectory() as directory:
            top = Path(directory)
            bin_dir = top / "bin"
            bin_dir.mkdir()
            for tool in ("timeout", "tr", "grep"):
                (bin_dir / tool).symlink_to(shutil.which(tool))
            sdk = top / "SDK path with space"
            adb = sdk / "platform-tools" / "adb"
            adb.parent.mkdir(parents=True)
            adb.write_text(
                """#!/bin/bash
[[ "$1 $2" == '-s emulator-5560' ]] || exit 10
shift 2
case "$*" in
  'wait-for-device') ;;
  'shell getprop sys.boot_completed') echo 1 ;;
  'shell getprop ro.hardware') echo ranchu ;;
  'shell getprop ro.product.cpu.abilist') echo "${TEST_ABI:-x86_64,arm64-v8a}" ;;
  'shell pm list packages de.simpleoffice4me.android') ;;
  install*) printf 'install\n' >> "$TEST_CALLS" ;;
  'shell am instrument -w -r -e disposable yes '*)
    printf '%s\n' "INSTRUMENTATION_RESULT: simpleoffice_contacts_provider=$TEST_RESULT" \
      "INSTRUMENTATION_RESULT: simpleoffice_calendar_provider=$TEST_CALENDAR" \
      "INSTRUMENTATION_RESULT: simpleoffice_photo_provider=$TEST_PHOTO" \
      'INSTRUMENTATION_RESULT: stream=' 'SIMPLEOFFICE_CONTACTS_PROVIDER_PASS'
    if [[ "${TEST_CONTACT_IMPORT:-pass}" != missing ]]; then
      printf '%s\n' "INSTRUMENTATION_RESULT: simpleoffice_contacts_import_provider=${TEST_CONTACT_IMPORT:-pass}"
    fi
    if [[ "${TEST_LOCAL_CONTACTS:-pass}" != missing ]]; then
      printf '%s\n' "INSTRUMENTATION_RESULT: simpleoffice_contacts_local_additions=${TEST_LOCAL_CONTACTS:-pass}"
    fi
    if [[ "${TEST_CALENDAR_IMPORT:-pass}" != missing ]]; then
      printf '%s\n' "INSTRUMENTATION_RESULT: simpleoffice_calendar_import_provider=${TEST_CALENDAR_IMPORT:-pass}"
    fi
    if [[ "${TEST_CALENDAR_PROTOCOL:-pass}" != missing ]]; then
      printf '%s\n' "INSTRUMENTATION_RESULT: simpleoffice_calendar_import_protocol=${TEST_CALENDAR_PROTOCOL:-pass}"
    fi
    if [[ "$TEST_BULK" != missing ]]; then
      printf '%s\n' "INSTRUMENTATION_RESULT: simpleoffice_contacts_bulk_resume=$TEST_BULK"
    fi
    if [[ "$TEST_BIRTHDAY" != missing ]]; then
      printf '%s\n' "INSTRUMENTATION_RESULT: simpleoffice_contacts_birthday_clear=$TEST_BIRTHDAY"
    fi
    if [[ "${TEST_AUDIO:-missing}" != missing && "$*" == *" -e audio_rtp yes "* ]]; then
      printf '%s\n' "INSTRUMENTATION_RESULT: simpleoffice_audio_rtp_restart=$TEST_AUDIO"
    fi
    if [[ "${TEST_AUDIO_PROTECTED:-missing}" != missing && "$*" == *" -e audio_protected yes "* ]]; then
      printf '%s\n' "INSTRUMENTATION_RESULT: simpleoffice_audio_protected_policy_pcm=$TEST_AUDIO_PROTECTED"
    fi
    if [[ "${TEST_SAF:-missing}" != missing && "$*" == *" -e saf yes "* ]]; then
      printf '%s\n' "INSTRUMENTATION_RESULT: simpleoffice_folder_saf_timestamps=$TEST_SAF"
    fi
    if [[ "${TEST_STAGED_FOLDER:-pass}" != missing && "$*" == *" -e saf yes "* ]]; then
      printf '%s\n' "INSTRUMENTATION_RESULT: simpleoffice_android_staged_folder_contract=${TEST_STAGED_FOLDER:-pass}"
    fi
    printf '%s\n' "INSTRUMENTATION_CODE: $TEST_CODE" ;;
  'logcat -d -t 300 '*) printf '%s\n' 'CalendarProvider2: SQLiteConstraintException: private fixture value' ;;
  'shell am instrument'*) printf 'SIMPLEOFFICE_CONTACTS_PROVIDER_PASS\n' ;;
  *) exit 10 ;;
esac
""",
                encoding="utf-8",
            )
            adb.chmod(0o700)
            apk, test_apk, calls = (top / name for name in ("app.apk", "test.apk", "calls"))
            apk.touch()
            test_apk.touch()
            command = [
                shutil.which("bash"), "tools/run_android_contacts_provider_acceptance.sh",
                str(apk), str(test_apk), "emulator-5560",
            ]
            env = {**os.environ, "PATH": str(bin_dir), "ANDROID_HOME": str(sdk), "TEST_CALLS": str(calls),
                   "SIMPLEOFFICE_ANDROID_VERIFY_AUDIO_RTP": "false",
                   "SIMPLEOFFICE_ANDROID_VERIFY_AUDIO_PROTECTED": "false"}
            cases = [
                ({"TEST_CODE": "0"}, 1),
                ({"TEST_ABI": "x86_64"}, 2),
                ({}, 0),
                ({"SIMPLEOFFICE_ANDROID_VERIFY_SAF": "true", "TEST_SAF": "pass"}, 0),
                ({"SIMPLEOFFICE_ANDROID_VERIFY_SAF": "true", "TEST_SAF": "fail"}, 1),
                ({"SIMPLEOFFICE_ANDROID_VERIFY_SAF": "true", "TEST_SAF": "missing"}, 1),
                ({"SIMPLEOFFICE_ANDROID_VERIFY_SAF": "true", "TEST_SAF": "pass", "TEST_STAGED_FOLDER": "fail"}, 1),
                ({"SIMPLEOFFICE_ANDROID_VERIFY_SAF": "true", "TEST_SAF": "pass", "TEST_STAGED_FOLDER": "missing"}, 1),
            ]
            for marker in ("TEST_RESULT", "TEST_CALENDAR", "TEST_BULK", "TEST_BIRTHDAY", "TEST_PHOTO",
                           "TEST_CALENDAR_IMPORT", "TEST_CALENDAR_PROTOCOL", "TEST_CONTACT_IMPORT",
                           "TEST_LOCAL_CONTACTS"):
                cases.extend([({marker: "missing"}, 1), ({marker: "fail"}, 1)])
            defaults = {
                "TEST_CODE": "-1", "TEST_ABI": "x86_64,arm64-v8a", "TEST_RESULT": "pass",
                "TEST_CALENDAR": "pass", "TEST_BULK": "pass", "TEST_BIRTHDAY": "pass", "TEST_PHOTO": "pass",
                "TEST_CALENDAR_IMPORT": "pass", "TEST_CALENDAR_PROTOCOL": "pass",
                "TEST_CONTACT_IMPORT": "pass", "TEST_LOCAL_CONTACTS": "pass",
            }
            for overrides, expected in cases:
                with self.subTest(overrides=overrides):
                    calls.unlink(missing_ok=True)
                    result = subprocess.run(
                        command, env={**env, **defaults, **overrides},
                        capture_output=True, text=True, timeout=15, check=False,
                    )
                    self.assertEqual(expected, result.returncode, result.stderr)
                    if expected == 1:
                        self.assertIn("Missing Android acceptance result", result.stderr)
                        self.assertIn("SQLiteConstraintException", result.stderr)
                        self.assertNotIn("private fixture value", result.stderr)
                    else:
                        self.assertNotIn("SQLiteConstraintException", result.stderr)
                    if expected == 2:
                        self.assertFalse(calls.exists(), "Unsupported ABI must not install anything")
                    else:
                        self.assertEqual(["install", "install"], calls.read_text().splitlines())

            for mode, marker in (("RTP", "TEST_AUDIO"), ("PROTECTED", "TEST_AUDIO_PROTECTED")):
                for audio, photo, calendar_protocol, expected in (
                    ("missing", "pass", "pass", 1), ("fail", "pass", "pass", 1), ("pass", "pass", "pass", 0),
                    ("pass", "missing", "pass", 1), ("pass", "pass", "missing", 1),
                ):
                    with self.subTest(mode=mode, audio=audio, photo=photo, calendar_protocol=calendar_protocol):
                        calls.unlink(missing_ok=True)
                        result = subprocess.run(
                            command, env={**env, f"SIMPLEOFFICE_ANDROID_VERIFY_AUDIO_{mode}": "true",
                                          "TEST_CODE": "-1", "TEST_RESULT": "pass", "TEST_CALENDAR": "pass",
                                          "TEST_BULK": "pass", "TEST_BIRTHDAY": "pass",
                                          "TEST_PHOTO": photo, "TEST_CALENDAR_PROTOCOL": calendar_protocol, marker: audio},
                            capture_output=True, text=True, timeout=15, check=False,
                        )
                        self.assertEqual(expected, result.returncode, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()


class AndroidArchiveWebviewReadinessTest(unittest.TestCase):
    def setUp(self):
        try:
            from tools import android_sms_download_acceptance as sms_acceptance
        except ModuleNotFoundError as error:
            if error.name not in {"playwright", "defusedxml"}:
                raise
            self.skipTest("Browser acceptance dependencies are not installed")
        self.sms_acceptance = sms_acceptance
        self.wait_for_webview = sms_acceptance.wait_for_archive_webview
        self.local_url = sms_acceptance.LOCAL + "/"
        self.context = Mock(pages=[])
        self.browser = Mock(contexts=[self.context])
        self.browser.is_connected.return_value = True

    def page(self, url):
        page = Mock(url=url)
        page.is_closed.return_value = False
        return page

    def test_archive_forward_does_not_attach_to_bootstrap_or_external_target(self):
        module = self.sms_acceptance
        device = module.Device("adb", "emulator-5562")
        responses = [
            [{"type": "page", "url": "about:blank"}],
            [{"type": "page", "url": "http://127.0.0.1:87650/"}],
            [{"type": "page", "url": self.local_url + "communication/sms"}],
        ]
        connection = Mock()
        response = connection.getresponse.return_value
        response.status = 200
        response.read.side_effect = [json.dumps(payload).encode() for payload in responses]
        ports = iter(("9222", "9223", "9224"))

        def run(*args, **kwargs):
            if args[:2] == ("shell", "pidof"):
                return "42"
            if args[:2] == ("forward", "--remove"):
                return ""
            return next(ports)

        with patch.object(device, "adb", side_effect=run), patch.object(
            module, "HTTPConnection", return_value=connection,
        ), patch.object(module.time, "sleep"):
            self.assertEqual(9224, device.forwarded_socket(require_local_page=True))
            calls = [call.args for call in device.adb.call_args_list]
            self.assertIn(("forward", "--remove", "tcp:9222"), calls)
            self.assertIn(("forward", "--remove", "tcp:9223"), calls)
            self.assertNotIn(("forward", "--remove", "tcp:9224"), calls)
        self.assertEqual(3, connection.close.call_count)

    def test_waits_when_connected_before_cdp_has_a_page(self):
        page = self.page(self.local_url)
        self.context.wait_for_event.side_effect = lambda *args, **kwargs: self.context.pages.append(page)
        self.assertIs(page, self.wait_for_webview(self.browser, timeout=1))
        self.context.wait_for_event.assert_called_once()

    def test_waits_for_blank_webview_to_reach_the_app_origin(self):
        page = self.page("about:blank")
        self.context.pages = [page]
        page.wait_for_url.side_effect = lambda *args, **kwargs: setattr(page, "url", self.local_url)
        self.assertIs(page, self.wait_for_webview(self.browser, timeout=1))
        page.wait_for_url.assert_called_once()

    def test_ignores_external_and_closed_targets_and_rejects_duplicate_local_pages(self):
        local = self.page(self.local_url)
        gone = self.page(self.local_url)
        gone.is_closed.return_value = True
        self.context.pages = [gone, self.page("https://elsewhere.test/"), local]
        self.assertIs(local, self.wait_for_webview(self.browser, timeout=1))
        self.context.pages.append(self.page(self.local_url))
        with self.assertRaisesRegex(AssertionError, "Multiple live Android WebViews"):
            self.wait_for_webview(self.browser, timeout=1)
