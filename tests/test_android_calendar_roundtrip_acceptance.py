import os
import subprocess
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tools.android_calendar_roundtrip_acceptance import (
    DESTINATION, DUPLICATE_IMPORT_HINTS, EDITED, EXPORTED, INITIAL, OTHER, PICKED, CalendarRoundtrip,
    _calendar_export_review, _calendar_preview_id,
)
from tools.android_device_source_dialog_acceptance import APP, IMPORT_CONSENT, PAGE, SOURCE_GRANTS

DAY = date(2026, 12, 12)


def node(resource, text):
    return {"package": APP, "resource-id": f"android:id/{resource}", "enabled": "true", "text": text}


def review_row(title=INITIAL, linked=False, synced=False):
    count = "New: 0 · Already linked: 1" if linked else "New: 1 · Already linked: 0"
    stamp = "\n  Same on both sides" if synced else ""
    return node("message", f"{PICKED}\n→ {DESTINATION}\n{DUPLICATE_IMPORT_HINTS[0]}\n"
                f"{count}\n{DAY} · {title} · #13{stamp}")


def approval():
    return node("message", f"{INITIAL} · #13\n→ {PICKED}\nTitle:\nAndroid: {INITIAL}\nSimpleOffice: {EXPORTED}")


def allow():
    return {"package": "com.android.permissioncontroller", "enabled": "true",
            "resource-id": "com.android.permissioncontroller:id/permission_allow_button"}


class CalendarAcceptanceTests(unittest.TestCase):
    def test_calendar_job_uses_a_separate_emulator_and_provider_readback(self):
        workflow = Path(".github/workflows/android-apk-build.yml").read_text()
        calendar_step = workflow.split("name: Verify native calendar return on an isolated fresh emulator", 1)[1]
        calendar_step = calendar_step.split("- name:", 1)[0]
        self.assertIn("steps.nfc-fallback.outputs.calendar-roundtrip == 'true'", calendar_step)
        self.assertIn("SIMPLEOFFICE_ANDROID_CALENDAR_ROUNDTRIP_TEST_APK", calendar_step)
        self.assertNotIn("SIMPLEOFFICE_ANDROID_CONTACT_PREVIEW_TEST_APK", calendar_step)
        runner = Path("tools/run_android_nfc_fallback_acceptance.sh").read_text()
        self.assertIn('[[ -z "$contact_preview_apk" && -z "$serial"', runner)
        seed = runner.index('run_android_calendar_roundtrip_fixture.sh "$serial" seed')
        launch = runner.index('timeout "$acceptance_timeout" python -m tools.android_nfc_fallback_acceptance')
        self.assertLess(seed, launch)
        script = Path("tools/android_nfc_fallback_acceptance.py").read_text()
        steps = ('identity = CalendarRoundtrip', 'fixture("verify-exported")', 'fixture("mutate-android")',
                 'with apk_webview(serial) as page:', 'office_id = verify_later_android_edit(',
                 'fixture("verify-android-edited")', 'verify_revoked_calendar(serial,',
                 'simpleoffice_calendar_permission_revocation=pass')
        cursor = script.index("def main():")
        for step in steps:
            cursor = script.index(step, cursor) + len(step)

    def test_fixture_uses_target_private_storage_and_resolves_persisted_calendar(self):
        src = Path("android/apk/app/src/androidTest/java/de/simpleoffice4me/android")
        fixture = (src / "AndroidCalendarRoundtripFixture.java").read_text()
        instrumentation = (src / "ManagedContactsProviderAcceptance.java").read_text()
        self.assertIn('target.getSharedPreferences("calendar-roundtrip-acceptance", Context.MODE_PRIVATE)', fixture)
        self.assertNotIn("test.getSharedPreferences", fixture)
        self.assertIn("AndroidCalendarRoundtripFixture.run(getTargetContext(), getUiAutomation(),", instrumentation)
        self.assertIn("awaitLocalCalendarFixture(resolver, returnedId, name)", fixture)
        self.assertIn("verify(resolver, unrelated, UNRELATED, TITLE, start, end)", fixture)

    def test_fixture_reports_only_one_allowlisted_code_location(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = Path(directory) / "adb"
            fake.write_text(
                '#!/bin/bash\n'
                'case "$*" in\n'
                '  *ro.hardware) echo ranchu ;;\n'
                '  *list[[:space:]]instrumentation*) echo "instrumentation:de.simpleoffice4me.android.test/'
                'de.simpleoffice4me.android.ManagedContactsProviderAcceptance (target=de.simpleoffice4me.android)" ;;\n'
                '  *instrument*) printf "%s\\n" "$FIXTURE_RESULT"; exit "$FIXTURE_STATUS" ;;\n'
                '  *) exit 91 ;;\n'
                'esac\n',
                encoding="utf-8",
            )
            fake.chmod(0o700)
            for status, diagnostics, expected in (
                ("0", "AssertionError:create:71", "failed at seed (AssertionError:create:71)"),
                ("0", "/private/unrelated-data", "fixture failed at seed"),
                ("0", "AssertionError:create:71\nINSTRUMENTATION_RESULT: "
                      "simpleoffice_calendar_roundtrip_diagnostic=IllegalStateException:run:52", "fixture failed at seed"),
                ("2", "AssertionError:create:71", "fixture command failed at seed"),
            ):
                with self.subTest(status=status, expected=expected):
                    fixture_result = (
                        f"INSTRUMENTATION_RESULT: simpleoffice_calendar_roundtrip_diagnostic={diagnostics}\n"
                        "INSTRUMENTATION_CODE: 0\nINSTRUMENTATION_RESULT: private=must-not-log"
                    )
                    output = subprocess.run(
                        ["bash", "tools/run_android_calendar_roundtrip_fixture.sh", "emulator-5564", "seed", str(DAY)],
                        env={**os.environ, "PATH": f"{directory}:{os.environ['PATH']}",
                             "FIXTURE_RESULT": fixture_result, "FIXTURE_STATUS": status},
                        capture_output=True, encoding="utf-8", check=False,
                    )
                    self.assertEqual(1, output.returncode)
                    self.assertIn(expected, output.stderr)
                    self.assertNotIn("private", output.stderr)
                    if expected.endswith("seed"):
                        self.assertNotIn("AssertionError", output.stderr)

    def test_preview_and_write_approval_are_bound_to_actual_choice_and_identity(self):
        self.assertEqual("13", _calendar_preview_id(review_row(), DAY, INITIAL, linked=False))
        self.assertIsNone(_calendar_preview_id(review_row(), DAY, INITIAL, linked=True))
        self.assertIsNone(_calendar_preview_id(review_row(linked=True), DAY, INITIAL, linked=True, synced=True))
        self.assertEqual("13", _calendar_preview_id(
            review_row(EXPORTED, linked=True, synced=True), DAY, EXPORTED, linked=True, synced=True))
        foreign = review_row()
        foreign["text"] = foreign["text"].replace(PICKED, OTHER)
        self.assertIsNone(_calendar_preview_id(foreign, DAY, INITIAL, linked=False))
        self.assertTrue(_calendar_export_review(approval(), "13"))
        self.assertFalse(_calendar_export_review(approval(), "14"))
        extra = approval()
        extra["text"] += "\nSimpleOffice: unexpected extra field"
        self.assertFalse(_calendar_export_review(extra, "13"))

    def test_duplicate_import_note_is_in_the_native_preview_before_confirmation(self):
        path = Path("android/apk/app/src/main/java/de/simpleoffice4me/android/AndroidDeviceImportFlow.java")
        preview = path.read_text(encoding="utf-8").split("private void showPreview(", 1)[1]
        before_confirm = preview.split(".setPositiveButton(", 1)[0]
        for hint in DUPLICATE_IMPORT_HINTS:
            self.assertIn(hint, before_confirm)
            shown = review_row()
            shown["text"] = shown["text"].replace(DUPLICATE_IMPORT_HINTS[0], hint)
            self.assertEqual("13", _calendar_preview_id(shown, DAY, INITIAL, linked=False))
        absent = review_row()
        absent["text"] = absent["text"].replace(DUPLICATE_IMPORT_HINTS[0] + "\n", "")
        self.assertIsNone(_calendar_preview_id(absent, DAY, INITIAL, linked=False))

    def test_native_sequence_requires_separate_permission_and_fresh_title_review(self):
        scope = [
            node("alertTitle", "Choose an Android calendar"),
            node("text1", f"{OTHER} · #6"), node("text1", f"{PICKED} · #5"),
            node("alertTitle", "Choose your SimpleOffice calendar"), node("text1", DESTINATION),
            node("alertTitle", "Event starts within (UTC)"), node("text1", "Next 30 days"),
        ]
        preview_title = node("alertTitle", "Review calendar import")
        close = node("button2", "Close")
        export = [
            *scope, preview_title, review_row(linked=True), node("button3", "Review updates"),
            node("alertTitle", "Choose a local appointment"), node("text1", f"{DAY} · {INITIAL} · #13"),
            node("alertTitle", "Update local Android appointment"), approval(),
        ]
        expected = [
            node("message", next(iter(IMPORT_CONSENT))), node("button1", "Request access"), allow(),
            *scope, preview_title, review_row(), close,
            *scope, preview_title, review_row(), node("button1", "Import new events"),
            node("alertTitle", "Calendar import complete"), node("message", "Created: 1"), close,
            *export, node("button1", "Allow write access"), allow(),
            *export, node("button1", "Apply to Android"), node("alertTitle", "Appointment updated"),
            node("button1", "Show appointments again"), preview_title, review_row(EXPORTED, linked=True, synced=True), close,
        ]
        taps, opened, granted = [], [], set()
        test = self

        class Device:
            def adb(self, *args):
                if args == ("shell", "getprop", "ro.hardware"):
                    return "ranchu"
                test.assertEqual(args, ("shell", "dumpsys", "package", APP))
                return "\n".join(f"android.permission.{k}: granted={str(k in granted).lower()}" for k in SOURCE_GRANTS)

            def wait_node(self, predicate, label):
                candidate = expected.pop(0)
                test.assertTrue(predicate(candidate), label)
                return candidate

            def click(self, item):
                if item == allow():
                    granted.add("WRITE_CALENDAR" if "READ_CALENDAR" in granted else "READ_CALENDAR")
                taps.append(item.get("text"))

        class Page:
            url = PAGE

            def goto(self, url, **kwargs):
                test.assertEqual(url, PAGE)
                return SimpleNamespace(status=200)

            def locator(self, selector):
                return SimpleNamespace(click=lambda: opened.append(selector))

        page = Page()
        with patch("tools.android_calendar_roundtrip_acceptance.edit_all_day_title") as edit:
            CalendarRoundtrip(page, Device(), DAY).verify()
        self.assertEqual(EDITED, edit.call_args.kwargs["after_title"])
        self.assertEqual("default", edit.call_args.kwargs["calendar"])
        self.assertEqual(['[data-device-source="calendar-import"]'] * 3, opened)
        self.assertNotIn(f"{OTHER} · #6", taps)
        self.assertEqual(1, taps.count("Apply to Android"))
        self.assertLess(taps.index("Allow write access"), taps.index("Apply to Android"))
        self.assertEqual({"READ_CALENDAR", "WRITE_CALENDAR"}, granted)
        self.assertEqual([], expected)
