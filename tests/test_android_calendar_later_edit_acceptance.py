from contextlib import contextmanager, redirect_stdout
from datetime import date
from pathlib import Path
import io
import subprocess
from uuid import uuid4
import sys
import unittest
from unittest.mock import Mock, patch

from tools.android_calendar_later_edit_acceptance import (
    ANDROID_EDITED_TITLE, EXPORTED, REVOKED_CALENDAR_CONSENT, review_matches,
    verify_later_android_edit, verify_revoked_calendar,
)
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

        base_args = ["acceptance", "--serial", "emulator-5554", "--calendar-roundtrip-day", "2026-12-12"]
        def invoke_fixture(argv, **kwargs):
            self.assertTrue(kwargs["check"])
            stage = argv[-2]
            order.append(stage)
            if stage == "mutate-android" and reject_mutation:
                raise subprocess.CalledProcessError(1, ["synthetic fixture"])

        for reject_mutation, content_insets in (
            (False, False), (True, False), (False, True), (True, True),
        ):
            with self.subTest(reject_mutation=reject_mutation, content_insets=content_insets):
                args = base_args + (["--content-insets"] if content_insets else [])
                order.clear()
                output = io.StringIO()
                with (patch("sys.argv", args), patch.object(runner, "_adb", return_value="ranchu"),
                      patch.object(runner, "apk_webview", webview), patch.object(runner, "verify"),
                      patch.object(runner, "verify_content_insets",
                            side_effect=lambda _, serial: order.append(("insets", serial))),
                      patch("tools.android_calendar_roundtrip_acceptance.CalendarRoundtrip") as flow,
                      patch.object(runner.subprocess, "run", side_effect=invoke_fixture),
                      patch("tools.android_calendar_later_edit_acceptance.verify_later_android_edit",
                            side_effect=lambda _, identity: order.append(f"same event {identity}") or "office-id"),
                      patch("tools.android_calendar_later_edit_acceptance.verify_revoked_calendar",
                            side_effect=lambda serial, day, office_id, *_: order.append(
                                (serial, day.isoformat(), office_id))),
                      redirect_stdout(output)):
                    flow.return_value.verify.return_value = "13"
                    if reject_mutation:
                        with self.assertRaises(subprocess.CalledProcessError):
                            runner.main()
                    else:
                        runner.main()
                expected = ["open"]
                if content_insets:
                    expected.append(("insets", "emulator-5554"))
                expected += ["close", "verify-exported", "mutate-android"]
                if not reject_mutation:
                    expected += ["open", "same event 13", "close", "verify-android-edited",
                                 ("emulator-5554", "2026-12-12", "office-id")]
                self.assertEqual(order, expected)
                self.assertEqual("simpleoffice_calendar_later_android_edit=pass" in output.getvalue(),
                                 not reject_mutation)
                self.assertEqual("simpleoffice_calendar_permission_revocation=pass" in output.getvalue(),
                                 not reject_mutation)

    def test_calendar_revocation_leaves_confirmed_event_and_source_permissions_unchanged(self):
        day, identity = date(2026, 12, 12), str(uuid4())
        device, page = Mock(), Mock()
        all_denied = "\n".join(f"android.permission.{k}: granted=false" for k in SOURCE_GRANTS)
        calendar_granted = all_denied.replace("_CALENDAR: granted=false", "_CALENDAR: granted=true")
        device.adb.side_effect = ("ranchu", calendar_granted, "", "", "", all_denied, "", all_denied, all_denied)

        @contextmanager
        def webview(serial):
            self.assertEqual("emulator-5554", serial)
            self.assertIn(("shell", "am", "force-stop", APP), [call.args for call in device.adb.call_args_list])
            yield page

        with (patch("tools.android_calendar_later_edit_acceptance.CalendarRoundtrip") as flow,
              patch("tools.android_calendar_later_edit_acceptance.current_office_appointment",
                    return_value=identity) as event):
            verify_revoked_calendar("emulator-5554", day, identity, webview, device)
        self.assertEqual(
            [("shell", "pm", "revoke", "--user", "0", APP, "android.permission." + permission)
             for permission in ("WRITE_CALENDAR", "READ_CALENDAR")],
            [entry.args for entry in device.adb.call_args_list if entry.args[:2] == ("shell", "pm")],
        )
        flow.assert_called_once_with(page, device, day)
        flow.return_value.go_to_sources.assert_called_once()
        flow.return_value.start_import.assert_called_once()
        flow.return_value.node.assert_called_once_with(
            "message", "revoked calendar access instead of a native preview", *REVOKED_CALENDAR_CONSENT,
        )
        flow.return_value.click.assert_not_called()
        event.assert_called_once_with(page, day=day, title=ANDROID_EDITED_TITLE)

    def test_calendar_revocation_rejects_regrant_during_final_read_and_replaced_identity(self):
        day, identity = date(2026, 12, 12), str(uuid4())
        all_denied = "\n".join(f"android.permission.{k}: granted=false" for k in SOURCE_GRANTS)
        calendar_granted = all_denied.replace("_CALENDAR: granted=false", "_CALENDAR: granted=true")
        for regrant, replacement, message in (
            (True, False, "remain ungranted"),
            (False, True, "appointment changed"),
        ):
            with self.subTest(regrant=regrant, replacement=replacement):
                device, page = Mock(), Mock()
                final_grants = all_denied.replace("READ_CALENDAR: granted=false", "READ_CALENDAR: granted=true")
                device.adb.side_effect = (
                    "ranchu", calendar_granted, "", "", "", all_denied, "", all_denied,
                    final_grants if regrant else all_denied,
                )

                @contextmanager
                def webview(serial):
                    yield page

                with (patch("tools.android_calendar_later_edit_acceptance.CalendarRoundtrip"),
                      patch("tools.android_calendar_later_edit_acceptance.current_office_appointment",
                            return_value=str(uuid4()) if replacement else identity)):
                    with self.assertRaisesRegex(AssertionError, message):
                        verify_revoked_calendar("emulator-5554", day, identity, webview, device)

    def test_calendar_revocation_never_touches_a_physical_device_or_unexpected_grants(self):
        day, identity = date(2026, 12, 12), str(uuid4())
        for serial, hw, granted in [
            ("phone", "ranchu", {"READ_CALENDAR", "WRITE_CALENDAR"}),
            ("emulator-5554", "hardware", {"READ_CALENDAR", "WRITE_CALENDAR"}),
            ("emulator-5554", "ranchu", {"READ_CALENDAR"}),
            ("emulator-5554", "ranchu", {"READ_CALENDAR", "WRITE_CALENDAR", "READ_CONTACTS"}),
        ]:
            with self.subTest(serial=serial, hw=hw, granted=granted):
                device, webview = Mock(), Mock()
                flags = "\n".join(f"android.permission.{k}: granted={str(k in granted).lower()}"
                                  for k in SOURCE_GRANTS)
                device.adb.side_effect = (hw, flags)
                with self.assertRaises(AssertionError):
                    verify_revoked_calendar(serial, day, identity, webview, device)
                self.assertFalse(any(entry.args[:2] == ("shell", "pm") for entry in device.adb.call_args_list))
                webview.assert_not_called()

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
