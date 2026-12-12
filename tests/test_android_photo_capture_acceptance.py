"""Exercise Android gallery dismissal without sending Back into SimpleOffice."""
import unittest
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
