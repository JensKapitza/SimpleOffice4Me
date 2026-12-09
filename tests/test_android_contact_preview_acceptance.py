import importlib.util
import subprocess
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
import unittest
from xml.etree import ElementTree

from tools.android_contact_preview_acceptance import (
    NAME, _verify_birthday_write, birthday_review, fixture_review, system_allow, verify_contact_import,
)
from tools.android_device_source_dialog_acceptance import APP, IMPORT_CONSENT, PAGE, SOURCE_GRANTS


def control(resource, phrase, package=APP):
    return {"package": package, "resource-id": "android:id/" + resource, "text": phrase, "enabled": "true"}


def system():
    return {"package": "com.google.android.permissioncontroller",
            "resource-id": "com.android.permissioncontroller:id/permission_allow_button", "enabled": "true"}


def review(linked=False):
    counts = "New: 0 · Already linked: 1" if linked else "New: 1 · Already linked: 0"
    return control("message", f"Other text\n{counts}\n{NAME} · #35")


class ContactPreviewAcceptanceTest(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec("playwright"), "Playwright browser extra is required")
    def test_interrupted_hierarchy_is_not_a_permission_observation(self):
        from tools.android_nfc_fallback_acceptance import NativeSourceDevice
        from tools.android_sms_download_acceptance import Device

        device = NativeSourceDevice("adb", "emulator-5564")
        killed = subprocess.CalledProcessError(137, ["adb", "shell", "uiautomator", "dump", "/tmp/fixture"])
        unrelated = subprocess.CalledProcessError(137, ["adb", "shell", "input", "tap", "10", "20"])
        denied = subprocess.CalledProcessError(1, ["adb", "shell", "uiautomator", "dump", "/tmp/fixture"])
        with patch.object(Device, "nodes", side_effect=[killed, [control("message", "Fresh")]]) as capture, patch(
            "tools.android_nfc_fallback_acceptance.time.sleep",
        ):
            self.assertEqual("Fresh", device.nodes()[0]["text"])
            self.assertEqual(2, capture.call_count)
        for errors, count in (([killed, killed], 2), ([denied], 1), ([unrelated], 1)):
            with self.subTest(count=count), patch.object(Device, "nodes", side_effect=errors) as capture, patch(
                "tools.android_nfc_fallback_acceptance.time.sleep",
            ):
                with self.assertRaises(subprocess.CalledProcessError):
                    device.nodes()
                self.assertEqual(count, capture.call_count)

    def test_protected_audio_cannot_run_without_its_independent_fixture_step(self):
        workflow = Path(".github/workflows/android-apk-build.yml").read_text(encoding="utf-8")
        preparation = workflow.split("id: prepare-protected-audio-identities", 1)[1].split("- name:", 1)[0]
        build = workflow.split("id: build-contacts-test", 1)[1].split("- name:", 1)[0]
        self.assertIn("!cancelled() && steps.contacts-acceptance.outcome == 'success'", preparation)
        self.assertIn("steps.contacts-acceptance.outputs.audio-protected == 'true'", preparation)
        self.assertIn("steps.prepare-protected-audio-identities.outcome == 'success'", build)

    def test_only_exact_package_prompt_and_preview_count_are_trusted(self):
        self.assertTrue(system_allow(system()))
        self.assertFalse(system_allow(dict(system(), package=APP)))
        self.assertFalse(system_allow(dict(system(), enabled="false")))
        self.assertTrue(fixture_review(review(), False))
        self.assertFalse(fixture_review(review(), True))
        self.assertFalse(fixture_review(dict(review(), text=review()["text"].replace("#35", "#35x")), False))
        self.assertFalse(fixture_review(dict(review(), package="example.fake"), False))
        self.assertFalse(fixture_review(dict(review(), text=review()["text"] + f"\n{NAME} · #36"), False))

    def test_real_sequence_requires_review_confirm_and_rereview_before_success(self):
        title = control("alertTitle", "Choose an Android contact account")
        item = control("text1", "On device · This device · #abcdef")
        preview_title = control("alertTitle", "Review contact import")
        close = control("button2", "Close")
        expected = [
            control("message", sorted(IMPORT_CONSENT)[0]), control("button1", "Request access"), system(),
            title, item, preview_title, review(), close,
            title, item, preview_title, review(), control("button1", "Import new contacts"),
            control("alertTitle", "Contact import complete"), control("message", "Created: 1"), close,
            title, item, preview_title, review(True), close,
        ]
        tapped, opened, granted = [], [], set()
        owner = self
        class Device:
            def adb(self, *args):
                if args == ("shell", "getprop", "ro.hardware"):
                    return "ranchu"
                owner.assertEqual(args, ("shell", "dumpsys", "package", APP))
                return "\n".join(f"android.permission.{k}: granted={str(k in granted).lower()}" for k in SOURCE_GRANTS)
            def wait_node(self, predicate, label):
                node = expected.pop(0)
                owner.assertTrue(predicate(node), label)
                return node
            def click(self, node):
                if system_allow(node):
                    granted.add("READ_CONTACTS")
                tapped.append(node.get("text"))
        class Page:
            url = PAGE
            def goto(self, url, **kwargs):
                owner.assertEqual(url, PAGE)
                return SimpleNamespace(status=200)
            def locator(self, selector):
                return SimpleNamespace(click=lambda: opened.append(selector))
        verify_contact_import(Page(), Device())
        self.assertEqual(opened, ['[data-device-source="contacts-import"]'] * 3)
        self.assertEqual(tapped.count("Import new contacts"), 1)
        self.assertEqual(tapped.count("Close"), 3)
        self.assertEqual(granted, {"READ_CONTACTS"})
        self.assertEqual(expected, [])


    def test_write_permission_never_applies_the_old_birthday_review(self):
        title = control("alertTitle", "Choose an Android contact account")
        details = control("message", "Birthday on Android: --02-29\nBirthday in SimpleOffice: --08-09")
        synced = ElementTree.Element(
            "node", dict(review(True), text=review(True)["text"] + "\n  Same on both sides"),
        )
        self.assertTrue(birthday_review(details))
        self.assertFalse(birthday_review(dict(details, package="other")))
        self.assertFalse(birthday_review(dict(details, text=details["text"].replace("--02-29", "--08-09"))))
        for gate in (system(), title):
            with self.subTest(system_dialog=gate is not title):
                timeline = []

                class Device:
                    def wait_node(self, predicate, label):
                        observed = gate if "permission" in label else synced
                        self_test.assertTrue(predicate(observed), label)
                        return observed

                    def click(self, node):
                        timeline.append("system-allow" if system_allow(node) else node["text"])

                self_test = self
                with patch("tools.android_contact_preview_acceptance._review_birthday",
                           side_effect=lambda *args: timeline.append("review unchanged old and new values")):
                    raw_id = _verify_birthday_write(
                        Device(), lambda resource, phrases, label: control(resource, label),
                        lambda *, wait_title: timeline.append(("reopen exact source", wait_title)),
                        lambda *, write=False: timeline.append(("check grants", write)),
                        lambda: timeline.append("close"),
                    )
                self.assertEqual("35", raw_id)
                self.assertEqual(timeline, [
                    "review unchanged old and new values", ("check grants", False),
                    "request a separate Android write permission",
                    *(["system-allow"] if gate is not title else []),
                    ("reopen exact source", gate is not title), ("check grants", True),
                    "review unchanged old and new values",
                    "explicitly confirm writing the same linked contact",
                    "compare app and provider again", ("check grants", True), "close",
                ])
