from __future__ import annotations

import hashlib
import io
import os
import subprocess
import sys
import tempfile
from contextlib import contextmanager, redirect_stdout
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock, Mock, patch

from tools.android_staged_file_picker_acceptance import (
    MIB, NAME, SIZE, _ambiguous_log_markers, _diagnose_ambiguous_finalize, _seed, _stage_finalize_receipt, _stage_response_json, fixture_parts, staged_original_href,
)

ROOT = Path(__file__).resolve().parents[1]


class AndroidStagedFilePickerAcceptanceTests(unittest.TestCase):
    def test_native_fixture_crosses_old_256_mib_limit_with_bounded_parts(self):
        digest = hashlib.sha256()
        total = 0
        for part in fixture_parts():
            self.assertLessEqual(len(part), MIB)
            digest.update(part)
            total += len(part)
        self.assertEqual(269_484_049, total)
        self.assertEqual(SIZE, total)
        self.assertEqual("68c1087bdb73eb705ab345327a7fc154f7d823893253e92726498e50fd462dbb", digest.hexdigest())

    def test_real_device_is_rejected_before_fixture_operations(self):
        device = Mock()
        device.adb.return_value = "not-an-emulator"
        with self.assertRaises(AssertionError):
            _seed(device, "emulator-5554")
        device.adb.assert_called_once_with("shell", "getprop", "ro.hardware")

    def test_new_original_requires_deterministic_prefix_and_receipt_identity(self):
        document = "a" * 32
        before = [("inbox/original.txt", "/documents/" + "b" * 32 + "/image-preview")]
        href = "/documents/" + document + "/image-preview"
        after = before + [("inbox/" + "c" * 20 + "-" + NAME, href)]
        self.assertEqual(href, staged_original_href(before, after, document))
        for invalid in (
            before,
            before + [("inbox/" + NAME, href)],
            before + [("inbox/" + "c" * 20 + "-" + NAME, "/documents/" + "d" * 32 + "/image-preview")],
            after + [("inbox/extra.txt", "/documents/" + "e" * 32 + "/image-preview")],
        ):
            with self.subTest(count=len(invalid)), self.assertRaises(AssertionError):
                staged_original_href(before, invalid, document)

    def test_stage_acceptance_is_path_scoped_and_uses_existing_disposable_emulator(self):
        workflow = (ROOT / ".github/workflows/android-apk-build.yml").read_text(encoding="utf-8")
        trigger = workflow.split("  pull_request:", 1)[1].split("  push:", 1)[0]
        selector = workflow.split('staged_file_picker="$(git diff --name-only HEAD^1 HEAD --', 1)[1].split('          acoustic_media=', 1)[0]
        paths = (
            "tools/android_staged_file_picker_acceptance.py", "tests/test_android_staged_file_picker_acceptance.py",
            "app/documents_routes_staged_upload.py", "app/upload_document_finalize.py", "app/upload_document_publish.py",
            "app/upload_staging.py", "app/upload_staging_runtime.py", "static/js/document_staged_upload_ui.js",
            "static/js/staged_upload_client.js", "static/js/stream_sha256.js", "templates/documents/_staged_upload.html",
        )
        for path in paths:
            self.assertIn(path, trigger)
            self.assertIn(path, selector)
        self.assertNotIn("MainActivity.java", selector)
        self.assertIn("echo 'staged-file-picker=true'", workflow)
        self.assertIn('|| -n "$staged_file_picker"', workflow)
        self.assertIn("staged-required: ${{ steps.nfc-fallback.outputs.staged-file-picker }}", workflow)
        self.assertIn("!cancelled() && needs.apk.outputs.staged-required == 'true'", workflow)
        runner = (ROOT / "tools/run_android_nfc_fallback_acceptance.sh").read_text(encoding="utf-8")
        self.assertIn('|| "${SIMPLEOFFICE_ANDROID_VERIFY_STAGED_FILE_PICKER:-}" == true ]]; then', runner)
        self.assertIn('extra+=(--staged-file-picker)', runner)
        self.assertIn('acceptance_timeout=900', runner)
        cli = (ROOT / "tools/android_nfc_fallback_acceptance.py").read_text(encoding="utf-8")
        self.assertIn('cli.add_argument("--staged-file-picker", action="store_true")', cli)
        self.assertIn('if args.staged_file_picker and not args.folder_picker:', cli)
        self.assertEqual(2, cli.count('verify_staged_single_import(page, NativeSourceDevice("adb", serial), ORIGIN, serial)'))

    def test_stage_response_body_is_read_in_page_not_evicted_inspector_cache(self):
        page, response = Mock(), Mock()
        path = "/documents/upload/staging/" + "a" * 32
        response.url, response.request.method, response.status = "http://127.0.0.1:8765" + path, "PUT", 200
        response.json.side_effect = AssertionError("CDP response cache must not be used")
        ack = {"upload_id": "a" * 32, "total_bytes": SIZE, "offset": 8 * MIB}
        page.evaluate.return_value = {"status": 200, "body": ack}
        self.assertEqual(ack, _stage_response_json(page, response))
        self.assertEqual("PUT " + path, page.wait_for_function.call_args.kwargs["arg"])
        response.json.assert_not_called()
        for invalid in (None, {"status": 200, "unavailable": True}, {"status": 201, "body": ack}):
            page.evaluate.return_value = invalid
            with self.assertRaises(AssertionError):
                _stage_response_json(page, response)

    def test_finalize_failure_always_reports_status_and_only_known_safe_error(self):
        page, response = Mock(), Mock()
        path = "/documents/upload/staging/" + "a" * 32 + "/finalize"
        response.url, response.request.method = "http://127.0.0.1:8765" + path, "POST"
        response.json.side_effect = AssertionError("CDP response cache must not be used")
        response.status = 200
        receipt = {"document_id": "b" * 32, "replayed": False}
        page.evaluate.return_value = {"status": 200, "body": receipt}
        self.assertEqual(receipt, _stage_finalize_receipt(page, response))
        for status, observed, safe in (
            (409, {"status": 409, "body": {"error": "ambiguous", "secret": "DO-NOT-LOG"}}, "ambiguous"),
            (507, {"status": 507, "body": {"error": "space"}}, "space"),
            (503, {"status": 503, "body": {"error": "DO-NOT-LOG"}}, "unknown"),
            (403, {"status": 403, "unavailable": True}, "unknown"),
            (500, None, "unknown"),
        ):
            with self.subTest(status=status):
                response.status = status
                page.evaluate.return_value = observed
                with self.assertRaises(AssertionError) as failure:
                    _stage_finalize_receipt(page, response)
                self.assertEqual(f"Native staged finalize HTTP {status}; error={safe}", str(failure.exception))
        page.wait_for_function.side_effect = TimeoutError("DO-NOT-LOG")
        with self.assertRaisesRegex(AssertionError, r"^Native staged finalize HTTP 500; error=unknown$"):
            _stage_finalize_receipt(page, response)
        response.json.assert_not_called()

    def test_ambiguous_diagnostics_are_read_only_and_emit_only_fixed_categories(self):
        page, device = Mock(), Mock()
        item = "/documents/upload/staging/" + "a" * 32
        page.evaluate.return_value = "confirmation_required"
        device.adb.side_effect = [
            "ranchu", "1", "10123",
            "private path or token DO-NOT-LOG\ndocument_staging_ambiguous stage=hardlink detail=permission\n"
            "document_staging_ambiguous stage=rename_noreplace detail=unsupported\n"
            "document_staging_ambiguous stage=import_stream detail=forbidden\n"
            "document_staging_ambiguous stage=untrusted detail=none\n"
            "document_staging_ambiguous stage=import_stream detail=private\n"
            "document_staging_ambiguous stage=hardlink detail=permission",
        ]
        output = io.StringIO()
        with redirect_stdout(output):
            _diagnose_ambiguous_finalize(page, device, "http://127.0.0.1:8765", "emulator-5564", item)
        self.assertEqual([
            "Native staged ambiguous state=confirmation_required fixture_originals=1",
            "Native staged ambiguous stage=hardlink detail=permission",
            "Native staged ambiguous stage=rename_noreplace detail=unsupported",
            "Native staged ambiguous stage=import_stream detail=forbidden",
        ], output.getvalue().splitlines())
        self.assertIn("method:'GET'", page.evaluate.call_args.args[0])
        self.assertIn("X-CSRF-Token", page.evaluate.call_args.args[0])
        self.assertIn("Upload-Filename", page.evaluate.call_args.args[0])
        self.assertEqual({"filename": NAME, "total": SIZE, "url": "http://127.0.0.1:8765" + item},
                         page.evaluate.call_args.args[1])
        self.assertTrue(any("--uid=10123" in c.args for c in device.adb.call_args_list))
        self.assertNotIn(item, output.getvalue())
        self.assertNotIn("DO-NOT-LOG", output.getvalue())

    def test_ambiguous_diagnostic_refuses_real_device_and_never_masks_failure(self):
        page, device, diagnostics, response = Mock(), Mock(), Mock(), Mock()
        device.adb.return_value = "physical"
        _diagnose_ambiguous_finalize(page, device, "http://127.0.0.1:8765", "physical", "/documents/upload/staging/" + "a" * 32)
        page.evaluate.assert_not_called()
        device.adb.assert_called_once_with("shell", "getprop", "ro.hardware", timeout=5)
        response.url = "http://127.0.0.1:8765/documents/upload/staging/" + "a" * 32 + "/finalize"
        response.request.method = "POST"
        response.status = 409
        page.evaluate.return_value = {"status": 409, "body": {"error": "ambiguous"}}
        diagnostics.side_effect = RuntimeError("DO-NOT-LOG")
        printed = io.StringIO()
        with redirect_stdout(printed), self.assertRaisesRegex(AssertionError, r"^Native staged finalize HTTP 409; error=ambiguous$"):
            _stage_finalize_receipt(page, response, diagnostics)
        diagnostics.assert_called_once_with()
        self.assertEqual("Native staged ambiguous diagnostics unavailable", printed.getvalue().strip())
        page.evaluate.return_value = {"status": 409, "body": {"error": "conflict"}}
        with self.assertRaises(AssertionError):
            _stage_finalize_receipt(page, response, diagnostics)
        diagnostics.assert_called_once_with()
        self.assertEqual([], _ambiguous_log_markers("document_staging_ambiguous stage=hardlink detail=unknown"))

    def test_dedicated_stage_keeps_combined_gate_and_runs_on_fresh_emulator(self):
        import yaml

        workflow = (ROOT / ".github/workflows/android-apk-build.yml").read_text(encoding="utf-8")
        jobs = yaml.safe_load(workflow)["jobs"]
        producer, dedicated, aggregate = (jobs[name] for name in ("apk", "staged_picker", "apk_gate"))
        combined = next(step for step in producer["steps"] if step.get("name") ==
                        "Android NFC, motion, media and device-source dialog acceptance")
        self.assertIn("SIMPLEOFFICE_ANDROID_VERIFY_FOLDER_PICKER", combined["env"])
        self.assertIn("SIMPLEOFFICE_ANDROID_VERIFY_CONTENT_INSETS", combined["env"])
        self.assertNotIn("SIMPLEOFFICE_ANDROID_VERIFY_STAGED_FILE_PICKER", combined["env"])
        self.assertEqual(["apk"], dedicated["needs"])
        self.assertEqual("ubuntu-24.04", dedicated["runs-on"])
        self.assertEqual("${{ !cancelled() && needs.apk.outputs.staged-required == 'true' }}", dedicated["if"])
        acceptance = next(step for step in dedicated["steps"] if step.get("name") ==
                          "Verify staged ordinary file picker on an isolated fresh emulator")
        self.assertEqual(22, acceptance["timeout-minutes"])
        self.assertEqual("true", acceptance["env"]["SIMPLEOFFICE_ANDROID_VERIFY_STAGED_FILE_PICKER_ONLY"])
        self.assertEqual("true", acceptance["env"]["SIMPLEOFFICE_ANDROID_VERIFY_STAGED_FILE_PICKER"])
        self.assertIn("tests.test_android_staged_file_picker_acceptance", acceptance["run"])
        self.assertIn('bash tools/run_android_nfc_fallback_acceptance.sh "$SIMPLEOFFICE_ORDINARY_TEST_APK"',
                      acceptance["run"])
        self.assertEqual("APK ARM64", aggregate["name"])
        self.assertEqual(["apk", "staged_picker"], aggregate["needs"])
        self.assertEqual("${{ always() }}", aggregate["if"])
        for job in (producer, dedicated, aggregate):
            self.assertNotIn("continue-on-error", job)
            for step in job["steps"]:
                self.assertNotIn("continue-on-error", step)
        existing = next(step for step in producer["steps"] if step.get("id") == "upload-installable-apk")
        self.assertEqual("${{ matrix.artifact }}", existing["with"]["name"])
        self.assertEqual("artifacts/android/*", existing["with"]["path"])
        downloader = next(step for step in dedicated["steps"] if "download-artifact@" in step.get("uses", ""))
        self.assertEqual({"name": "simpleoffice4me-android-installable",
                          "path": "${{ runner.temp }}/simpleoffice-ordinary-apk"}, downloader["with"])
        self.assertNotIn("run-id", downloader["with"])
        for job in (dedicated, aggregate):
            self.assertFalse(any("upload-artifact@" in step.get("uses", "") for step in job["steps"]))
        checkout = dedicated["steps"][0]
        self.assertEqual("${{ github.sha }}", checkout["with"]["ref"])
        self.assertFalse(checkout["with"]["persist-credentials"])
        binding = next(step for step in dedicated["steps"] if step.get("name") ==
                       "Bind the ordinary debug APK to the same test merge")
        self.assertEqual("${{ needs.apk.outputs.ordinary-apk-sha256 }}", binding["env"]["APK_SHA256"])
        self.assertIn('$(git rev-parse HEAD)', binding["run"])
        self.assertIn('$(cat -- "$apk.sha256")', binding["run"])
        self.assertIn('$(sha256sum "$apk"', binding["run"])
        runner = (ROOT / "tools/run_android_nfc_fallback_acceptance.sh").read_text(encoding="utf-8")
        self.assertIn("port=5566", runner)
        self.assertIn("avd='simpleoffice-staged-file-picker'", runner)
        self.assertIn("extra+=(--staged-file-picker-only)", runner)
        self.assertIn("acceptance_timeout=900", runner)

    def test_aggregate_gate_fails_closed_for_each_required_job_result(self):
        import yaml

        workflow = yaml.safe_load((ROOT / ".github/workflows/android-apk-build.yml").read_text(encoding="utf-8"))
        gate = workflow["jobs"]["apk_gate"]["steps"][0]["run"]
        # Real Bash truth table for the exact aggregate step; no device/CI API.
        cases = (
            ("pull_request", "success", "success", "true", "success", True),
            ("pull_request", "success", "skipped", "", "success", True),
            ("push", "success", "skipped", "", "skipped", True),
            ("workflow_dispatch", "success", "skipped", "", "skipped", True),
            ("pull_request", "failure", "success", "true", "success", False),
            ("pull_request", "success", "failure", "true", "success", False),
            ("pull_request", "success", "skipped", "true", "success", False),
            ("pull_request", "success", "cancelled", "true", "success", False),
            ("pull_request", "success", "skipped", "", "skipped", False),
            ("pull_request", "success", "success", "", "success", False),
            ("pull_request", "success", "skipped", "unknown", "success", False),
            ("pull_request", "cancelled", "skipped", "", "skipped", False),
            ("push", "success", "success", "true", "success", False),
            ("push", "failure", "skipped", "", "skipped", False),
        )
        for event, build, staged, required, selector, expected in cases:
            with self.subTest(event=event, build=build, staged=staged, required=required, selector=selector):
                result = subprocess.run(["bash", "-c", gate], capture_output=True, check=False, timeout=5,
                                        env={**os.environ, "GITHUB_EVENT_NAME": event,
                                             "BUILD_RESULT": build, "STAGED_RESULT": staged,
                                             "STAGED_REQUIRED": required, "SELECTOR_RESULT": selector})
                self.assertEqual(expected, result.returncode == 0)

    def test_fresh_runner_binds_existing_debug_artifact_and_rejects_substitution(self):
        import yaml

        workflow = yaml.safe_load((ROOT / ".github/workflows/android-apk-build.yml").read_text(encoding="utf-8"))
        step = next(item for item in workflow["jobs"]["staged_picker"]["steps"]
                    if item.get("name") == "Bind the ordinary debug APK to the same test merge")
        # Only git rev-parse is a synthetic fixed commit; artifact bytes, SHA,
        # manifest, path validation and output are the real shell operations.
        script = 'git() { printf "%s\\n" "$FIXTURE_COMMIT"; }\n' + step["run"]
        commit = "a" * 40
        name = "SimpleOffice4Me-Android-arm64-20261227-42.apk"
        original = b"synthetic ordinary debug APK"
        sha = hashlib.sha256(original).hexdigest()
        cases = ("valid", "tampered", "bad_manifest", "extra_apk", "symlink",
                 "wrong_commit", "wrong_checkout", "bad_filename", "not_uploaded")
        for case in cases:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                files = root / "simpleoffice-ordinary-apk"
                files.mkdir()
                apk = files / name
                apk.write_bytes(original)
                (files / (name + ".sha256")).write_text(
                    f"{sha}  artifacts/android/{name}\n", encoding="utf-8")
                env = {**os.environ, "GITHUB_SHA": commit, "BUILD_COMMIT": commit,
                       "FIXTURE_COMMIT": commit, "APK_NAME": name, "APK_SHA256": sha,
                       "UPLOAD_OUTCOME": "success", "RUNNER_TEMP": str(root),
                       "GITHUB_ENV": str(root / "output")}
                if case == "tampered":
                    apk.write_bytes(b"other synthetic APK")
                elif case == "bad_manifest":
                    (files / (name + ".sha256")).write_text(f"{sha}  unrelated.apk\n", encoding="utf-8")
                elif case == "extra_apk":
                    (files / "other.apk").write_bytes(original)
                elif case == "symlink":
                    apk.unlink()
                    other = root / "other"
                    other.write_bytes(original)
                    apk.symlink_to(other)
                elif case == "wrong_commit":
                    env["BUILD_COMMIT"] = "b" * 40
                elif case == "wrong_checkout":
                    env["FIXTURE_COMMIT"] = "b" * 40
                elif case == "bad_filename":
                    env["APK_NAME"] = "../ordinary.apk"
                elif case == "not_uploaded":
                    env["UPLOAD_OUTCOME"] = "failure"
                result = subprocess.run(["bash", "-c", script], cwd=root, env=env,
                                        capture_output=True, check=False, timeout=5)
                self.assertEqual(case == "valid", result.returncode == 0)
                if case == "valid":
                    self.assertEqual(f"SIMPLEOFFICE_ORDINARY_TEST_APK={files / name}\n",
                                     (root / "output").read_text(encoding="utf-8"))
                else:
                    self.assertFalse((root / "output").exists())

    def test_dedicated_mode_calls_exact_same_staged_helper_once(self):
        from tools import android_nfc_fallback_acceptance as cli

        page = object()
        device = object()
        @contextmanager
        def webview(serial):
            self.assertEqual(serial, "emulator-5566")
            yield page

        env = {"GITHUB_ACTIONS": "true", "SIMPLEOFFICE_ANDROID_STAGED_DIAGNOSTIC_SERIAL": "emulator-5566"}
        argv = ["acceptance", "--serial", "emulator-5566", "--staged-file-picker-only"]
        with patch.dict(os.environ, env), patch.object(sys, "argv", argv), \
                patch.object(cli, "_adb", return_value="ranchu") as adb, \
                patch.object(cli, "apk_webview", side_effect=webview), \
                patch.object(cli, "NativeSourceDevice", return_value=device), \
                patch.object(cli, "verify") as nfc, \
                patch("tools.android_staged_file_picker_acceptance.verify_staged_single_import") as stage:
            cli.main()
            adb.assert_called_once_with("shell", "getprop", "ro.hardware", serial="emulator-5566")
            stage.assert_called_once_with(page=page, device=device, origin=cli.ORIGIN, serial="emulator-5566")
            nfc.assert_not_called()
        for bad in (argv + ["--folder-picker"], ["acceptance", "--serial", "emulator-5564", "--staged-file-picker-only"]):
            with patch.dict(os.environ, env), patch.object(sys, "argv", bad), \
                    patch.object(cli, "_adb", return_value="ranchu"), patch.object(cli, "apk_webview") as browser:
                with self.assertRaises(SystemExit):
                    cli.main()
                browser.assert_not_called()


    def test_dedicated_shell_refuses_mixed_or_explicit_serial_before_device_access(self):
        runner = ROOT / "tools/run_android_nfc_fallback_acceptance.sh"
        with tempfile.TemporaryDirectory() as tmp:
            apk = Path(tmp) / "fixture.apk"
            apk.touch()
            common = {"SIMPLEOFFICE_ANDROID_VERIFY_STAGED_FILE_PICKER": "true",
                      "SIMPLEOFFICE_ANDROID_VERIFY_STAGED_FILE_PICKER_ONLY": "true"}
            for argv, extras in (
                ([str(apk)], {"GITHUB_ACTIONS": "false"}),
                ([str(apk), "emulator-5566"], {"GITHUB_ACTIONS": "true"}),
                ([str(apk)], {"GITHUB_ACTIONS": "true", "SIMPLEOFFICE_ANDROID_VERIFY_FOLDER_PICKER": "true"}),
            ):
                with self.subTest(argv=argv, extras=extras):
                    result = subprocess.run(["bash", str(runner), *argv], env={
                        "PATH": os.environ["PATH"], **common, **extras,
                    }, capture_output=True, text=True, timeout=5, check=False)
                    self.assertEqual(2, result.returncode)
                    self.assertRegex(result.stderr, "newly provisioned disposable CI emulator|cannot share other emulator fixtures")

    def test_failure_diagnostics_are_bounded_and_do_not_mask_primary_error(self):
        from tools.android_staged_picker_diagnostics import emit
        from tools import android_staged_file_picker_acceptance as staged

        page = Mock()
        page.is_closed.return_value = True
        page.context.browser.is_connected.return_value = False
        run = Mock(side_effect=[
            subprocess.CompletedProcess([], 0, stdout="List of devices attached\nemulator-5566 offline\nprivate-device device"),
            subprocess.CompletedProcess([], 0, stdout="offline"),
            subprocess.CompletedProcess([], 1, stdout="private-pid"),
            subprocess.CompletedProcess([], 0, stdout="FATAL EXCEPTION private-path\nlowmemorykiller private-device"),
        ])
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "nfc-android.fixture"
            home.mkdir()
            env = {"GITHUB_ACTIONS": "true", "SIMPLEOFFICE_ANDROID_STAGED_DIAGNOSTIC_SERIAL": "emulator-5566",
                   "SIMPLEOFFICE_ANDROID_STAGED_DIAGNOSTIC_PID": "123", "ANDROID_USER_HOME": str(home), "RUNNER_TEMP": tmp}
            output = []
            emit("emulator-5566", page=page, environ=env, run=run,
                 process_state=lambda pid: "missing", read_tail=lambda path: "device offline private-token", output=output.append)
            rendered = "\n".join(output)
            self.assertIn("webview_target=closed cdp_connection=disconnected", rendered)
            self.assertIn("emulator_pid_state=missing", rendered)
            self.assertIn("adb_listing=offline", rendered)
            self.assertIn("adb_state=offline", rendered)
            self.assertIn("app_pid=not_observed", rendered)
            self.assertIn("fatal_exception=1", rendered)
            self.assertIn("memory_pressure=1", rendered)
            self.assertIn("adb_disconnect=1", rendered)
            self.assertNotIn("private-", rendered)
            self.assertEqual(4, run.call_count)
            self.assertTrue(all(call.kwargs["timeout"] == 6 for call in run.call_args_list))
            run.reset_mock()
            output.clear()
            emit("emulator-5564", page=page, environ=env, run=run, output=output.append)
            self.assertEqual([], output)
            run.assert_not_called()
        primary = RuntimeError("original target closed")
        with patch.object(staged, "_verify_staged_single_import", side_effect=primary) as real, \
                patch("tools.android_staged_picker_diagnostics.emit", side_effect=RuntimeError("private diag")) as diagnostic, \
                redirect_stdout(io.StringIO()), self.assertRaises(RuntimeError) as failed:
            staged.verify_staged_single_import(page, object(), "http://127.0.0.1:8765", "emulator-5566")
        self.assertIs(primary, failed.exception)
        real.assert_called_once()
        diagnostic.assert_called_once_with("emulator-5566", page=page)


    def test_timeline_filters_exact_serial_and_bounds_ring_without_raw_output(self):
        from tools.android_staged_picker_diagnostics import StagedTimeline, _track_state

        self.assertIsNone(_track_state("emulator-5566", "private-serial device"))
        self.assertEqual("adb_offline", _track_state("emulator-5566", "emulator-5566 offline"))
        self.assertEqual("adb_unknown", _track_state("emulator-5566", "emulator-5566 private-state"))
        timeline = StagedTimeline("emulator-5566", clock=lambda: 1.0)
        timeline.phase("fixture_seeded")
        timeline.phase("private-phase")
        # A long rejected line must not make its continuation look like a record.
        lines = ("x" * 512 + "emulator-5566 unauthorized\n" +
                 "private-serial device\n" + "emulator-5566 device\n" * 2 +
                 "emulator-5566 offline\n")
        timeline.track(io.StringIO(lines))
        self.assertEqual(["adb_device", "adb_offline", "tracker_eof"],
                         [label for _, _, label in timeline.transport])
        timeline.event("target_closed")
        timeline.event("cdp_disconnected")
        for _ in range(50):
            timeline.event("adb_device")
        self.assertEqual(32, len(timeline.transport))
        rendered = []
        timeline.emit(rendered.append)
        self.assertEqual(33, len(rendered))
        self.assertTrue(any("state=fixture_seeded" in line for line in rendered))
        self.assertNotIn("private-", "\n".join(rendered))
        self.assertNotIn("emulator-5566", "\n".join(rendered))

    def test_timeline_never_starts_unauthorized_tracker_and_stops_only_own_process(self):
        from tools.android_staged_picker_diagnostics import StagedTimeline, start_timeline

        popen = Mock()
        self.assertIsNone(start_timeline("private-device", Mock(), environ={}, popen=popen))
        self.assertIsNone(start_timeline("emulator-5566", Mock(), environ={}, popen=popen))
        popen.assert_not_called()
        timeline = StagedTimeline("emulator-5566", clock=lambda: 2.0)
        page = Mock()
        process = popen.return_value
        process.stdout = io.StringIO("emulator-5566 device\n")
        process.poll.return_value = None
        timeline.start(page, popen=popen)
        # Actual callbacks use fixed event names even if supplied arbitrary args.
        page.on.call_args.args[1]("private-page")
        page.context.browser.on.call_args.args[1]("private-browser")
        timeline.close()
        popen.assert_called_once_with(["adb", "track-devices"], stdin=subprocess.DEVNULL,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        process.terminate.assert_called_once()
        process.wait.assert_called_once_with(timeout=1)
        process.kill.assert_not_called()
        rendered = []
        timeline.emit(rendered.append)
        self.assertIn("state=target_closed", "\n".join(rendered))
        self.assertIn("state=cdp_disconnected", "\n".join(rendered))
        self.assertNotIn("private-", "\n".join(rendered))

    def test_timeline_first_browser_put_is_one_fixed_observation(self):
        from tools.android_staged_picker_diagnostics import StagedTimeline

        page = Mock()
        timeline = StagedTimeline("emulator-5566", clock=lambda: 1.0)
        timeline.watch_first_put(page, lambda request: request.method == "PUT" and request.same_origin)
        callback = page.on.call_args.args[1]
        callback(Mock(method="GET", same_origin=True))
        callback(Mock(method="PUT", same_origin=False))
        callback(Mock(method="PUT", same_origin=True, url="private-fixture"))
        callback(Mock(method="PUT", same_origin=True, url="private-fixture"))
        timeline.phase("first_submit_returned")
        timeline.close()
        rendered = []
        timeline.emit(rendered.append)
        self.assertEqual(["simpleoffice_android_staged_timeline elapsed_ms=0 state=first_put_request_seen",
                          "simpleoffice_android_staged_timeline elapsed_ms=0 state=first_submit_returned"], rendered)
        page.remove_listener.assert_called_once_with("request", callback)

    def test_timeline_tracker_timeout_stops_only_its_host_child(self):
        from tools.android_staged_picker_diagnostics import StagedTimeline

        timeline = StagedTimeline("emulator-5566", clock=lambda: 3.0)
        popen = Mock()
        process = popen.return_value
        process.stdout = io.StringIO("")
        process.poll.return_value = None
        process.wait.side_effect = [subprocess.TimeoutExpired("adb track-devices", 1), 0]
        timeline.start(None, popen=popen)
        timeline.close()
        process.terminate.assert_called_once()
        process.kill.assert_called_once()
        self.assertEqual(2, process.wait.call_count)
        popen.assert_called_once()

    def test_timeline_failure_does_not_replace_primary_or_repeat_acceptance(self):
        from tools import android_staged_file_picker_acceptance as staged

        page = Mock()
        timeline = Mock()
        timeline.close.side_effect = RuntimeError("private diagnostic close")
        timeline.emit.side_effect = RuntimeError("private diagnostic emit")
        primary = RuntimeError("original transport failure")
        with patch.object(staged, "_verify_staged_single_import", side_effect=primary) as real, \
                patch("tools.android_staged_picker_diagnostics.start_timeline", return_value=timeline), \
                patch("tools.android_staged_picker_diagnostics.emit") as diagnostic, \
                redirect_stdout(io.StringIO()) as output, self.assertRaises(RuntimeError) as failed:
            staged.verify_staged_single_import(page, object(), "http://127.0.0.1:8765", "emulator-5566")
        self.assertIs(primary, failed.exception)
        real.assert_called_once()
        timeline.close.assert_called_once()
        timeline.emit.assert_called_once()
        diagnostic.assert_called_once_with("emulator-5566", page=page)
        self.assertNotIn("private", output.getvalue())

    def test_cdp_cleanup_failure_preserves_primary_error_but_not_success(self):
        from tools import android_nfc_fallback_acceptance as cli

        page = Mock()
        runtime = Mock()
        runtime.chromium.connect_over_cdp.return_value.contexts = [Mock(pages=[page])]
        manager = MagicMock()
        manager.__enter__.return_value = runtime
        manager.__exit__.return_value = False
        playwright = ModuleType("playwright")
        sync_api = ModuleType("playwright.sync_api")
        sync_api.sync_playwright = Mock(return_value=manager)
        playwright.sync_api = sync_api
        fake_modules = {"playwright": playwright, "playwright.sync_api": sync_api}
        cleanup = subprocess.CalledProcessError(1, ["adb", "forward", "--remove"])
        primary = RuntimeError("original staged failure")
        with patch.dict(sys.modules, fake_modules), \
                patch.object(cli, "webview_port", return_value=12345), \
                patch.object(cli, "_adb", side_effect=["Status: ok", cleanup]), \
                redirect_stdout(io.StringIO()) as output, self.assertRaises(RuntimeError) as failed:
            with cli.apk_webview("emulator-5566") as actual:
                self.assertIs(page, actual)
                raise primary
        self.assertIs(primary, failed.exception)
        self.assertIn("failed_after_primary_failure", output.getvalue())
        with patch.dict(sys.modules, fake_modules), \
                patch.object(cli, "webview_port", return_value=12345), \
                patch.object(cli, "_adb", side_effect=["Status: ok", cleanup]), \
                self.assertRaises(subprocess.CalledProcessError) as failed_cleanup:
            with cli.apk_webview("emulator-5566") as actual:
                self.assertIs(page, actual)
        self.assertIs(cleanup, failed_cleanup.exception)

    def test_large_picker_uses_real_native_selection_and_streamed_original(self):
        source = (ROOT / "tools/android_staged_file_picker_acceptance.py").read_text(encoding="utf-8")
        self.assertIn("field.click()", source)
        self.assertIn("enter_fixture_folder(device, model, selected_name=NAME)", source)
        self.assertNotIn("set_input_files", source)
        self.assertIn("pause.click()", source)
        self.assertIn("page.reload(", source)
        self.assertIn('exact_response(r, "GET", item_url)', source)
        self.assertIn("response.body.getReader()", source)
        self.assertNotIn("response.arrayBuffer()", source)
        self.assertIn("page.add_init_script(script=_STAGE_RESPONSE_OBSERVER)", source)
        self.assertIn("_stage_response_json(page, first.value)", source)
        self.assertIn("_stage_response_json(page, resumed.value)", source)
        self.assertIn("_stage_finalize_receipt(page, completed.value,", source)
        self.assertIn("diagnostics=lambda: _diagnose_ambiguous_finalize(page, device, origin, serial, item_url)", source)
        self.assertIn("response.ok && item.test(url.pathname)", source)
        self.assertIn("(finalize.test(url.pathname) && method === 'POST')", source)
        self.assertNotIn(".value.json()", source)
        self.assertIn("size > 16384", source)
