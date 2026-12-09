"""Common local calendar-form step for synthetic Android return acceptance."""
from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import date, timedelta
from typing import TYPE_CHECKING

from tools.android_contact_preview_acceptance import system_allow
from tools.android_device_source_dialog_acceptance import (
    APP, IMPORT_CONSENT, PAGE, SOURCE_GRANTS, app_control, assert_no_source_grants, source_grants,
)

if TYPE_CHECKING:
    from playwright.sync_api import Page

CALENDAR_PAGE = "http://127.0.0.1:8765/documents/calendar"
PICKED = "SimpleOffice Acceptance Calendar 724"
OTHER = "SimpleOffice Unselected Calendar 724"
INITIAL = "SimpleOffice Acceptance Appointment 724"
EDITED = "SimpleOffice Reviewed Appointment 724"
EXPORTED = f"[PRIVAT] {EDITED}"
DESTINATION = "Persönlich"
PICKER = {"Choose an Android calendar", "Android-Kalender auswählen"}
PREVIEW = {"Review calendar import", "Kalenderimport prüfen"}
IN_SYNC = {"Same on both sides", "Auf beiden Seiten gleich"}


def edit_all_day_title(
    page: Page, *, before_title: str, after_title: str, start: date, end: date, calendar: str,
) -> None:
    """Edit a uniquely found fixture via the regular calendar UI without changing its span."""
    from playwright.sync_api import expect

    url = f"{CALENDAR_PAGE}?month={start:%Y-%m}"
    response = page.goto(url, wait_until="domcontentloaded")
    if response is None or response.status != 200 or page.url != url:
        raise AssertionError("Could not open the fixture's local calendar month")
    trigger = page.locator("#calendar-event-list button").filter(
        has=page.locator("strong", has_text=re.compile(rf" · {re.escape(before_title)}$")),
    )
    expect(trigger).to_have_count(1)
    target = trigger.get_attribute("data-bs-target") or ""
    if not re.fullmatch(r"#calendar-event-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", target):
        raise AssertionError("Expected the detail dialog for one stable appointment")
    trigger.click()
    event_id = target.removeprefix("#calendar-event-")
    form = page.locator(target).locator(f'form[action="/documents/calendar/{event_id}"]')
    expect(form).to_be_visible()
    expect(form.locator('[name="calendar_id"]')).to_have_value(calendar)
    expect(form.locator('[name="start"]')).to_have_value(start.isoformat())
    expect(form.locator('[name="end"]')).to_have_value(end.isoformat())
    title = form.locator('[name="title"]')
    expect(title).to_have_value(before_title)
    title.fill(after_title)
    form.locator("[data-appointment-context]").select_option("private")
    expected = f"[PRIVAT] {after_title}"
    with page.expect_navigation(url=CALENDAR_PAGE, wait_until="domcontentloaded") as navigation:
        form.locator('button[type="submit"]').click()
    if navigation.value is None or navigation.value.status != 200:
        raise AssertionError("Saving the synthetic appointment did not return to the calendar")
    saved = page.goto(url, wait_until="domcontentloaded")
    if saved is None or saved.status != 200 or page.url != url:
        raise AssertionError("Could not verify the saved appointment")
    reopened = page.locator(f'#calendar-event-list button[data-bs-target="{target}"]')
    expect(reopened).to_contain_text(expected)
    reopened.click()
    expect(title).to_have_value(expected)
    expect(form.locator('[name="calendar_id"]')).to_have_value(calendar)
    expect(form.locator('[name="start"]')).to_have_value(start.isoformat())
    expect(form.locator('[name="end"]')).to_have_value(end.isoformat())


DUPLICATE_IMPORT_HINTS = (
    "If you already import this calendar through another route (for example Google), use just one route. "
    "Otherwise the same event may appear twice.",
    "Wenn du diesen Kalender bereits auf einem anderen Weg importierst (z. B. direkt aus Google), "
    "nutze nur einen Importweg. Sonst können Termine doppelt erscheinen.",
)


def _calendar_preview_id(
    node: Mapping[str, str], day: date, title: str, *, linked: bool, synced: bool = False,
) -> str | None:
    if node.get("package") != APP or node.get("resource-id") != "android:id/message":
        return None
    lines = (node.get("text") or "").splitlines()
    counts = ({"New: 0 · Already linked: 1", "Neu: 0 · Bereits verknüpft: 1"} if linked
              else {"New: 1 · Already linked: 0", "Neu: 1 · Bereits verknüpft: 0"})
    if not {PICKED, f"→ {DESTINATION}"}.issubset(lines) or sum(line in counts for line in lines) != 1:
        return None
    if sum(line in DUPLICATE_IMPORT_HINTS for line in lines) != 1:
        return None
    if synced and not any(line.strip() in IN_SYNC for line in lines):
        return None
    rows = [match[1] for line in lines
            if (match := re.fullmatch(rf"{day.isoformat()} · {re.escape(title)} · #([1-9][0-9]*)", line))]
    return rows[0] if len(rows) == 1 else None


def _calendar_export_review(node: Mapping[str, str], expected_id: str) -> bool:
    if node.get("package") != APP or node.get("resource-id") != "android:id/message":
        return False
    lines = (node.get("text") or "").splitlines()
    required = {f"{INITIAL} · #{expected_id}", f"→ {PICKED}", f"Android: {INITIAL}",
                f"SimpleOffice: {EXPORTED}"}
    return required.issubset(lines) and sum(line.startswith("SimpleOffice: ") for line in lines) == 1


class CalendarRoundtrip:
    def __init__(self, page: Page, device, day: date):
        self.page, self.device, self.day = page, device, day

    def node(self, resource: str, label: str, *phrases: str):
        return self.device.wait_node(lambda n: app_control(n, resource, set(phrases)), label)

    def click(self, resource: str, label: str, *phrases: str) -> None:
        self.device.click(self.node(resource, label, *phrases))

    def go_to_sources(self) -> None:
        response = self.page.goto(PAGE, wait_until="domcontentloaded")
        if response is None or response.status != 200 or self.page.url != PAGE:
            raise AssertionError("Could not open the ordinary APK calendar source page")

    def start_import(self) -> None:
        self.page.locator('[data-device-source="calendar-import"]').click()

    def permissions(self, *, write: bool) -> None:
        expected = {"READ_CALENDAR", "WRITE_CALENDAR"} if write else {"READ_CALENDAR"}
        actual = source_grants(self.device.adb("shell", "dumpsys", "package", APP))
        if actual != {key: key in expected for key in SOURCE_GRANTS}:
            raise AssertionError("No unchosen calendar or contact permission may be granted")

    def choose_scope(self, *, wait_title: bool = True) -> None:
        if wait_title:
            self.node("alertTitle", "Android source picker", *PICKER)
        for name in (OTHER, PICKED):
            row = self.device.wait_node(
                lambda n: n.get("package") == APP and n.get("resource-id") == "android:id/text1"
                and n.get("enabled") == "true"
                and re.fullmatch(rf"{re.escape(name)} · #[1-9][0-9]*", n.get("text") or "") is not None,
                "exact synthetic calendar picker row",
            )
            if name == PICKED:
                self.device.click(row)
        self.node("alertTitle", "SimpleOffice calendar destination picker",
                  "Choose your SimpleOffice calendar", "Eigenen SimpleOffice-Kalender auswählen")
        self.click("text1", "explicitly choose the owned default destination", DESTINATION)
        self.node("alertTitle", "UTC calendar range picker", "Event starts within (UTC)", "Termin beginnt im Zeitraum (UTC)")
        self.click("text1", "select the bounded next-30-day range", "Next 30 days", "Nächste 30 Tage")

    def preview(self, title: str, *, linked: bool, synced: bool = False) -> str:
        self.node("alertTitle", "calendar preview", *PREVIEW)
        show = self.device.wait_node(
            lambda n: _calendar_preview_id(n, self.day, title, linked=linked, synced=synced) is not None,
            "exact calendar, destination, appointment and comparison state",
        )
        result = _calendar_preview_id(show, self.day, title, linked=linked, synced=synced)
        if result is None:
            raise AssertionError("Calendar fixture identity missing from preview")
        return result

    def close(self) -> None:
        self.click("button2", "close calendar dialog", "Close", "Schließen")

    def review(self, expected: str) -> None:
        if self.preview(INITIAL, linked=True) != expected:
            raise AssertionError("Calendar return no longer references the imported provider row")
        self.click("button3", "open linked appointment update review", "Review updates", "Änderungen prüfen")
        self.node("alertTitle", "local appointment picker", "Choose a local appointment", "Lokalen Android-Termin auswählen")
        self.click("text1", "choose the exact linked local appointment", f"{self.day.isoformat()} · {INITIAL} · #{expected}")
        self.node("alertTitle", "local calendar write review", "Update local Android appointment", "Lokalen Android-Termin ändern")
        self.device.wait_node(lambda n: _calendar_export_review(n, expected), "only the expected title may change")

    def verify(self) -> str:
        if self.device.adb("shell", "getprop", "ro.hardware") not in {"ranchu", "goldfish"}:
            raise AssertionError("This acceptance requires a disposable emulator")
        assert_no_source_grants(self.device)
        self.go_to_sources()
        self.start_import()
        self.node("message", "calendar import consent", *IMPORT_CONSENT)
        self.click("button1", "request Android read permission", "Request access", "Zugriff anfragen")
        self.device.click(self.device.wait_node(system_allow, "approve calendar read only"))
        self.choose_scope()
        self.permissions(write=False)
        identity = self.preview(INITIAL, linked=False)
        self.close()
        self.start_import()
        self.choose_scope()
        if self.preview(INITIAL, linked=False) != identity:
            raise AssertionError("Cancelled calendar preview changed the fixture")
        self.click("button1", "confirm exactly one calendar import", "Import new events", "Neue Termine übernehmen")
        self.node("alertTitle", "calendar import receipt", "Calendar import complete", "Kalenderimport abgeschlossen")
        self.node("message", "one imported appointment", "Created: 1", "Übernommen: 1")
        self.close()

        edit_all_day_title(
            self.page, before_title=INITIAL, after_title=EDITED,
            start=self.day, end=self.day + timedelta(days=2), calendar="default",
        )
        self.go_to_sources()
        self.start_import()
        self.choose_scope()
        self.review(identity)
        self.permissions(write=False)
        self.click("button1", "explicitly request calendar write permission",
                   "Allow write access", "Schreibzugriff erlauben")
        gate = self.device.wait_node(
            lambda n: system_allow(n) or app_control(n, "alertTitle", PICKER),
            "system write permission or reopened source picker",
        )
        prompt = system_allow(gate)
        if prompt:
            self.device.click(gate)
        self.choose_scope(wait_title=prompt)
        self.permissions(write=True)
        self.review(identity)  # permission alone still shows the unchanged provider title
        self.click("button1", "explicitly apply only the reviewed edit", "Apply to Android", "Auf Android übernehmen")
        self.node("alertTitle", "calendar write/readback receipt", "Appointment updated", "Termin aktualisiert")
        self.click("button1", "compare the same linked appointment again", "Show appointments again", "Termine erneut anzeigen")
        if self.preview(EXPORTED, linked=True, synced=True) != identity:
            raise AssertionError("The Android calendar write replaced the old provider identity")
        self.permissions(write=True)
        self.close()
        return identity
