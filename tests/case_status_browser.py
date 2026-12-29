"""Case-status keyboard acceptance in the existing authenticated case journey."""


def verify_case_status_keyboard(page, expect, de, members, expected_members):
    current = page.locator("[data-case-current-status]")
    expect(current).to_have_text("Nicht festgelegt" if de else "Not set")
    select = page.locator("#case-status")
    expect(select).to_have_accessible_name("Aktenstatus ändern" if de else "Change case status")
    expect(select).to_have_attribute("aria-labelledby", "case-status-label")
    help_name = "Hilfe: Aktueller Bearbeitungsstand dieses Eintrags." if de else "Help: Current processing state of this entry."
    help_button = page.locator('label[for="case-status"]').get_by_role("button", name=help_name, exact=True)
    expect(help_button).to_be_visible()
    expect(help_button).to_have_attribute("tabindex", "0")
    help_id = help_button.get_attribute("id")
    assert help_id and set(select.get_attribute("aria-describedby").split()) == {"case-status-help", help_id}
    expect(page.locator("#case-status-help")).to_be_visible()
    expect(select).to_have_value("")
    select.focus()
    expect(select).to_be_focused()
    page.keyboard.press("End")
    expect(select).to_have_value("closed")
    save = page.get_by_role("button", name="Status speichern" if de else "Save status", exact=True)
    for _ in range(4):
        page.keyboard.press("Tab")
        if save.evaluate("element => element === document.activeElement"):
            break
    expect(save).to_be_focused()
    with page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith("/status")) as changed:
        page.keyboard.press("Enter")
    assert changed.value.status == 303
    expect(current).to_have_text("Abgeschlossen" if de else "Closed")
    expect(select).to_have_value("closed")
    expect(page.locator('input[name="expected_status"]')).to_have_value("closed")
    expect(members).to_have_text(expected_members)
    assert page.locator("body").evaluate("body => body.scrollWidth") <= page.viewport_size["width"] + 2


def verify_status_then_create_second_case(page, expect, de, members, expected_members, language):
    verify_case_status_keyboard(page, expect, de, members, expected_members)
    second_title = f"Zweite Testakte {language}"
    name = page.locator("#case-title")
    name.fill(second_title)
    name.press("Tab")
    page.keyboard.press("Enter")
    expect(page.locator("#case-file-heading")).to_have_text(second_title)
    expect(page.locator("[data-case-current-status]")).to_have_text("Nicht festgelegt" if de else "Not set")
    return second_title
