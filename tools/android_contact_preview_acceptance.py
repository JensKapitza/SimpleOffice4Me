"""Verify one synthetic contact through the regular WebView and embedded backend."""
from __future__ import annotations

import re
from collections.abc import Mapping
from xml.etree.ElementTree import Element

from tools.android_device_source_dialog_acceptance import (
    APP, IMPORT_CONSENT, PERMISSION_CONTROLLERS, SOURCE_GRANTS, PAGE,
    app_control, assert_no_source_grants, source_grants,
)

NAME = "SimpleOffice Acceptance Contact 721"
INITIAL_BIRTHDAY = "--02-29"
OFFICE_BIRTHDAY = "--08-09"
CONTACTS_PAGE = PAGE.split("/android/", 1)[0] + "/documents/contacts"
WRITE_TITLE = {"Update birthday on Android", "Geburtstag auf Android ändern"}
CONTACT_ROW = re.compile(rf"{NAME} · #[0-9]+")
SOURCE = re.compile(r"(?:On device|Auf dem Gerät) · [^\n]+ · #[0-9a-f]{6}")
ALLOW_RESOURCES = {f"{p}:id/permission_allow_button" for p in PERMISSION_CONTROLLERS}
PICKER = {"Choose an Android contact account", "Android-Kontaktkonto auswählen"}
PREVIEW = {"Review contact import", "Kontaktimport prüfen"}


def system_allow(node: Mapping[str, str]) -> bool:
    return (node.get("package") in PERMISSION_CONTROLLERS
            and node.get("enabled") == "true" and node.get("resource-id") in ALLOW_RESOURCES)


def fixture_review(node: Mapping[str, str] | Element, linked: bool) -> bool:
    if node.get("package") != APP or node.get("resource-id") != "android:id/message":
        return False
    lines = (node.get("text") or "").splitlines()
    counts = (("New: 0 · Already linked: 1", "Neu: 0 · Bereits verknüpft: 1") if linked
              else ("New: 1 · Already linked: 0", "Neu: 1 · Bereits verknüpft: 0"))
    return (sum(line in counts for line in lines) == 1
            and sum(CONTACT_ROW.fullmatch(line) is not None
                    for line in lines) == 1)


def verify_contact_import(page, device, *, verify_write=False) -> tuple[str, str] | None:
    if device.adb("shell", "getprop", "ro.hardware") not in {"ranchu", "goldfish"}:
        raise AssertionError("This acceptance runs on a disposable Android emulator only")
    assert_no_source_grants(device)
    response = page.goto(PAGE, wait_until="domcontentloaded")
    if response is None or response.status != 200 or page.url != PAGE:
        raise AssertionError("The ordinary APK did not open the local device-source page")

    def contact_permissions(*, write=False) -> None:
        actual = source_grants(device.adb("shell", "dumpsys", "package", APP))
        expected = {"READ_CONTACTS", "WRITE_CONTACTS"} if write else {"READ_CONTACTS"}
        if actual != {key: key in expected for key in SOURCE_GRANTS}:
            raise AssertionError("Only explicitly approved contact permissions may be present")

    def node(resource, phrases, label):
        return device.wait_node(lambda n: app_control(n, resource, phrases), label)

    def start_contact_picker() -> None:
        page.locator('[data-device-source="contacts-import"]').click()

    def select_fixture_source(*, wait_title=True) -> None:
        if wait_title:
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
    contact_permissions()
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
    contact_permissions()
    close()

    if verify_write:
        office_url = _edit_office_birthday(page)
        if page.goto(PAGE, wait_until="domcontentloaded").status != 200 or page.url != PAGE:
            raise AssertionError("Could not reopen the Android source after saving the contact")
        start_contact_picker()
        select_fixture_source()
        raw_id = _verify_birthday_write(device, node, select_fixture_source, contact_permissions, close)
        return (raw_id, office_url)
    return None


def _edit_office_birthday(page) -> str:
    from playwright.sync_api import expect

    result = page.goto(CONTACTS_PAGE, wait_until="domcontentloaded")
    if result is None or result.status != 200 or page.url != CONTACTS_PAGE:
        raise AssertionError("Could not open the local address book")
    row = page.locator("article").filter(has=page.get_by_role("heading", name=NAME, exact=True))
    expect(row).to_have_count(1)
    row.get_by_role("link", name=re.compile(r"^(Edit|Bearbeiten)$")).click()
    detail_url = page.url
    if not re.fullmatch(re.escape(CONTACTS_PAGE) + r"/[A-Za-z0-9_-]+", detail_url):
        raise AssertionError("The fixture did not open a single local contact")
    birthday = page.locator("#contact-birthday")
    expect(birthday).to_have_value(INITIAL_BIRTHDAY)
    birthday.fill(OFFICE_BIRTHDAY)
    with page.expect_navigation(url=detail_url, wait_until="domcontentloaded") as navigation:
        page.locator("form").filter(has=birthday).locator("button[type=submit]").click()
    if navigation.value is None or navigation.value.status != 200:
        raise AssertionError("The birthday form did not return to the same contact")
    expect(birthday).to_have_value(OFFICE_BIRTHDAY)
    return detail_url


def _review_birthday(device, node) -> None:
    node("alertTitle", PREVIEW, "linked contact preview before explicit write")
    device.click(node("button3", {"Review updates", "Änderungen prüfen"}, "review linked contact update"))
    node("alertTitle", {"Select a local device contact", "Lokalen Gerätekontakt auswählen"},
         "choose the local linked contact")
    device.click(device.wait_node(
        lambda n: n.get("package") == APP and n.get("resource-id") == "android:id/text1"
        and n.get("enabled") == "true" and CONTACT_ROW.fullmatch(n.get("text") or "") is not None,
        "select the exact synthetic contact",
    ))
    node("alertTitle", WRITE_TITLE, "review old and new birthday")
    device.wait_node(birthday_review, "both birthday values in the confirmed direction")


def birthday_review(node: Mapping[str, str]) -> bool:
    if node.get("package") != APP or node.get("resource-id") != "android:id/message":
        return False
    lines = (node.get("text") or "").splitlines()
    return (any(line in lines for line in (f"Birthday on Android: {INITIAL_BIRTHDAY}",
                                          f"Geburtstag auf Android: {INITIAL_BIRTHDAY}"))
            and any(line in lines for line in (f"Birthday in SimpleOffice: {OFFICE_BIRTHDAY}",
                                              f"Geburtstag in SimpleOffice: {OFFICE_BIRTHDAY}")))


def _verify_birthday_write(device, node, select_fixture_source, contact_permissions, close) -> str:
    _review_birthday(device, node)
    contact_permissions()
    device.click(node("button1", {"Allow write access", "Schreibzugriff erlauben"},
                      "request a separate Android write permission"))
    # Android may grant another permission in the same group without a system dialog.
    # Either way, the app must reopen a fresh picker instead of applying the old review.
    gate = device.wait_node(
        lambda n: system_allow(n) or app_control(n, "alertTitle", PICKER),
        "system write permission or fresh source picker",
    )
    permission_dialog = system_allow(gate)
    if permission_dialog:
        device.click(gate)
    select_fixture_source(wait_title=permission_dialog)
    contact_permissions(write=True)
    _review_birthday(device, node)  # proves requesting permission did not change the provider row
    device.click(node("button1", {"Apply to Android", "Auf Android übernehmen"},
                      "explicitly confirm writing the same linked contact"))
    node("alertTitle", {"Birthday updated", "Geburtstag aktualisiert"}, "confirmed Android write and readback")
    device.click(node("button1", {"Show contacts again", "Kontakte erneut anzeigen"}, "compare app and provider again"))
    node("alertTitle", PREVIEW, "contact preview after readback")
    synced = device.wait_node(
        lambda n: fixture_review(n, True) and any(
            line.strip() in {"Same on both sides", "Auf beiden Seiten gleich"}
            for line in (n.get("text") or "").splitlines()),
        "exactly one linked contact is synchronized",
    )
    contact_permissions(write=True)
    close()
    return contact_preview_identity(synced)


def contact_preview_identity(node: Mapping[str, str] | Element) -> str:
    if not fixture_review(node, True):
        raise AssertionError("Expected exactly one previously linked synthetic contact")
    text = node.get("text") or ""
    return next(line.rsplit("#", 1)[1] for line in text.splitlines() if CONTACT_ROW.fullmatch(line))
