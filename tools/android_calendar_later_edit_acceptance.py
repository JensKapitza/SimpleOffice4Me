"""Read-only-in-Android acceptance of a later synthetic native calendar edit."""
from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import timedelta
from typing import TYPE_CHECKING

from tools.android_calendar_roundtrip_acceptance import CALENDAR_PAGE, DESTINATION, EXPORTED, CalendarRoundtrip
from tools.android_device_source_dialog_acceptance import APP, assert_no_source_grants, source_grants

if TYPE_CHECKING:
    from datetime import date
    from playwright.sync_api import Page

ANDROID_EDITED_TITLE = "SimpleOffice Android Edited Appointment 724"
FIXTURE_ROOM = "Synthetic room 724"
REVOKED_CALENDAR_CONSENT = ("Android access was revoked.", "Der Android-Zugriff wurde widerrufen.")


def review_matches(node: Mapping[str, str], android_id: str) -> bool:
    if node.get("package") != APP or node.get("resource-id") != "android:id/message":
        return False
    actual = (node.get("text") or "").splitlines()
    info = {
        "Only these fields in the linked SimpleOffice appointment will change. Android is not modified.",
        "Nur diese Felder im verknüpften SimpleOffice-Termin ändern sich. Android bleibt unverändert.",
    }
    return (
        actual[:2] == [f"{ANDROID_EDITED_TITLE} · #{android_id}", f"→ {DESTINATION}"]
        and [line for line in actual[2:] if line] in
        [[text, f"{label}: {ANDROID_EDITED_TITLE}"] for text in info for label in ("Title", "Titel")]
    )


def current_office_appointment(page: Page, *, day: date, title: str) -> str:
    """Read the actual existing appointment, never submit its web form."""
    from playwright.sync_api import expect

    url = f"{CALENDAR_PAGE}?month={day:%Y-%m}"
    response = page.goto(url, wait_until="domcontentloaded")
    if response is None or response.status != 200 or page.url != url:
        raise AssertionError("Could not read the owned local calendar month")
    trigger = page.locator("#calendar-event-list button").filter(
        has=page.locator("strong", has_text=re.compile(rf" · {re.escape(title)}$")),
    )
    expect(trigger).to_have_count(1)
    target = trigger.get_attribute("data-bs-target") or ""
    if not re.fullmatch(r"#calendar-event-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", target):
        raise AssertionError("The linked appointment must keep a stable SimpleOffice identity")
    trigger.click()
    event_id = target.removeprefix("#calendar-event-")
    form = page.locator(target).locator(f'form[action="/documents/calendar/{event_id}"]')
    expect(form).to_be_visible()
    for field, value in {
        "calendar_id": "default", "start": day.isoformat(),
        "end": (day + timedelta(days=2)).isoformat(), "title": title, "location": FIXTURE_ROOM,
    }.items():
        expect(form.locator(f'[name="{field}"]')).to_have_value(value)
    return event_id


def verify_later_android_edit(flow: CalendarRoundtrip, expected_android_id: str) -> str:
    """After a native-only edit, check cancellation, success and same-row comparison."""
    if not re.fullmatch(r"[1-9][0-9]{0,18}", expected_android_id):
        raise AssertionError("Expected the previously verified Android fixture identity")
    if flow.device.adb("shell", "getprop", "ro.hardware") not in {"ranchu", "goldfish"}:
        raise AssertionError("This acceptance requires a disposable emulator")
    grants = source_grants(flow.device.adb("shell", "dumpsys", "package", APP))
    flow.permissions(write=True)  # Existing grants from the earlier Office-to-device roundtrip.
    office_id = current_office_appointment(flow.page, day=flow.day, title=EXPORTED)

    def review() -> None:
        flow.go_to_sources()
        flow.start_import()
        flow.choose_scope()
        if flow.preview(ANDROID_EDITED_TITLE, linked=True) != expected_android_id:
            raise AssertionError("The import review did not use the already-linked Android event")
        flow.click("button3", "open linked device edit review", "Review updates", "Änderungen prüfen")
        flow.node("alertTitle", "existing linked appointment", "Choose one linked appointment",
                  "Einen verknüpften Termin auswählen")
        flow.click("text1", "select only the revised synthetic row",
                   f"{flow.day.isoformat()} · {ANDROID_EDITED_TITLE} · #{expected_android_id}")
        flow.node("alertTitle", "confirm only an Android-to-Office edit", "Confirm Android changes",
                  "Android-Änderungen bestätigen")
        flow.device.wait_node(lambda node: review_matches(node, expected_android_id), "only the reviewed title changes")

    review()
    flow.close()
    if current_office_appointment(flow.page, day=flow.day, title=EXPORTED) != office_id:
        raise AssertionError("Cancel must not change the stored appointment")
    review()
    flow.click("button1", "confirm exactly one update in SimpleOffice",
               "Apply to SimpleOffice", "In SimpleOffice übernehmen")
    flow.node("alertTitle", "local appointment update receipt", "Appointment updated", "Termin aktualisiert")
    flow.click("button1", "check the linked appointment again", "Show appointments again", "Termine erneut anzeigen")
    if flow.preview(ANDROID_EDITED_TITLE, linked=True, synced=True) != expected_android_id:
        raise AssertionError("Android-to-Office acceptance changed the source event identity")
    flow.close()
    if source_grants(flow.device.adb("shell", "dumpsys", "package", APP)) != grants:
        raise AssertionError("The Android-side edit must not request additional Android permissions")
    if current_office_appointment(flow.page, day=flow.day, title=ANDROID_EDITED_TITLE) != office_id:
        raise AssertionError("The update should not create another SimpleOffice appointment")
    return office_id


def verify_revoked_calendar(serial: str, day: date, office_id: str, open_webview, device) -> None:
    """Verify revocation in the ordinary APK without granting access again."""
    if (not re.fullmatch(r"emulator-[0-9]+", serial)
            or device.adb("shell", "getprop", "ro.hardware") not in {"ranchu", "goldfish"}):
        raise AssertionError("Only a disposable Android emulator is accepted")
    if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", office_id):
        raise AssertionError("Expected the previously verified SimpleOffice appointment identity")
    grants = source_grants(device.adb("shell", "dumpsys", "package", APP))
    if {key for key, granted in grants.items() if granted} != {"READ_CALENDAR", "WRITE_CALENDAR"}:
        raise AssertionError("Expected only the two consented calendar permissions before revocation")
    for permission in ("WRITE_CALENDAR", "READ_CALENDAR"):
        device.adb("shell", "pm", "revoke", "--user", "0", APP, "android.permission." + permission)
    # Revocation can kill the app. Do not retain the old process or WebView.
    device.adb("shell", "am", "force-stop", APP)
    assert_no_source_grants(device)

    with open_webview(serial) as page:
        flow = CalendarRoundtrip(page, device, day)
        flow.go_to_sources()
        flow.start_import()
        flow.node("message", "revoked calendar access instead of a native preview", *REVOKED_CALENDAR_CONSENT)
        device.adb("shell", "input", "keyevent", "KEYCODE_BACK")
        assert_no_source_grants(device)
        if current_office_appointment(page, day=day, title=ANDROID_EDITED_TITLE) != office_id:
            raise AssertionError("The previously confirmed SimpleOffice appointment changed after revocation")
    assert_no_source_grants(device)
