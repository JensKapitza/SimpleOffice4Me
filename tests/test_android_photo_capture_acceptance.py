"""Exercise Android gallery dismissal without sending Back into SimpleOffice."""
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import android_photo_capture_acceptance as photo


def focus(package):
    return "  mCurrentFocus=Window{f01 u0 " + package + "/.Activity}"


class GalleryDismissalTests(unittest.TestCase):
    def run_cancel(self, sequence):
        windows = iter(sequence)
        pressed = []

        def adb(*args, **kwargs):
            if args == ("shell", "dumpsys", "window", "displays"):
                return next(windows)
            self.assertEqual(args, ("shell", "input", "keyevent", "KEYCODE_BACK"))
            pressed.append(args)
            return ""

        with patch.object(photo, "_adb", side_effect=adb), patch.object(photo.time, "sleep"):
            photo.cancel_gallery("emulator-5554")
        return len(pressed)

    def test_nested_picker_can_require_multiple_back_presses(self):
        picker = focus("com.google.android.documentsui")
        self.assertEqual(self.run_cancel([picker, picker, focus(photo.APP)]), 2)

    def test_does_not_press_back_in_transition_or_after_return(self):
        self.assertEqual(self.run_cancel(["mCurrentFocus=null", focus(photo.APP)]), 0)

    def test_stale_focused_app_does_not_override_real_window(self):
        snapshot = "mFocusedApp=ActivityRecord{f02 " + photo.APP + "/.Activity}\n"
        snapshot += focus("com.google.android.photopicker")
        self.assertEqual(photo.focused_package(snapshot), "com.google.android.photopicker")

    def test_waits_for_confirmed_picker_focus_in_display_dump(self):
        stale = "WINDOW MANAGER DISPLAY CONTENTS\nmFocusedApp=ActivityRecord{f02 " + photo.APP + "/.Activity}"
        picker = "WINDOW MANAGER DISPLAY CONTENTS\n" + focus("com.google.android.documentsui")
        self.assertEqual(self.run_cancel([stale, focus("com.android.systemui"), picker, focus(photo.APP)]), 1)

    def test_stuck_picker_is_bounded(self):
        ticks = iter([0, 0, 1, 2, 3, 4, 5, 6, 31])
        with patch.object(photo, "_adb", side_effect=lambda *a, **k:
                          focus("com.google.android.documentsui") if a[1] == "dumpsys" else "") as adb, \
                patch.object(photo.time, "monotonic", side_effect=lambda: next(ticks)), \
                patch.object(photo.time, "sleep"):
            with self.assertRaisesRegex(AssertionError, "Back presses: 6"):
                photo.cancel_gallery("emulator-5554")
        self.assertEqual(sum(call.args[1] == "input" for call in adb.call_args_list), 6)


class SnapshotCameraControlTests(unittest.TestCase):
    node = ('<node package="camera" enabled="true" clickable="true"'
            ' resource-id="camera:id/shutter_button" bounds="[10,40][30,60]"/>')

    def test_exact_system_control_has_center(self):
        self.assertEqual(photo.camera_button_center(f"<hierarchy>{self.node}</hierarchy>", "camera",
                                                   photo.SHUTTER_IDS), (20, 50))

    def test_rejects_disabled_foreign_ambiguous_or_malformed_control(self):
        for nodes in (self.node.replace('enabled="true"', 'enabled="false"'),
                      self.node.replace('package="camera"', 'package="app"'),
                      self.node.replace('[30,60]', '[10,60]'), self.node * 2, "<node"):
            with self.subTest(nodes=nodes):
                self.assertIsNone(photo.camera_button_center(f"<hierarchy>{nodes}</hierarchy>", "camera",
                                                            photo.SHUTTER_IDS))

    def test_focus_change_after_dump_does_not_tap_other_app(self):
        focus = iter(["camera", "app", "app"])
        ticks = iter([0, 0, 1, 31])
        with patch.object(photo, "_adb", return_value=f"<hierarchy>{self.node}</hierarchy>") as adb, \
                patch.object(photo.time, "monotonic", side_effect=lambda: next(ticks)), \
                patch.object(photo.time, "sleep"):
            with self.assertRaisesRegex(AssertionError, "uniquely clickable"):
                photo.tap_camera_control("emulator-5554", lambda: next(focus), {"camera"}, photo.SHUTTER_IDS)
        self.assertNotIn("input", [call.args[1] for call in adb.call_args_list])

    def test_refuses_real_usb_device_before_any_action(self):
        with patch.object(photo, "_adb") as adb:
            with self.assertRaisesRegex(AssertionError, "disposable"):
                photo.verify_snapshot_save(None, "device-real", {"camera"}, [])
            adb.assert_not_called()


    def test_refuses_doctype_and_over_budget_hierarchy_before_tap(self):
        ordinary = f"<hierarchy>{self.node}</hierarchy>"
        self.assertIsNone(photo.camera_button_center(
            "<!DOCTYPE hierarchy>" + ordinary, "camera", photo.SHUTTER_IDS))
        with patch.object(photo, "MAX_CAMERA_UI_DUMP_CHARS", len(ordinary) - 1, create=True):
            self.assertIsNone(photo.camera_button_center(ordinary, "camera", photo.SHUTTER_IDS))

class SnapshotLifecycleContractTests(unittest.TestCase):
    def test_camera_result_is_delivered_after_the_local_webview_resumes(self):
        java = Path(__file__).resolve().parents[1] / "android/apk/app/src/main/java/de/simpleoffice4me/android"
        activity = (java / "MainActivity.java").read_text(encoding="utf-8")
        capture = (java / "AndroidPhotoCapture.java").read_text(encoding="utf-8")
        result = activity.split("if (requestCode == AndroidPhotoCapture.CAPTURE_REQUEST)", 1)[1]
        result = result.split("if (requestCode == FILE_CHOOSER_REQUEST)", 1)[0]
        self.assertIn("photoCapture.recordActivityResult(resultCode);", result)
        self.assertNotIn("localPageVisible", result)
        resume = activity.split("protected void onResume()", 1)[1].split("protected void onStop()", 1)[0]
        before, delivery = resume.split("photoCapture.deliverOnResume(", 1)
        self.assertIn("localPageVisible = isLocalUrl(webView.getUrl())", before)
        self.assertIn("navigateToPendingIntent", before)
        self.assertIn("bundledBackendReady && !mainFrameLoadFailed", delivery)
        self.assertIn("AndroidPhotoCapture.isPhotoCapturePage(webView.getUrl())", delivery)
        cancel = capture.split("void cancel()", 1)[1].split("private void fail(", 1)[0]
        self.assertIn("pendingResult = null;", cancel)
        self.assertIn("activity.revokeUriPermission(output, GRANTS)", cancel)



class SnapshotGalleryTests(unittest.TestCase):
    def test_gallery_proves_exactly_one_new_document_after_reload(self):
        old = ["/documents/first"]
        self.assertEqual(photo.new_gallery_document(old, ["/documents/new-one", *old]), "/documents/new-one")
        for after in (old, ["/documents/new-one"], [*old, "/documents/a", "/documents/b"],
                      [*old, "/documents/new-one", "/documents/new-one"], [*old, "/documents/x?bad=1"]):
            with self.subTest(after=after), self.assertRaises(AssertionError):
                photo.new_gallery_document(old, after)

class SharedAndroidSmokeOrderTests(unittest.TestCase):
    def run_smoke(self, *flags):
        import sys
        from contextlib import contextmanager, redirect_stdout
        from io import StringIO
        from types import SimpleNamespace
        from tools import android_nfc_fallback_acceptance as smoke

        calls, openings = [], []
        picker = SimpleNamespace(
            verify_selection=lambda *args: calls.append("folder-select"),
            verify_restored_import=lambda *args: calls.append("folder-restore"),
            verify_single_import=lambda *args: calls.append("folder-import"),
        )
        serial = "emulator-5554"

        @contextmanager
        def webview(device_serial):
            self.assertEqual(serial, device_serial)
            openings.append(device_serial)
            yield object()

        with patch.object(sys, "argv", ["smoke", "--serial", serial, *flags]), \
                patch.dict(sys.modules, {"tools.android_folder_picker_acceptance": picker}), \
                patch.object(smoke, "_adb", return_value="ranchu"), \
                patch.object(smoke, "apk_webview", webview), \
                patch.object(smoke, "verify", side_effect=lambda *args: calls.append("nfc")), \
                patch.object(smoke, "verify_content_insets",
                             side_effect=lambda _, device_serial: calls.append(("insets", device_serial))), \
                patch.object(photo, "verify", side_effect=lambda *args: calls.append("photo-save")), \
                redirect_stdout(StringIO()):
            smoke.main()
        expected_openings = [serial]
        if "--folder-picker" in flags:
            expected_openings.append(serial)
        self.assertEqual(expected_openings, openings)
        return calls

    def test_persistent_camera_waits_until_folder_checks_finish(self):
        self.assertEqual(self.run_smoke("--photo-capture", "--folder-picker"),
                         ["nfc", "folder-select", "folder-restore", "folder-import", "photo-save"])

    def test_camera_only_runs_once_and_folder_only_does_not_run_it(self):
        self.assertEqual(self.run_smoke("--photo-capture"), ["nfc", "photo-save"])
        self.assertEqual(self.run_smoke("--folder-picker"),
                         ["nfc", "folder-select", "folder-restore", "folder-import"])

    def test_content_insets_only_measure_during_first_webview(self):
        self.assertEqual(self.run_smoke("--content-insets", "--photo-capture", "--folder-picker"),
                         ["nfc", ("insets", "emulator-5554"),
                          "folder-select", "folder-restore", "folder-import", "photo-save"])
