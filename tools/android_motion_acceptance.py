"""Exercise actual SensorManager-to-WebView-to-store flow on a disposable AVD."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime
import hashlib
import math
import re
import subprocess
import time
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError, expect, sync_playwright

from tools.android_emulator_smoke import _adb
from tools.android_motion_fixture_http import COOKIE_VALUE, MotionFixture, webview_cookies
from tools.android_nfc_fallback_acceptance import APP, ORIGIN, webview_port

PAGE = ORIGIN + "/datalogger/android-motion"
OLD_VIEW_MARKER = "simpleoffice-motion-fixture-old-view"


def session_evidence(page):
    """Bounded synthetic session evidence; credentials are never logged."""
    csrf = page.locator("[data-motion-csrf]").input_value()
    cookies = webview_cookies(page, "/datalogger/channels")
    values = [entry.get("value") for entry in cookies if entry.get("name") == "session"]
    if (not isinstance(csrf, str) or not COOKIE_VALUE.fullmatch(csrf) or len(values) != 1
            or not isinstance(values[0], str) or not COOKIE_VALUE.fullmatch(values[0])):
        raise AssertionError("Expected a bounded synthetic native session and CSRF token")
    return csrf, hashlib.sha256(values[0].encode("ascii")).hexdigest()


def assert_only_local_page(browser, page, *, seconds=15):
    """The launcher must retire the old target, not merely hide or focus around it."""
    deadline = time.monotonic() + seconds
    local = []
    while time.monotonic() < deadline:
        try:
            # Pump pending CDP target notifications on the already selected page.
            page.evaluate("() => true")
        except PlaywrightError:
            pass
        local = [candidate for context in browser.contexts for candidate in context.pages
                 if not candidate.is_closed() and candidate.url.startswith(ORIGIN + "/")]
        if len(local) == 1 and local[0] is page:
            return
        time.sleep(0.25)
    raise AssertionError(f"Launcher replacement did not leave exactly one local WebView target (count={len(local)})")


def verify_fresh_launcher_session(page, lab, channel, old_evidence):
    assert page.evaluate("() => window.name") != OLD_VIEW_MARKER, "Launcher retained the old view marker"
    fresh_csrf, fresh_cookie = session_evidence(page)
    old_csrf, old_cookie = old_evidence
    assert fresh_csrf != old_csrf and fresh_cookie != old_cookie, "Launcher did not establish a fresh native session"
    cookies = webview_cookies(page, "/datalogger/channels")
    assert lab.samples(cookies, channel) == [], "Old preview changed persistent data"
    lab.reject_stale_motion_csrf(cookies, channel, old_csrf)
    assert lab.samples(cookies, channel) == [], "Stale CSRF attempted an unexpected persistent sample"
    print("Android motion: one fresh native WebView and previous CSRF rejected without saving", flush=True)


def open_motion(page):
    # Exercise a normal ready page. The WebView may still be applying response
    # cookies for navigation resources at DOMContentLoaded. Native capture
    # intentionally refuses any cookie change while checking authorization.
    page.goto(PAGE, wait_until="load")
    status = page.locator("[data-motion-status]")
    # The summary now counts all supported sensors. Verify the actual
    # per-sensor controls, not wording that no longer describes the page.
    for sensor in ("acceleration", "angular_speed"):
        control = page.locator(f'[data-motion-kind="{sensor}"]')
        availability = page.locator(f'[data-motion-availability="{sensor}"]')
        expect(control).to_be_enabled(timeout=20000)
        expect(availability).to_have_text("Verfügbar")
    return status


@contextmanager
def cookie_response_counts(page, phases, phase):
    """Record only bounded, fixed WebView resource categories; never header values."""
    allowed = {"document", "stylesheet", "script", "image", "font", "fetch", "xhr"}
    pending = []

    def observe(response):
        if response.url.startswith(ORIGIN + "/") and len(pending) < 96:
            pending.append((phase(), response))

    page.on("response", observe)
    try:
        yield
    finally:
        page.remove_listener("response", observe)
        for stage, response in pending:
            try:
                if response.header_value("set-cookie") is None:
                    continue
                kind = response.request.resource_type
                counts = phases.setdefault(stage, {})
                kind = kind if kind in allowed else "other"
                counts[kind] = counts.get(kind, 0) + 1
            except PlaywrightError:
                continue


def capture(page, status):
    measure = page.locator('[data-motion-kind="acceleration"]')
    expect(measure).to_be_enabled()
    responses = []

    def observe(response):
        if response.url.startswith(ORIGIN + "/") and len(responses) < 32:
            responses.append(response)

    page.on("response", observe)
    try:
        measure.click()
        expect(status).to_contain_text("Noch nicht gespeichert.", timeout=12000)
    except (AssertionError, PlaywrightError):
        # Diagnose competing WebView responses without printing cookies, URLs,
        # headers, or sensor values. Native loopback HTTP is not a WebView event.
        groups = {}
        for response in responses:
            try:
                if response.header_value("set-cookie") is not None:
                    kind = response.request.resource_type
                    groups[kind] = groups.get(kind, 0) + 1
            except PlaywrightError:
                continue
        print("Android motion: Set-Cookie response counts during capture:", groups, flush=True)
        raise
    finally:
        page.remove_listener("response", observe)
    magnitude = float(page.locator('[data-motion-save] [name="value"]').input_value())
    assert math.isfinite(magnitude) and 0 < magnitude <= 50, "Expected a gravity-bearing virtual accelerometer sample"
    return magnitude


@contextmanager
def motion_fixture(serial):
    # This is separate from the CDP tunnel. Synthetic setup/read requests
    # never apply their Set-Cookie responses to the active WebView.
    port = int(_adb("forward", "tcp:0", "tcp:8765", serial=serial, timeout=5).strip())
    try:
        yield MotionFixture(port)
    finally:
        _adb("forward", "--remove", f"tcp:{port}", serial=serial, timeout=5)


def fixture(page, lab):
    cookies = webview_cookies(page, "/datalogger/channels")
    csrf = page.locator("[data-motion-csrf]").input_value()
    return lab.create_channel(cookies, csrf)


def samples(page, lab, channel):
    return lab.samples(webview_cookies(page, f"/datalogger/channels/{channel}/data.json"), channel)


def navigation_is_resumed(activity_dump):
    return any(
        re.search(r"\b(?:topResumedActivity|mResumedActivity)\s*[:=]", line)
        and re.search(rf"\b{re.escape(APP)}/(?:{re.escape(APP)})?\.NavigationActivity\b", line)
        for line in activity_dump.splitlines()
    )


def launch(serial):
    # Use the launcher's NEW_TASK | RESET_TASK_IF_NEEDED flags so Home
    # re-entry follows the normal task path rather than an explicit intent alone.
    result = _adb("shell", "am", "start", "-W", "-a", "android.intent.action.MAIN",
                  "-c", "android.intent.category.LAUNCHER", "-f", "0x10200000",
                  "-n", f"{APP}/.BootstrapActivity",
                  serial=serial, timeout=45)
    assert "Status: ok" in result, "Android did not accept the SimpleOffice launcher intent"
    # am start -W only waits for BootstrapActivity, not native startup or
    # the NavigationActivity which hosts the actual WebView.
    deadline = time.monotonic() + 100
    while time.monotonic() < deadline:
        try:
            activities = _adb("shell", "dumpsys", "activity", "activities", serial=serial, timeout=5)
            if navigation_is_resumed(activities):
                return
        except (OSError, subprocess.SubprocessError):
            pass
        time.sleep(0.5)
    raise AssertionError("Android did not resume SimpleOffice NavigationActivity after launcher intent")


def verify_pause(page, lab, serial):
    assert page.url.startswith(ORIGIN + "/"), "Test was not attached to the bundled WebView"
    phase = "first_navigation"
    cookie_counts = {}
    try:
        with cookie_response_counts(page, cookie_counts, lambda: phase):
            open_motion(page)
            phase = "channel_setup"
            channel = fixture(page, lab)
            phase = "second_navigation"
            status = open_motion(page)
            phase = "first_capture"
            capture(page, status)
    except (AssertionError, PlaywrightError):
        print("Android motion: WebView Set-Cookie counts by phase:", cookie_counts, flush=True)
        raise
    save = page.locator('[data-motion-save] button[type="submit"]')
    page.locator("#motion-channel").select_option(channel)
    expect(save).to_be_enabled()
    assert samples(page, lab, channel) == [], "Sensor preview already changed persistent data"
    old_evidence = session_evidence(page)
    page.evaluate("marker => { window.name = marker; }", OLD_VIEW_MARKER)
    _adb("shell", "input", "keyevent", "KEYCODE_HOME", serial=serial)
    expect(save).to_be_disabled(timeout=15000)
    expect(page.locator('[data-motion-save] [name="value"]')).to_have_value("")
    assert page.evaluate("() => window.name") == OLD_VIEW_MARKER, "Home unexpectedly replaced the existing WebView"
    assert page.locator("[data-motion-csrf]").input_value() == old_evidence[0], "Home unexpectedly replaced the session CSRF"
    print("Android motion: background clears the unsaved preview", flush=True)
    return channel, old_evidence


def verify_history_navigation(page, lab, channel, old_evidence):
    status = open_motion(page)
    verify_fresh_launcher_session(page, lab, channel, old_evidence)
    capture(page, status)
    page.locator("#motion-channel").select_option(channel)
    history = page.locator("[data-motion-open-channel] button[type=submit]")
    expect(history).to_be_visible()
    with page.expect_response(
        lambda response: urlsplit(response.url).path == "/datalogger/android-motion/history"
        and response.request.method == "GET"
    ) as opened:
        history.click()
    assert opened.value.status == 303, "The measurement history did not use the fixed navigation endpoint"
    page.wait_for_url(f"{ORIGIN}/datalogger/channels/{channel}", wait_until="load")
    assert samples(page, lab, channel) == [], "Opening measurement history saved an unapproved sample"
    print("Android motion: history opens the selected channel without saving the sensor preview", flush=True)


def verify_save(page, lab, channel):
    status = open_motion(page)
    assert samples(page, lab, channel) == [], "Background cancellation wrote a sample"
    magnitude = capture(page, status)
    save = page.locator('[data-motion-save] button[type="submit"]')
    page.locator("#motion-channel").select_option(channel)
    assert samples(page, lab, channel) == [], "A second preview wrote an unexpected sample"
    with page.expect_response(lambda r: r.url == PAGE and r.request.method == "POST") as submitted:
        save.click()
    assert submitted.value.status == 303, "The explicit Save did not complete"
    # The save sets a flash in Flask's signed session; the ordinary redirect
    # consumes it and may set the session cookie again. Complete that real
    # navigation before starting another capture. A competing reload can
    # otherwise advance the cookie while the native guard checks it.
    page.wait_for_url(f"{ORIGIN}/datalogger/channels/{channel}", wait_until="load")
    expect(page.get_by_text("Bewegungsmesswert gespeichert.", exact=True)).to_be_visible()
    verify_saved_sample(page, lab, channel, magnitude)
    return magnitude


def verify_saved_sample(page, lab, channel, magnitude):
    row, = samples(page, lab, channel)
    assert row["value"] == magnitude and row["source_kind"] == "android_sensor", "Wrong saved observation"
    assert row["metadata"].get("observation") == "acceleration", "Unexpected stored motion metadata"
    assert row["time_basis"] == "device_reported" and row["saved_at"] == row["metadata"]["saved_at"], (
        "Actual Android capture time was not preserved separately from save time"
    )
    capture = datetime.fromisoformat(row["measured_at"])
    saved = datetime.fromisoformat(row["saved_at"])
    assert -5 <= (saved - capture).total_seconds() <= 3600, "Invalid saved Android capture timestamp"


def verify_foreground_screen_hold(page, lab):
    open_motion(page)
    channel = fixture(page, lab)
    # The channel list is rendered on navigation; the fixture POST does not
    # change the current WebView. Reload before selecting the new channel.
    status = open_motion(page)
    capture(page, status)
    page.locator("#motion-channel").select_option(channel)
    choice = page.locator("#motion-keep-awake")
    expect(choice).to_be_enabled()
    expect(choice).not_to_be_checked()
    choice.check()
    page.locator("[data-motion-run]").click()
    expect(page.locator("[data-motion-awake-status]")).to_contain_text("Bildschirm bleibt", timeout=12000)
    page.locator("[data-motion-stop]").click()
    expect(page.locator("[data-motion-awake-status]")).to_have_text("")
    print("Android motion: native foreground screen hold acknowledged during opted-in recording", flush=True)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--serial", required=True)
    serial = cli.parse_args().serial
    if not re.fullmatch(r"emulator-\d+", serial):
        cli.error("This test accepts disposable Android emulator serials only")
    if _adb("shell", "getprop", "ro.hardware", serial=serial).strip() not in {"ranchu", "goldfish"}:
        cli.error("Android hardware is not an emulator")
    with motion_fixture(serial) as lab:
        with android_page(serial) as page:
            channel, old_evidence = verify_pause(page, lab, serial)
        launch(serial)
        with android_page(serial, require_single_local=True) as page:
            verify_history_navigation(page, lab, channel, old_evidence)
            magnitude = verify_save(page, lab, channel)
            status = open_motion(page)
            capture(page, status)
            page.locator("#motion-channel").select_option(channel)
            expect(page.locator('[data-motion-save] button[type="submit"]')).to_be_enabled()
            verify_saved_sample(page, lab, channel, magnitude)
        _adb("shell", "am", "force-stop", APP, serial=serial)
        launch(serial)
        with android_page(serial) as page:
            open_motion(page)
            expect(page.locator('[data-motion-save] button[type="submit"]')).to_be_disabled()
            expect(page.locator('[data-motion-save] [name="value"]')).to_have_value("")
            verify_saved_sample(page, lab, channel, magnitude)
            verify_foreground_screen_hold(page, lab)
    print("Android motion: cold restart keeps exactly one committed sample and discards the unsaved preview", flush=True)
    print("simpleoffice_android_motion_native=pass", flush=True)


def choose_foreground(candidates):
    focused = [page for page, visible, focus in candidates if visible and focus]
    if len(focused) == 1:
        return focused[0]
    visible = [page for page, visible, _ in candidates if visible]
    return visible[0] if len(visible) == 1 else None


def foreground_page(browser, *, seconds=45):
    # Launcher re-entry can add another Activity/WebView while the previous
    # one remains a debuggable target. Never trust the DevTools list order.
    deadline = time.monotonic() + seconds
    candidates = []
    while time.monotonic() < deadline:
        candidates = []
        for context in browser.contexts:
            for page in context.pages:
                if not page.url.startswith(ORIGIN + "/") or page.is_closed():
                    continue
                try:
                    visible, focused = page.evaluate(
                        "() => [document.visibilityState === 'visible', document.hasFocus()]"
                    )
                    candidates.append((page, visible, focused))
                except PlaywrightError:
                    continue
        selected = choose_foreground(candidates)
        if selected is not None:
            return selected
        contexts = browser.contexts
        if not candidates and contexts:
            try:
                # The sync Playwright loop only receives a new target while
                # dispatching an API call. Sleeping alone misses an empty-context handoff.
                contexts[0].wait_for_event("page", timeout=250)
            except PlaywrightError:
                pass
        else:
            time.sleep(0.25)
    visibility = [(visible, focused) for _, visible, focused in candidates]
    raise AssertionError(f"No unique foreground SimpleOffice WebView; local target visibility/focus: {visibility}")


@contextmanager
def android_page(serial, *, require_single_local=False):
    port = webview_port(serial)
    try:
        with sync_playwright() as runtime:
            browser = runtime.chromium.connect_over_cdp(
                f"http://127.0.0.1:{port}", no_defaults=True, timeout=15000
            )
            page = foreground_page(browser)
            if require_single_local:
                assert_only_local_page(browser, page)
            page.set_default_timeout(20000)
            page.wait_for_url(ORIGIN + "/**", timeout=60000)
            yield page
    finally:
        _adb("forward", "--remove", f"tcp:{port}", serial=serial, timeout=5)


if __name__ == "__main__":
    main()
