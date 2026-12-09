"""Verify the later Android-only edit of the already linked yearless birthday."""
from __future__ import annotations

import re
import subprocess
from collections.abc import Mapping

from tools.android_contact_preview_acceptance import (
    CONTACTS_PAGE, NAME, OFFICE_BIRTHDAY, PICKER, PREVIEW, SOURCE, contact_preview_identity, fixture_review,
)
from tools.android_device_source_dialog_acceptance import (
    APP, PAGE, SOURCE_GRANTS, app_control, assert_no_source_grants, source_grants,
)

DEVICE_BIRTHDAY = "--03-10"
CONFLICT_OFFICE_BIRTHDAY = "--11-12"
REVOKED_CONSENT = {
    "Android access was revoked.",
    "Der Android-Zugriff wurde widerrufen.",
}


def incoming_birthday_review(node: Mapping[str, str], raw_id: str) -> bool:
    if node.get("package") != APP or node.get("resource-id") != "android:id/message":
        return False
    lines = [line.strip() for line in (node.get("text") or "").splitlines() if line.strip()]
    return lines in [
        [f"{NAME} · #{raw_id}",
         "Only the listed fields in your linked SimpleOffice contact will change. Android data stays unchanged.",
         f"Birthday: {DEVICE_BIRTHDAY}"],
        [f"{NAME} · #{raw_id}",
         "Nur die angezeigten Felder im verknüpften SimpleOffice-Kontakt ändern sich. Android-Daten bleiben unverändert.",
         f"Geburtstag: {DEVICE_BIRTHDAY}"],
    ]


def _check_office_contact(page, office_url: str, expected: str) -> None:
    from playwright.sync_api import expect

    if not re.fullmatch(re.escape(CONTACTS_PAGE) + r"/[A-Za-z0-9_-]+", office_url):
        raise AssertionError("Expected the already-linked local contact URL")
    response = page.goto(office_url, wait_until="domcontentloaded")
    if response is None or response.status != 200 or page.url != office_url:
        raise AssertionError("The exact SimpleOffice contact did not remain available")
    expect(page.locator("#contact-birthday")).to_have_value(expected)


def birthday_conflict_review(node: Mapping[str, str], raw_id: str) -> bool:
    if node.get("package") != APP or node.get("resource-id") != "android:id/message":
        return False
    lines = [line.strip() for line in (node.get("text") or "").splitlines() if line.strip()]
    return lines in [
        [f"{NAME} · #{raw_id}", f"Birthday on Android: {DEVICE_BIRTHDAY}",
         f"Birthday in SimpleOffice: {CONFLICT_OFFICE_BIRTHDAY}"],
        [f"{NAME} · #{raw_id}", f"Geburtstag auf Android: {DEVICE_BIRTHDAY}",
         f"Geburtstag in SimpleOffice: {CONFLICT_OFFICE_BIRTHDAY}"],
    ]


def _change_fixture_birthday(page, office_url: str, previous: str, new: str) -> None:
    _check_office_contact(page, office_url, previous)
    birthday = page.locator("#contact-birthday")
    birthday.fill(new)
    with page.expect_navigation(url=office_url, wait_until="domcontentloaded") as navigation:
        page.locator("form").filter(has=birthday).locator("button[type=submit]").click()
    if navigation.value is None or navigation.value.status != 200:
        raise AssertionError("The synthetic contact could not be updated through the birthday form")
    _check_office_contact(page, office_url, new)


def _open_fixture_review(page, device, native) -> None:
    response = page.goto(PAGE, wait_until="domcontentloaded")
    if response is None or response.status != 200 or page.url != PAGE:
        raise AssertionError("The restarted WebView must open the device source page")
    page.locator('[data-device-source="contacts-import"]').click()
    native("alertTitle", PICKER)
    device.click(device.wait_node(
        lambda node: node.get("package") == APP and node.get("resource-id") == "android:id/text1"
        and node.get("enabled") == "true" and SOURCE.fullmatch(node.get("text") or "") is not None,
        "account-free emulator source",
    ))
    native("alertTitle", PREVIEW)


def verify_birthday_conflict_cancellation(page, device, identity: tuple[str, str]) -> None:
    raw_id, office_url = identity
    if not re.fullmatch(r"[1-9][0-9]{0,18}", raw_id):
        raise AssertionError("Expected a previously reviewed Android contact ID")
    if device.adb("shell", "getprop", "ro.hardware") not in {"ranchu", "goldfish"}:
        raise AssertionError("This acceptance requires a disposable emulator")

    def native(resource, phrases):
        return device.wait_node(lambda node: app_control(node, resource, phrases), "/".join(sorted(phrases)))

    def review_and_close() -> None:
        _open_fixture_review(page, device, native)
        preview = device.wait_node(lambda node: fixture_review(node, True), "exact linked contact preview")
        if contact_preview_identity(preview) != raw_id:
            raise AssertionError("Unexpected identity in the birthday conflict preview")
        device.click(native("button3", {"Review updates", "Änderungen prüfen"}))
        native("alertTitle", {"Choose one linked contact", "Einen verknüpften Kontakt auswählen"})
        device.click(native("text1", {f"{NAME} · #{raw_id}"}))
        native("alertTitle", {"Resolve birthday conflict", "Geburtstagskonflikt lösen"})
        device.wait_node(lambda node: birthday_conflict_review(node, raw_id), "both labelled yearless birthdays")
        native("button1", {"Use Android date", "Android-Datum übernehmen"})
        native("button3", {"Use SimpleOffice date", "SimpleOffice-Datum übernehmen"})
        device.click(native("button2", {"Close", "Schließen"}))

    _change_fixture_birthday(page, office_url, OFFICE_BIRTHDAY, CONFLICT_OFFICE_BIRTHDAY)
    review_and_close()
    _check_office_contact(page, office_url, CONFLICT_OFFICE_BIRTHDAY)
    review_and_close()  # The same two dates must still be a conflict after cancellation.
    _change_fixture_birthday(page, office_url, CONFLICT_OFFICE_BIRTHDAY, OFFICE_BIRTHDAY)


def verify_later_contact_edit(page, device, identity: tuple[str, str]) -> None:
    raw_id, office_url = identity
    if not re.fullmatch(r"[1-9][0-9]{0,18}", raw_id):
        raise AssertionError("Expected a previously reviewed Android contact ID")
    if device.adb("shell", "getprop", "ro.hardware") not in {"ranchu", "goldfish"}:
        raise AssertionError("This acceptance requires a disposable emulator")

    def verify_grants() -> None:
        actual = source_grants(device.adb("shell", "dumpsys", "package", APP))
        expected = {key: key in {"READ_CONTACTS", "WRITE_CONTACTS"} for key in SOURCE_GRANTS}
        if actual != expected:
            raise AssertionError("No new Android permission may be needed for this readback")

    def native(resource, phrases):
        return device.wait_node(lambda node: app_control(node, resource, phrases), "/".join(sorted(phrases)))

    def close() -> None:
        device.click(native("button2", {"Close", "Schließen"}))

    def verify_same_link(*, synced=False) -> None:
        node = device.wait_node(
            lambda observed: fixture_review(observed, True)
            and (not synced or any(line.strip() in {"Same on both sides", "Auf beiden Seiten gleich"}
                                    for line in (observed.get("text") or "").splitlines())),
            "one existing linked contact with the expected comparison state",
        )
        if contact_preview_identity(node) != raw_id:
            raise AssertionError("The source picker substituted a different Android contact")

    def review() -> None:
        _open_fixture_review(page, device, native)
        verify_same_link()
        device.click(native("button3", {"Review updates", "Änderungen prüfen"}))
        native("alertTitle", {"Choose one linked contact", "Einen verknüpften Kontakt auswählen"})
        device.click(native("text1", {f"{NAME} · #{raw_id}"}))
        native("alertTitle", {"Confirm Android changes", "Android-Änderungen bestätigen"})
        device.wait_node(lambda node: incoming_birthday_review(node, raw_id), "only the yearless birthday changes")

    verify_grants()
    _check_office_contact(page, office_url, OFFICE_BIRTHDAY)
    review()
    close()
    _check_office_contact(page, office_url, OFFICE_BIRTHDAY)
    review()
    device.click(native("button1", {"Apply to SimpleOffice", "In SimpleOffice übernehmen"}))
    native("alertTitle", {"Contact updated", "Kontakt aktualisiert"})
    device.click(native("button1", {"Show contacts again", "Kontakte erneut anzeigen"}))
    native("alertTitle", PREVIEW)
    verify_same_link(synced=True)
    close()
    verify_grants()
    _check_office_contact(page, office_url, DEVICE_BIRTHDAY)


def verify_revoked_contacts(serial: str, identity: tuple[str, str], open_webview, device) -> None:
    """Prove that a revoked Android source is locked again after process restart."""
    if (not re.fullmatch(r"emulator-[0-9]+", serial)
            or device.adb("shell", "getprop", "ro.hardware") not in {"ranchu", "goldfish"}):
        raise AssertionError("Only a disposable Android emulator is accepted")
    grants = source_grants(device.adb("shell", "dumpsys", "package", APP))
    if {key for key, granted in grants.items() if granted} != {"READ_CONTACTS", "WRITE_CONTACTS"}:
        raise AssertionError("Expected the two consented contact permissions before revocation")
    for permission in ("WRITE_CONTACTS", "READ_CONTACTS"):
        device.adb("shell", "pm", "revoke", "--user", "0", APP, "android.permission." + permission)
    # Revocation can kill the Android process; ensure there is no stale WebView or bridge.
    device.adb("shell", "am", "force-stop", APP)
    assert_no_source_grants(device)

    _, office_url = identity
    with open_webview(serial) as page:
        _check_office_contact(page, office_url, DEVICE_BIRTHDAY)
        response = page.goto(PAGE, wait_until="domcontentloaded")
        if response is None or response.status != 200 or page.url != PAGE:
            raise AssertionError("Could not reopen Android device sources after revocation")
        page.locator('[data-device-source="contacts-import"]').click()
        device.wait_node(
            lambda node: app_control(node, "message", REVOKED_CONSENT),
            "revoked contact consent instead of the previous native contact preview",
        )
        device.adb("shell", "input", "keyevent", "KEYCODE_BACK")
        assert_no_source_grants(device)
        _check_office_contact(page, office_url, DEVICE_BIRTHDAY)


def resume_contact_roundtrip(serial: str, identity: tuple[str, str], open_webview, device) -> None:
    """Instrumentation closes the app; close the old CDP connection first."""
    if not re.fullmatch(r"emulator-[0-9]+", serial):
        raise AssertionError("Only a disposable Android emulator is accepted")

    def instrument(stage: str) -> None:
        subprocess.run(["bash", "tools/run_android_contact_roundtrip_fixture.sh", serial, stage],
                       check=True, timeout=100)

    instrument("verify-exported")
    instrument("mutate-android")
    with open_webview(serial) as page:
        verify_birthday_conflict_cancellation(page, device, identity)
        verify_later_contact_edit(page, device, identity)
    instrument("verify-android-edited")
    print("simpleoffice_contact_birthday_conflict_cancellation=pass", flush=True)
    verify_revoked_contacts(serial, identity, open_webview, device)
