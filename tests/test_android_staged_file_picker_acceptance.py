from __future__ import annotations

import hashlib
import io
from contextlib import redirect_stdout
import unittest
from pathlib import Path
from unittest.mock import Mock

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
        self.assertIn("SIMPLEOFFICE_ANDROID_VERIFY_STAGED_FILE_PICKER: ${{ steps.nfc-fallback.outputs.staged-file-picker }}", workflow)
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
