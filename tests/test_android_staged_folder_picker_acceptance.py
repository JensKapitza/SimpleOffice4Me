from __future__ import annotations

import hashlib
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from tools.android_staged_folder_picker_acceptance import (
    DIRECTORY, LARGE_NAME, LARGE_SHA, MIB, PATHS, SIZE, SMALL,
    _require_disposable, _rows_by_id, _seed, _stage_advertised, fixture_parts, new_originals,
)


def link(identifier):
    return f"/documents/{identifier}/preview"


class NativeStagedFolderPickerHelperTests(unittest.TestCase):
    def test_exact_mixed_fixture_and_bounded_stream(self):
        digest = hashlib.sha256()
        total = 0
        for part in fixture_parts():
            self.assertTrue(0 < len(part) <= MIB)
            self.assertEqual(part, bytes([55]) * len(part))
            total += len(part)
            digest.update(part)
        self.assertEqual(269_484_049, total)
        self.assertEqual(LARGE_SHA, digest.hexdigest())
        self.assertEqual([7, 11], list(map(len, SMALL.values())))
        self.assertEqual(["a-before.txt", LARGE_NAME, "z-after.txt"], sorted((*SMALL, LARGE_NAME)))

    def test_guard_rejects_non_ci_or_wrong_serial_before_adb(self):
        device = Mock()
        with patch.dict("os.environ", {"GITHUB_ACTIONS": "false"}):
            with self.assertRaises(AssertionError):
                _seed(device, "emulator-5574")
        with patch.dict("os.environ", {"GITHUB_ACTIONS": "true"}):
            with self.assertRaises(AssertionError):
                _seed(device, "physical-123")
        device.adb.assert_not_called()

    def test_guard_requires_emulator_hardware_and_exact_avd(self):
        device = Mock()
        with patch.dict("os.environ", {"GITHUB_ACTIONS": "true", "SIMPLEOFFICE_ANDROID_STAGED_FOLDER_SERIAL": "emulator-5574"}):
            device.adb.return_value = "not-emulator"
            with self.assertRaises(AssertionError):
                _seed(device, "emulator-5574")
            device.adb.assert_called_once_with("shell", "getprop", "ro.hardware")
            device.reset_mock()
            device.adb.side_effect = ["ranchu", "different-avd"]
            with self.assertRaises(AssertionError):
                _seed(device, "emulator-5574")
            self.assertEqual(2, device.adb.call_count)
            device.reset_mock()
            device.adb.side_effect = ["ranchu", "simpleoffice-staged-folder-picker"]
            _require_disposable(device, "emulator-5574")
            self.assertEqual(2, device.adb.call_count)

    def test_dedicated_folder_dispatch_isolated_from_single_and_all_other_controls(self):
        from tools import android_nfc_fallback_acceptance as cli

        page, device = object(), object()
        @contextmanager
        def webview(serial):
            self.assertEqual("emulator-5574", serial)
            yield page

        env = {"GITHUB_ACTIONS": "true", "SIMPLEOFFICE_ANDROID_STAGED_FOLDER_SERIAL": "emulator-5574"}
        argv = ["acceptance", "--serial", "emulator-5574", "--staged-folder-picker"]
        with patch.dict(os.environ, env), patch.object(sys, "argv", argv), \
                patch.object(cli, "_adb", side_effect=["ranchu", "simpleoffice-staged-folder-picker"]) as adb, \
                patch.object(cli, "apk_webview", side_effect=webview), \
                patch.object(cli, "NativeSourceDevice", return_value=device), \
                patch.object(cli, "verify") as nfc, \
                patch("tools.android_staged_file_picker_acceptance.verify_staged_single_import") as single, \
                patch("tools.android_staged_folder_picker_acceptance.verify_staged_folder_import") as folder:
            cli.main()
            self.assertEqual(2, adb.call_count)
            adb.assert_any_call("shell", "getprop", "ro.hardware", serial="emulator-5574")
            adb.assert_any_call("shell", "getprop", "ro.boot.qemu.avd_name", serial="emulator-5574")
            nfc.assert_called_once_with(page)
            folder.assert_called_once_with(page, device, cli.ORIGIN, "emulator-5574")
            single.assert_not_called()
        for bad in (argv + ["--folder-picker"], argv + ["--staged-file-picker-only"],
                    ["acceptance", "--serial", "emulator-5566", "--staged-folder-picker"]):
            with patch.dict(os.environ, env), patch.object(sys, "argv", bad), \
                    patch.object(cli, "_adb") as adb, patch.object(cli, "apk_webview") as browser:
                with self.assertRaises(SystemExit):
                    cli.main()
                adb.assert_not_called()
                browser.assert_not_called()

        with patch.dict(os.environ, env), patch.object(sys, "argv", argv), \
                patch.object(cli, "_adb", side_effect=["ranchu", "other-avd"]), patch.object(cli, "apk_webview") as browser:
            with self.assertRaises(SystemExit):
                cli.main()
            browser.assert_not_called()
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true", "SIMPLEOFFICE_ANDROID_STAGED_FOLDER_SERIAL": ""}), \
                patch.object(sys, "argv", argv), patch.object(cli, "_adb") as adb:
            with self.assertRaises(SystemExit):
                cli.main()
            adb.assert_not_called()

    def test_dedicated_folder_shell_refuses_mixed_or_explicit_serial_before_device_access(self):
        runner = Path(__file__).resolve().parents[1] / "tools/run_android_nfc_fallback_acceptance.sh"
        with tempfile.TemporaryDirectory() as tmp:
            apk = Path(tmp) / "fixture.apk"
            apk.touch()
            common = {"SIMPLEOFFICE_ANDROID_VERIFY_STAGED_FOLDER_PICKER": "true"}
            for argv, extras in (
                ([str(apk)], {"GITHUB_ACTIONS": "false"}),
                ([str(apk), "emulator-5574"], {"GITHUB_ACTIONS": "true"}),
                ([str(apk)], {"GITHUB_ACTIONS": "true", "SIMPLEOFFICE_ANDROID_VERIFY_STAGED_FILE_PICKER": "true"}),
                ([str(apk)], {"GITHUB_ACTIONS": "true", "SIMPLEOFFICE_ANDROID_VERIFY_FOLDER_PICKER": "true"}),
            ):
                with self.subTest(argv=argv, extras=extras):
                    result = subprocess.run(["bash", str(runner), *argv], env={
                        "PATH": os.environ["PATH"], **common, **extras,
                    }, capture_output=True, text=True, timeout=5, check=False)
                    self.assertEqual(2, result.returncode)
                    self.assertRegex(result.stderr, "newly provisioned disposable CI emulator|cannot share other emulator fixtures")

    def test_stage_route_cap_contract(self):
        route = "/documents/upload/folder-staging"
        for valid in ("0", str(SIZE), str((1 << 53) - 1)):
            self.assertTrue(_stage_advertised(route, valid))
        for invalid in (None, "", "-1", "00", str(SIZE - 1), str(1 << 53), "9" * 100, "1e9"):
            self.assertFalse(_stage_advertised(route, invalid))
        self.assertFalse(_stage_advertised("/documents/upload/staging", "0"))
        self.assertFalse(_stage_advertised("https://elsewhere.test/documents/upload/folder-staging", "0"))

    def test_named_folder_uses_visible_system_controls_without_default_mutation(self):
        from tools.android_folder_picker_acceptance import TEST_DIRECTORY, pick_fixture_folder
        def node(**values):
            return {"package": "com.google.android.documentsui", "enabled": "true", **values}
        for directory in (DIRECTORY, TEST_DIRECTORY):
            device = Mock()
            nodes = [node(text="Documents"), node(text=directory), node(text="Use this folder"),
                     node(text="Allow", **{"resource-id": "android:id/button1"})]
            device.nodes.return_value = []
            def wait(predicate, _label):
                selected = nodes[device.click.call_count]
                self.assertTrue(predicate(selected))
                self.assertFalse(predicate({**selected, "package": "de.simpleoffice4me.android"}))
                return selected
            device.wait_node.side_effect = wait
            if directory == DIRECTORY:
                pick_fixture_folder(device, "", directory=directory)
            else:
                pick_fixture_folder(device, "")
            self.assertEqual(nodes, [call.args[0] for call in device.click.call_args_list])
            device.adb.assert_not_called()

    def test_exact_three_new_ids_path_and_existing_baseline(self):
        before = [("old/fixture.txt", link("a" * 32))]
        additions = [(path, link(identifier * 32)) for path, identifier in zip(sorted(PATHS), "bcd")]
        after = before + additions
        self.assertEqual(dict(additions), new_originals(before, after))
        for invalid in (
            additions, before + additions[:2], after + [("unexpected/x.txt", link("e" * 32))],
            before + [(f"{DIRECTORY}/wrong.bin", additions[0][1]), *additions[1:]],
            before + [(additions[0][0], additions[1][1]), *additions[1:]],
            [("old/renamed.txt", before[0][1]), *additions],
        ):
            with self.subTest(count=len(invalid)), self.assertRaises(AssertionError):
                new_originals(before, invalid)

    def test_original_link_must_be_exact_relative_identity(self):
        for href in (
            "https://example.test" + link("a" * 32), "//example.test" + link("a" * 32),
            link("a" * 32) + "?download=1", "/documents/elsewhere/preview", "/documents/" + "a" * 32,
        ):
            with self.subTest(href=href), self.assertRaises(AssertionError):
                _rows_by_id([("folder/file.txt", href)])
        identifier = "12345678-1234-1234-1234-123456789abc"
        with self.assertRaises(AssertionError):
            _rows_by_id([("folder/one.txt", link(identifier)),
                         ("folder/two.txt", link(identifier.replace("-", "")))])


if __name__ == "__main__":
    unittest.main()
