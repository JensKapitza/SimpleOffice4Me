"""Verify real Android device-source consent UI on a fresh disposable emulator."""
from __future__ import annotations

import re
import time
from collections.abc import Mapping

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from tools.android_sms_download_acceptance import Device

APP = "de.simpleoffice4me.android"
PAGE = "http://127.0.0.1:8765/android/device-sources/"
PERMISSION_CONTROLLERS = {"com.android.permissioncontroller", "com.google.android.permissioncontroller"}
DENY_RESOURCES = {f"{package}:id/permission_deny_button" for package in PERMISSION_CONTROLLERS}
SOURCE_GRANTS = {"READ_CONTACTS", "WRITE_CONTACTS", "READ_CALENDAR", "WRITE_CALENDAR"}
IMPORT_CONSENT = {
    "Allow access to read this source. Nothing is copied until you confirm the import.",
    "Erlaube lesenden Zugriff. Erst nach deiner Bestätigung werden Einträge übernommen.",
}
DENIAL = {
    "Android access was not granted. Check app permissions in Settings.",
    "Der Android-Zugriff wurde nicht erteilt. Prüfe die App-Berechtigungen in den Einstellungen.",
}


def source_grants(package_dump: str) -> dict[str, bool]:
    matches = re.findall(
        r"(?m)^\s*android\.permission\.(READ_CONTACTS|WRITE_CONTACTS|READ_CALENDAR|WRITE_CALENDAR): granted=(true|false)\b",
        package_dump,
    )
    if len(matches) != len(SOURCE_GRANTS) or {name for name, _ in matches} != SOURCE_GRANTS:
        raise AssertionError("Expected one primary-user grant state per device-source permission")
    return {name: granted == "true" for name, granted in matches}


def assert_no_source_grants(device: Device) -> None:
    if any(source_grants(device.adb("shell", "dumpsys", "package", APP)).values()):
        raise AssertionError("Device-source permissions must remain ungranted in this disposable emulator")


def app_control(node: Mapping[str, str], resource: str, phrases: set[str]) -> bool:
    return (node.get("package") == APP and node.get("resource-id") == f"android:id/{resource}"
            and node.get("enabled") == "true"
            and (node.get("text") or "").strip().casefold() in {phrase.casefold() for phrase in phrases})


def system_deny(node: Mapping[str, str]) -> bool:
    # Google system builds can use the AOSP resource namespace in a Google package.
    return (node.get("package") in PERMISSION_CONTROLLERS and node.get("enabled") == "true"
            and node.get("resource-id") in DENY_RESOURCES)


def calendar_prompt_state(nodes: list[Mapping[str, str]]) -> str:
    # Never include arbitrary UI text, bounds, resource IDs, or package names.
    signals = {
        "controller-visible": any(n.get("package") in PERMISSION_CONTROLLERS for n in nodes),
        "controller-deny-resource": any(
            n.get("resource-id") == f"{p}:id/permission_deny_button"
            for n in nodes for p in PERMISSION_CONTROLLERS
        ),
        "controller-deny-trusted-node": any(
            n.get("package") in PERMISSION_CONTROLLERS and n.get("resource-id") in DENY_RESOURCES
            for n in nodes
        ),
        "controller-deny-enabled-node": any(system_deny(n) for n in nodes),
        "controller-locked-deny-resource": any(
            n.get("resource-id") == f"{p}:id/permission_deny_and_dont_ask_again_button"
            for n in nodes for p in PERMISSION_CONTROLLERS
        ),
        "app-request-visible": any(app_control(n, "message", IMPORT_CONSENT) for n in nodes),
        "app-denial-visible": any(app_control(n, "message", DENIAL) for n in nodes),
        "app-permission-unavailable": any(app_control(n, "message", {
            "The Android permission dialog is unavailable.",
            "Der Android-Berechtigungsdialog ist nicht verfügbar.",
        }) for n in nodes),
    }
    return ", ".join(f"{key}={int(value)}" for key, value in signals.items())


def verify_dialogs(page, device: Device) -> None:
    if device.adb("shell", "getprop", "ro.hardware") not in {"ranchu", "goldfish"}:
        raise AssertionError("This acceptance runs on a disposable Android emulator only")
    assert_no_source_grants(device)
    response = page.goto(PAGE, wait_until="domcontentloaded")
    if response is None or response.status != 200 or page.url != PAGE:
        raise AssertionError("The ordinary APK did not open the local device-source page")

    def click_button(resource: str, *phrases: str) -> None:
        device.click(device.wait_node(lambda n: app_control(n, resource, set(phrases)), resource))

    def dismiss_dialog(titles: set[str]) -> None:
        # Back is a native user action and does not depend on the theme's
        # rendering or text casing for the negative button.
        device.adb("shell", "input", "keyevent", "KEYCODE_BACK")
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if not any(app_control(n, "alertTitle", titles) for n in device.nodes()):
                return
            time.sleep(0.25)
        raise AssertionError("Android permission explanation remained open after Back")

    def wait_message(phrases: set[str], label: str) -> None:
        device.wait_node(lambda n: app_control(n, "message", phrases), label)

    contacts = page.locator('[data-device-source="contacts-import"]')
    calendar = page.locator('[data-device-source="calendar-import"]')
    contacts.click()
    device.wait_node(lambda n: app_control(n, "alertTitle", {"Contacts", "Kontakte"}), "contacts dialog title")
    wait_message(IMPORT_CONSENT, "in-app contacts consent")
    dismiss_dialog({"Contacts", "Kontakte"})
    assert_no_source_grants(device)

    calendar.click()
    device.wait_node(lambda n: app_control(n, "alertTitle", {"Calendar", "Kalender"}), "calendar dialog title")
    wait_message(IMPORT_CONSENT, "in-app calendar consent")
    click_button("button1", "Request access", "Zugriff anfragen")
    try:
        deny = device.wait_node(system_deny, "Android calendar deny button")
    except AssertionError as error:
        # Keep the original assertion and add only closed-set state evidence.
        try:
            state = calendar_prompt_state(device.nodes())
        except Exception:
            state = "hierarchy-unavailable"
        raise AssertionError(f"Android calendar deny button was not found ({state})") from error
    device.click(deny)
    wait_message(DENIAL, "in-app calendar permission denied")
    dismiss_dialog({"Calendar", "Kalender"})
    assert_no_source_grants(device)

    # Nothing crosses to the other source after denial.
    contacts.click()
    wait_message(IMPORT_CONSENT, "contacts still offered separately after calendar denial")
    dismiss_dialog({"Contacts", "Kontakte"})
    assert_no_source_grants(device)
