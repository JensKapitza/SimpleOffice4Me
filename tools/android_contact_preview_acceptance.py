"""Verify one synthetic contact through the regular WebView and embedded backend."""
from __future__ import annotations

import re
from collections.abc import Mapping

from tools.android_device_source_dialog_acceptance import (
    APP, IMPORT_CONSENT, PERMISSION_CONTROLLERS, SOURCE_GRANTS, PAGE,
    app_control, assert_no_source_grants, source_grants,
)

NAME = "SimpleOffice Acceptance Contact 721"
SOURCE = re.compile(r"(?:On device|Auf dem Gerät) · [^\n]+ · #[0-9a-f]{6}")
ALLOW_RESOURCES = {f"{p}:id/permission_allow_button" for p in PERMISSION_CONTROLLERS}
PICKER = {"Choose an Android contact account", "Android-Kontaktkonto auswählen"}
PREVIEW = {"Review contact import", "Kontaktimport prüfen"}


def system_allow(node: Mapping[str, str]) -> bool:
    return (node.get("package") in PERMISSION_CONTROLLERS
            and node.get("enabled") == "true" and node.get("resource-id") in ALLOW_RESOURCES)


def fixture_review(node: Mapping[str, str], linked: bool) -> bool:
    if node.get("package") != APP or node.get("resource-id") != "android:id/message":
        return False
    lines = (node.get("text") or "").splitlines()
    counts = (("New: 0 · Already linked: 1", "Neu: 0 · Bereits verknüpft: 1") if linked
              else ("New: 1 · Already linked: 0", "Neu: 1 · Bereits verknüpft: 0"))
    return (sum(line in counts for line in lines) == 1
            and sum(re.fullmatch(rf"{NAME} · #[0-9]+", line) is not None
                    for line in lines) == 1)


def verify_contact_import(page, device) -> None:
    if device.adb("shell", "getprop", "ro.hardware") not in {"ranchu", "goldfish"}:
        raise AssertionError("This acceptance runs on a disposable Android emulator only")
    assert_no_source_grants(device)
    response = page.goto(PAGE, wait_until="domcontentloaded")
    if response is None or response.status != 200 or page.url != PAGE:
        raise AssertionError("The ordinary APK did not open the local device-source page")

    def only_read_contacts() -> None:
        actual = source_grants(device.adb("shell", "dumpsys", "package", APP))
        if actual != {key: key == "READ_CONTACTS" for key in SOURCE_GRANTS}:
            raise AssertionError("The approved contact import must grant only READ_CONTACTS")

    def node(resource, phrases, label):
        return device.wait_node(lambda n: app_control(n, resource, phrases), label)

    def start_contact_picker() -> None:
        page.locator('[data-device-source="contacts-import"]').click()

    def select_fixture_source() -> None:
        node("alertTitle", PICKER, "native contacts account picker")
        source = device.wait_node(
            lambda n: n.get("package") == APP and n.get("resource-id") == "android:id/text1"
            and n.get("enabled") == "true" and SOURCE.fullmatch(n.get("text") or "") is not None,
            "synthetic account-free Android contacts source",
        )
        device.click(source)
        node("alertTitle", PREVIEW, "native contact preview")

    def close() -> None:
        device.click(node("button2", {"Close", "Schließen"}, "close native contact dialog"))

    start_contact_picker()
    node("message", IMPORT_CONSENT, "in-app contacts consent")
    device.click(node("button1", {"Request access", "Zugriff anfragen"}, "request native contacts permission"))
    device.click(device.wait_node(system_allow, "Android contact allow button"))
    select_fixture_source()
    only_read_contacts()
    device.wait_node(lambda n: fixture_review(n, False), "preview one new synthetic contact")

    # Closing the preview is not an implicit import.
    close()
    start_contact_picker()
    select_fixture_source()
    device.wait_node(lambda n: fixture_review(n, False), "cancelled contact preview remains new")
    device.click(node("button1", {"Import new contacts", "Neue Kontakte übernehmen"}, "confirm one contact import"))
    node("alertTitle", {"Contact import complete", "Kontaktimport abgeschlossen"}, "native import receipt")
    node("message", {"Created: 1", "Übernommen: 1"}, "receipt for exactly one created contact")
    close()
    start_contact_picker()
    select_fixture_source()
    device.wait_node(lambda n: fixture_review(n, True), "repeat preview links, not duplicates, the contact")
    only_read_contacts()
    close()
