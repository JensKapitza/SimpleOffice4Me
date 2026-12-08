from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent
from types import SimpleNamespace
import shutil
import subprocess
import unittest

from tools.android_device_source_dialog_acceptance import (
    APP, DENIAL, IMPORT_CONSENT, PAGE, SOURCE_GRANTS, calendar_prompt_state, source_grants, system_deny, verify_dialogs,
)

def grant_dump(granted=None):
    return "\n".join(f"android.permission.{n}: granted={'true' if n == granted else 'false'}, flags=[]"
                     for n in SOURCE_GRANTS)

def control(resource, phrase, package=APP):
    prefix = "android" if package == APP else package
    return {"package": package, "resource-id": f"{prefix}:id/{resource}", "text": phrase, "enabled": "true"}

class AndroidDialogHarnessTest(unittest.TestCase):
    def test_permission_flags_fail_closed(self):
        self.assertFalse(any(source_grants(grant_dump()).values()))
        self.assertTrue(source_grants(grant_dump("READ_CALENDAR"))["READ_CALENDAR"])
        with self.assertRaises(AssertionError):
            source_grants("android.permission.READ_CALENDAR: granted=false")
        with self.assertRaises(AssertionError):
            source_grants(grant_dump() + "\nandroid.permission.READ_CONTACTS: granted=true")

    def test_system_deny_requires_exact_resource_and_permission_controller(self):
        permission = "com.google.android.permissioncontroller"
        self.assertTrue(system_deny(control("permission_deny_button", "Don't allow", permission)))
        self.assertFalse(system_deny(control("permission_allow_button", "Don't allow", permission)))
        self.assertFalse(system_deny(control("permission_deny_button", "Don't allow", "example.unrelated")))

    def test_deny_button_accepts_only_trusted_controller_and_exact_resource(self):
        from xml.etree import ElementTree

        controllers = ("com.android.permissioncontroller", "com.google.android.permissioncontroller")
        for package in controllers:
            for namespace in controllers:
                with self.subTest(package=package, namespace=namespace):
                    node = ElementTree.Element("node", {
                        "package": package, "resource-id": f"{namespace}:id/permission_deny_button",
                        "enabled": "true",
                    })
                    self.assertTrue(system_deny(node))
                    node.set("enabled", "false")
                    self.assertFalse(system_deny(node))
        for package, resource in (
            ("example.unrelated", "com.android.permissioncontroller:id/permission_deny_button"),
            (controllers[1], "com.android.permissioncontroller:id/permission_allow_button"),
            (controllers[0], "example.unrelated:id/permission_deny_button"),
            (controllers[0], "com.android.permissioncontroller:id/permission_deny_and_dont_ask_again_button"),
        ):
            with self.subTest(package=package, resource=resource):
                self.assertFalse(system_deny(ElementTree.Element("node", {
                    "package": package, "resource-id": resource, "enabled": "true",
                })))

    def test_prompt_state_emits_only_fixed_boolean_signals(self):
        permission = "com.google.android.permissioncontroller"
        actual = calendar_prompt_state([
            control("permission_deny_and_dont_ask_again_button", "Ignore this raw text", permission),
            control("message", sorted(DENIAL)[0]),
            control("private-resource-id", "private-contact-data", "private-package"),
        ])
        self.assertEqual(actual, "controller-visible=1, controller-deny-resource=0, "
                         "controller-deny-trusted-node=0, controller-deny-enabled-node=0, "
                         "controller-locked-deny-resource=1, app-request-visible=0, "
                         "app-denial-visible=1, app-permission-unavailable=0")

    def test_physical_hardware_is_rejected_before_inspecting_permissions_or_webview(self):
        calls = []

        def adb(*args):
            calls.append(args)
            return "retail-hardware"

        with self.assertRaisesRegex(AssertionError, "disposable Android emulator"):
            verify_dialogs(None, SimpleNamespace(adb=adb))
        self.assertEqual(calls, [("shell", "getprop", "ro.hardware")])

    def test_synthetic_sequence_uses_separate_dialogs_and_never_grants(self):
        c = sorted(IMPORT_CONSENT)[0]
        d = sorted(DENIAL)[0]
        expected = [
            control("alertTitle", "Kontakte"), control("message", c),
            control("alertTitle", "Kalender"), control("message", c), control("button1", "ZUGRIFF ANFRAGEN"),
            control("permission_deny_button", "Don't allow", "com.android.permissioncontroller"),
            control("message", d),
            control("message", c),
        ]
        clicked = []
        taps = []
        backs = []
        snapshots = []
        owner = self
        class SyntheticDevice:
            def adb(self, *args):
                if args == ("shell", "getprop", "ro.hardware"):
                    return "ranchu"
                if args == ("shell", "input", "keyevent", "KEYCODE_BACK"):
                    backs.append(tuple(clicked))
                    return ""
                owner.assertEqual(args, ("shell", "dumpsys", "package", APP))
                snapshots.append(tuple(clicked))
                return grant_dump()
            def wait_node(self, predicate, label):
                node = expected.pop(0)
                owner.assertTrue(predicate(node), label)
                return node
            def nodes(self):
                return []  # Following the synthetic Back, no native dialog remains.
            def click(self, node):
                taps.append(node["resource-id"])
        class SyntheticPage:
            url = PAGE
            def goto(self, page, **kwargs):
                owner.assertEqual(page, PAGE)
                return SimpleNamespace(status=200)
            def locator(self, selector):
                return SimpleNamespace(click=lambda: clicked.append(selector))
        verify_dialogs(SyntheticPage(), SyntheticDevice())
        self.assertEqual(expected, [])
        self.assertEqual(len(snapshots), 4)
        self.assertEqual(clicked, [
            '[data-device-source="contacts-import"]', '[data-device-source="calendar-import"]',
            '[data-device-source="contacts-import"]',
        ])
        self.assertEqual(taps.count("android:id/button1"), 1)
        self.assertEqual(len(backs), 3)
        self.assertNotIn("android:id/button2", taps)

    @unittest.skipUnless(shutil.which("git") and shutil.which("bash"), "needs git and bash")
    def test_existing_avd_runs_dialogs_only_for_relevant_changes(self):
        workflow = Path(".github/workflows/android-apk-build.yml").read_text(encoding="utf-8")
        gate_step = workflow.split("id: nfc-fallback\n", 1)[1].split("      - uses:", 1)[0]
        gate = dedent(gate_step.split("        run: |\n", 1)[1])
        self.assertIn("SIMPLEOFFICE_ANDROID_VERIFY_DEVICE_SOURCE_DIALOGS: ${{ steps.nfc-fallback.outputs.device-source-dialogs }}", workflow)
        runner = Path("tools/run_android_nfc_fallback_acceptance.sh").read_text(encoding="utf-8")
        self.assertIn('extra+=(--device-source-dialogs)', runner)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "github-output"

            def git(*args):
                subprocess.run(
                    ["git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=CI fixture",
                     "-c", "user.email=ci@example.invalid", "-c", "commit.gpgsign=false", *args],
                    cwd=root, check=True, capture_output=True, timeout=10,
                )

            git("init", "-q")
            git("commit", "-q", "--allow-empty", "-m", "base")
            for path, should_run, contact in (
                ("tools/android_device_source_dialog_acceptance.py", True, False),
                ("templates/android/device_sources.html", True, True),
                ("app/android_sync_calendar_import.py", True, False),
                ("tools/android_contact_preview_acceptance.py", False, True),
                ("app/android_image_ocr.py", False, False),
            ):
                with self.subTest(path=path):
                    fixture = root / path
                    fixture.parent.mkdir(parents=True, exist_ok=True)
                    fixture.write_text("synthetic\n", encoding="utf-8")
                    git("add", "--", path)
                    git("commit", "-q", "-m", path)
                    output.write_text("", encoding="utf-8")
                    subprocess.run(
                        ["bash", "-c", 'export GITHUB_OUTPUT="$1"\n' + gate, "dialog-gate", str(output)],
                        cwd=root, check=True, capture_output=True, timeout=10,
                    )
                    markers = output.read_text(encoding="utf-8").splitlines()
                    self.assertIn("needed=true", markers)
                    self.assertEqual("device-source-dialogs=true" in markers, should_run)
                    self.assertEqual("contact-preview=true" in markers, contact)
