from contextlib import contextmanager, redirect_stdout
from datetime import date
from pathlib import Path
import io
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

from tools.android_calendar_later_edit_acceptance import ANDROID_EDITED_TITLE, EXPORTED, review_matches, verify_later_android_edit
from tools.android_device_source_dialog_acceptance import APP, SOURCE_GRANTS
from tools import android_nfc_fallback_acceptance as runner


class AndroidCalendarLaterEditAcceptanceTests(unittest.TestCase):
    def test_host_calendar_and_archive_checks_run_without_playwright(self):
        probe = """
import builtins
original_import = builtins.__import__
def without_playwright(name, *args, **kwargs):
    if name.partition(".")[0] == "playwright":
        raise ModuleNotFoundError("Playwright is not installed", name="playwright")
    return original_import(name, *args, **kwargs)
builtins.__import__ = without_playwright
import tests.test_android_calendar_later_edit_acceptance
import unittest
from tests.test_android_apk_build_matrix import AndroidArchiveWebviewReadinessTest
suite = unittest.defaultTestLoader.loadTestsFromTestCase(AndroidArchiveWebviewReadinessTest)
expected = suite.countTestCases()
result = unittest.TextTestRunner().run(suite)
assert result.wasSuccessful() and not result.skipped and result.testsRun == expected
"""
        subprocess.run([sys.executable, "-c", probe], check=True, timeout=10)

    def test_later_calendar_fixture_selects_one_exact_row_on_the_collection_uri(self):
        fixture = Path("android/apk/app/src/androidTest/java/de/simpleoffice4me/android/AndroidCalendarRoundtripFixture.java")
        mutation = fixture.read_text(encoding="utf-8").split("int changed = resolver.update", 1)[1]
        update = mutation.split(";", 1)[0]
        self.assertIn("(Events.CONTENT_URI, edit,", update)
        self.assertNotIn("withAppendedId", update)
        for column in ("Events._ID", "Events.CALENDAR_ID", "Events.TITLE"):
            self.assertIn(column, update)
        self.assertIn("Long.toString(picked.event()), Long.toString(picked.calendar()), CHANGED", update)
        self.assertIn("require(changed == 1", mutation)

    def test_instrumentation_runs_outside_webview_and_relaunches_with_the_same_identity(self):
        order = []

        @contextmanager
        def webview(serial):
            self.assertEqual(serial, "emulator-5554")
            order.append("open")
            try:
                yield Mock()
            finally:
                order.append("close")

        args = ["acceptance", "--serial", "emulator-5554", "--calendar-roundtrip-day", "2026-12-12"]
        def invoke_fixture(argv, **kwargs):
            self.assertTrue(kwargs["check"])
            stage = argv[-2]
            order.append(stage)
            if stage == "mutate-android" and reject_mutation:
                raise subprocess.CalledProcessError(1, ["synthetic fixture"])

        for reject_mutation in (False, True):
            with self.subTest(reject_mutation=reject_mutation):
                order.clear()
                output = io.StringIO()
                with (patch("sys.argv", args), patch.object(runner, "_adb", return_value="ranchu"),
                      patch.object(runner, "apk_webview", webview), patch.object(runner, "verify"),
                      patch("tools.android_calendar_roundtrip_acceptance.CalendarRoundtrip") as flow,
                      patch.object(runner.subprocess, "run", side_effect=invoke_fixture),
                      patch("tools.android_calendar_later_edit_acceptance.verify_later_android_edit",
                            side_effect=lambda _, identity: order.append(f"same event {identity}")),
                      redirect_stdout(output)):
                    flow.return_value.verify.return_value = "13"
                    if reject_mutation:
                        with self.assertRaises(subprocess.CalledProcessError):
                            runner.main()
                    else:
                        runner.main()
                expected = ["open", "close", "verify-exported", "mutate-android"]
                if not reject_mutation:
                    expected += ["open", "same event 13", "close", "verify-android-edited"]
                self.assertEqual(order, expected)
                self.assertEqual("simpleoffice_calendar_later_android_edit=pass" in output.getvalue(),
                                 not reject_mutation)

    def test_title_only_preview_rejects_foreign_row_and_unreviewed_fields(self):
        node = {
            "package": APP, "resource-id": "android:id/message",
            "text": f"{ANDROID_EDITED_TITLE} · #13\n→ Persönlich\n\n"
                    "Nur diese Felder im verknüpften SimpleOffice-Termin ändern sich. Android bleibt unverändert.\n"
                    f"Titel: {ANDROID_EDITED_TITLE}",
        }
        self.assertTrue(review_matches(node, "13"))
        self.assertFalse(review_matches(node, "14"))
        self.assertFalse(review_matches({**node, "text": node["text"] + "\nOrt: anderes Zimmer"}, "13"))
        self.assertFalse(review_matches({**node, "package": "another.app"}, "13"))

    def test_cancel_checks_the_existing_office_title_before_the_only_commit(self):
        day = date(2026, 12, 12)
        flow = Mock(day=day)
        flow.preview.return_value = "13"
        grants = "\n".join(f"android.permission.{k}: granted={str(k.endswith('_CALENDAR')).lower()}"
                           for k in SOURCE_GRANTS)
        flow.device.adb.side_effect = ("ranchu", grants, grants)
        with patch("tools.android_calendar_later_edit_acceptance.current_office_appointment",
                   side_effect=["same-appointment"] * 3) as observe:
            result = verify_later_android_edit(flow, "13")
        self.assertEqual("same-appointment", result)
        self.assertEqual([EXPORTED, EXPORTED, ANDROID_EDITED_TITLE],
                         [entry.kwargs["title"] for entry in observe.call_args_list])
        self.assertEqual(2, flow.choose_scope.call_count)
        self.assertEqual(2, flow.close.call_count)
        commits = [entry for entry in flow.click.call_args_list if entry.args[0] == "button1"]
        self.assertEqual(2, len(commits))
        self.assertIn("Apply to SimpleOffice", commits[0].args)
        self.assertIn("Show appointments again", commits[1].args)
        self.assertEqual({"linked": True, "synced": True}, flow.preview.call_args.kwargs)

    def test_a_replacement_android_id_cannot_be_confirmed(self):
        flow = Mock(day=date(2026, 12, 12))
        flow.preview.return_value = "14"
        grants = "\n".join(f"android.permission.{k}: granted={str(k.endswith('_CALENDAR')).lower()}"
                           for k in SOURCE_GRANTS)
        flow.device.adb.side_effect = ["ranchu", grants]
        with patch("tools.android_calendar_later_edit_acceptance.current_office_appointment",
                   return_value="same-appointment"):
            with self.assertRaisesRegex(AssertionError, "already-linked"):
                verify_later_android_edit(flow, "13")
        flow.click.assert_not_called()
