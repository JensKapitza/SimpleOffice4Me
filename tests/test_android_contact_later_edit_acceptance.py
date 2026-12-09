from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
import subprocess
import unittest
from unittest.mock import Mock, patch

from tools.android_contact_later_edit_acceptance import (
    APP, CONTACTS_PAGE, DEVICE_BIRTHDAY, NAME, OFFICE_BIRTHDAY, PAGE, SOURCE_GRANTS,
    incoming_birthday_review, resume_contact_roundtrip, verify_later_contact_edit, verify_revoked_contacts,
)
from tools.android_device_source_dialog_acceptance import IMPORT_CONSENT


def control(resource, text):
    return {"package": APP, "resource-id": f"android:id/{resource}", "enabled": "true", "text": text}


def review_message(raw_id="35"):
    return control(
        "message",
        f"{NAME} · #{raw_id}\n\n"
        "Only the listed fields in your linked SimpleOffice contact will change. Android data stays unchanged."
        f"\nBirthday: {DEVICE_BIRTHDAY}",
    )


class LaterContactAcceptanceTests(unittest.TestCase):
    def test_provider_stages_surround_the_fresh_webview_and_failure_stops_the_flow(self):
        timeline = []
        identity = ("35", CONTACTS_PAGE + "/synthetic-existing-id")
        device = object()

        @contextmanager
        def webview(serial):
            self.assertEqual(serial, "emulator-5554")
            timeline.append("open")
            try:
                yield "fresh test page"
            finally:
                timeline.append("close")

        def fixture(argv, *, check, timeout):
            self.assertEqual(argv[:-1], ["bash", "tools/run_android_contact_roundtrip_fixture.sh", "emulator-5554"])
            self.assertTrue(check)
            self.assertEqual(timeout, 100)
            timeline.append(argv[-1])
            if fail and argv[-1] == "mutate-android":
                raise subprocess.CalledProcessError(1, ["synthetic fixture"])

        def verify(page, candidate_device, candidate_identity):
            self.assertEqual(page, "fresh test page")
            self.assertIs(candidate_device, device)
            self.assertEqual(candidate_identity, identity)
            timeline.append("verify readback")

        def revoke(serial, candidate_identity, candidate_open, candidate_device):
            self.assertEqual(serial, "emulator-5554")
            self.assertEqual(candidate_identity, identity)
            self.assertIs(candidate_open, webview)
            self.assertIs(candidate_device, device)
            timeline.append("verify revocation")

        for fail in (True, False):
            with self.subTest(fail=fail):
                timeline.clear()
                with patch("tools.android_contact_later_edit_acceptance.subprocess.run", side_effect=fixture), patch(
                    "tools.android_contact_later_edit_acceptance.verify_later_contact_edit", side_effect=verify,
                ), patch("tools.android_contact_later_edit_acceptance.verify_revoked_contacts", side_effect=revoke):
                    if fail:
                        with self.assertRaises(subprocess.CalledProcessError):
                            resume_contact_roundtrip("emulator-5554", identity, webview, device)
                    else:
                        resume_contact_roundtrip("emulator-5554", identity, webview, device)
                expected = ["verify-exported", "mutate-android"]
                if not fail:
                    expected += ["open", "verify readback", "close", "verify-android-edited", "verify revocation"]
                self.assertEqual(expected, timeline)
        runner = Path("tools/android_nfc_fallback_acceptance.py").read_text(encoding="utf-8")
        self.assertIn("contact_identity = verify_contact_import(", runner)
        self.assertIn("resume_contact_roundtrip(serial, contact_identity, apk_webview", runner)

    def test_revocation_rejects_a_physical_device_before_any_mutation(self):
        for serial, hardware, expected in (
            ("usb-fixture", "ranchu", []),
            ("emulator-5554", "physical-fixture", [("shell", "getprop", "ro.hardware")]),
        ):
            with self.subTest(serial=serial, hardware=hardware):
                device = Mock()
                device.adb.return_value = hardware
                opener = Mock()
                with self.assertRaisesRegex(AssertionError, "disposable"):
                    verify_revoked_contacts(serial, ("35", CONTACTS_PAGE + "/synthetic-existing-id"), opener, device)
                self.assertEqual(expected, [call.args for call in device.adb.call_args_list])
                opener.assert_not_called()

    def test_revocation_reopens_but_does_not_regrant_or_change_office_contact(self):
        timeline = []
        identity = ("35", CONTACTS_PAGE + "/synthetic-existing-id")
        grants = {"READ_CONTACTS", "WRITE_CONTACTS"}
        device = Mock()
        page = Mock(url=PAGE)
        page.goto.return_value = SimpleNamespace(status=200)

        def adb(*args):
            if args == ("shell", "getprop", "ro.hardware"):
                return "ranchu"
            if args == ("shell", "dumpsys", "package", APP):
                return "\n".join(f"android.permission.{k}: granted={str(k in grants).lower()}" for k in SOURCE_GRANTS)
            if args[:5] == ("shell", "pm", "revoke", "--user", "0"):
                self.assertEqual(APP, args[5])
                grants.remove(args[6].split(".")[-1])
            timeline.append(args)
            return ""

        device.adb.side_effect = adb

        def consent(predicate, label):
            self.assertIn("revoked contact consent", label)
            self.assertFalse(predicate(control("message", "Contact names from a stale preview")))
            for phrase in IMPORT_CONSENT:
                self.assertFalse(predicate(control("message", phrase)))
            for phrase in ("Android access was revoked.", "Der Android-Zugriff wurde widerrufen."):
                self.assertTrue(predicate(control("message", phrase)))
                self.assertFalse(predicate(dict(control("message", phrase), package="other")))
                self.assertFalse(predicate(dict(control("message", phrase), enabled="false")))

        device.wait_node.side_effect = consent

        @contextmanager
        def webview(serial):
            self.assertEqual("emulator-5554", serial)
            self.assertFalse(grants)
            timeline.append("open")
            yield page

        with patch("tools.android_contact_later_edit_acceptance._check_office_contact",
                   side_effect=lambda _, url, birthday: timeline.append((url, birthday))):
            verify_revoked_contacts("emulator-5554", identity, webview, device)

        self.assertEqual([
            ("shell", "pm", "revoke", "--user", "0", APP, "android.permission.WRITE_CONTACTS"),
            ("shell", "pm", "revoke", "--user", "0", APP, "android.permission.READ_CONTACTS"),
            ("shell", "am", "force-stop", APP),
            "open", (identity[1], DEVICE_BIRTHDAY),
            ("shell", "input", "keyevent", "KEYCODE_BACK"), (identity[1], DEVICE_BIRTHDAY),
        ], timeline)
        page.locator.assert_called_once_with('[data-device-source="contacts-import"]')
        page.locator.return_value.click.assert_called_once_with()
        device.click.assert_not_called()

    def test_birthday_only_review_rejects_another_contact_or_field(self):
        message = review_message()
        self.assertTrue(incoming_birthday_review(message, "35"))
        for node in (review_message("36"), dict(message, package="other"),
                     dict(message, text=message["text"] + "\nEmail: another@example.test")):
            with self.subTest(node=node):
                self.assertFalse(incoming_birthday_review(node, "35"))

    def test_cancel_and_confirm_check_the_same_office_and_android_identity(self):
        office_url = CONTACTS_PAGE + "/synthetic-existing-id"
        timeline = []
        owner = self

        def preview(raw_id, synced=False):
            text = f"New: 0 · Already linked: 1\n{NAME} · #{raw_id}"
            if synced:
                text += "\n  Same on both sides"
            return control("message", text)

        def review(raw_id):
            return [
                control("alertTitle", "Choose an Android contact account"),
                control("text1", "On device · This device · #abcdef"),
                control("alertTitle", "Review contact import"), preview(raw_id),
                control("button3", "Review updates"),
                control("alertTitle", "Choose one linked contact"),
                control("text1", f"{NAME} · #35"),
                control("alertTitle", "Confirm Android changes"), review_message(),
            ]

        class Device:
            def adb(self, *args):
                if args == ("shell", "getprop", "ro.hardware"):
                    return "ranchu"
                return "\n".join(f"android.permission.{k}: granted={str(k in {'READ_CONTACTS', 'WRITE_CONTACTS'}).lower()}"
                                 for k in SOURCE_GRANTS)

            def wait_node(self, predicate, label):
                node = nodes.pop(0)
                owner.assertTrue(predicate(node), label)
                return node

            def click(self, node):
                timeline.append(node["text"])

        class Page:
            url = PAGE

            def goto(self, url, **_kwargs):
                owner.assertEqual(url, PAGE)
                return SimpleNamespace(status=200)

            def locator(self, name):
                owner.assertEqual(name, '[data-device-source="contacts-import"]')
                return SimpleNamespace(click=lambda: timeline.append("open contacts"))

        for wrong_id in (False, True):
            with self.subTest(wrong_id=wrong_id):
                timeline.clear()
                nodes = (review("36")[:4] if wrong_id else [
                    *review("35"), control("button2", "Close"), *review("35"),
                    control("button1", "Apply to SimpleOffice"), control("alertTitle", "Contact updated"),
                    control("button1", "Show contacts again"), control("alertTitle", "Review contact import"),
                    preview("35", synced=True), control("button2", "Close"),
                ])
                with patch("tools.android_contact_later_edit_acceptance._check_office_contact",
                           side_effect=lambda _, url, birthday: timeline.append((url, birthday))):
                    if wrong_id:
                        with self.assertRaisesRegex(AssertionError, "substituted"):
                            verify_later_contact_edit(Page(), Device(), ("35", office_url))
                        self.assertNotIn("Apply to SimpleOffice", timeline)
                    else:
                        verify_later_contact_edit(Page(), Device(), ("35", office_url))
                        self.assertEqual(1, timeline.count("Apply to SimpleOffice"))
                        observed = [item for item in timeline if isinstance(item, tuple)]
                        self.assertEqual([(office_url, OFFICE_BIRTHDAY), (office_url, OFFICE_BIRTHDAY),
                                          (office_url, DEVICE_BIRTHDAY)], observed)
                        self.assertLess(timeline.index("Close"), timeline.index("Apply to SimpleOffice"))
                self.assertFalse(nodes)

    def test_linked_identity_accepts_native_xml_nodes_without_mapping_access(self):
        from xml.etree.ElementTree import Element

        from tools.android_contact_preview_acceptance import contact_preview_identity

        node = Element("node", {
            "package": APP,
            "resource-id": "android:id/message",
            "text": f"New: 0 · Already linked: 1\n{NAME} · #35",
        })
        self.assertEqual("35", contact_preview_identity(node))
