"""Exercise the real APK NFC finder on a disposable emulator without active NFC."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import date
from http.client import HTTPConnection, HTTPException
import json
import os
import re
import subprocess
import time

from tools.android_emulator_smoke import _adb
from tools.android_sms_download_acceptance import Device

APP = "de.simpleoffice4me.android"
ORIGIN = "http://127.0.0.1:8765"
LOOKUP = "/inventory/nfc-find"
FIXTURE = "04AA12FF"
READER_FALLBACK = re.compile(r"No direct NFC reader|Kein NFC-Direktleser|Enable NFC in Android|NFC in den Android-Einstellungen")


class NativeSourceDevice(Device):
    def nodes(self):
        try:
            return super().nodes()
        except subprocess.CalledProcessError as error:
            if error.returncode != 137 or error.cmd[-4:-1] != ["shell", "uiautomator", "dump"]:
                raise
            # A killed dump is no observation. Read the hierarchy once more;
            # never replay a tap or turn a second failure into a pass.
            time.sleep(0.35)
            return super().nodes()


def webview_port(serial):
    deadline = time.monotonic() + 150
    while time.monotonic() < deadline:
        port = None
        ready = False
        try:
            pids = _adb("shell", "pidof", APP, serial=serial, timeout=5).split()
            if not pids or not pids[0].isdecimal():
                time.sleep(1)
                continue
            port = int(_adb("forward", "tcp:0", f"localabstract:webview_devtools_remote_{pids[0]}",
                            serial=serial, timeout=5).strip())
            http = HTTPConnection("127.0.0.1", port, timeout=3)
            try:
                http.request("GET", "/json/list")
                reply = http.getresponse()
                ready = reply.status == 200 and any(
                    item.get("type") == "page" for item in json.loads(reply.read(65536))
                )
            finally:
                http.close()
            if ready:
                return port
        except (OSError, HTTPException, ValueError, subprocess.SubprocessError):
            pass
        finally:
            if port is not None and not ready:
                _adb("forward", "--remove", f"tcp:{port}", serial=serial, timeout=5)
        time.sleep(1)
    raise AssertionError("No app WebView became available over the exact ADB socket")


def wait_native_nfc(page, *, timeout=15000):
    # The APK injects the shim in WebViewClient.onPageFinished. A visible
    # HTML control after DOMContentLoaded does not prove that callback ran.
    page.wait_for_function(
        """() => location.pathname === '/inventory'
            && document.readyState === 'complete'
            && typeof window.SimpleOfficeNativeNfc?.start === 'function'""",
        polling=100,
        timeout=timeout,
    )


def verify(page):
    from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout

    console_errors, script_errors = [], []
    page.on("console", lambda message: console_errors.append(True) if message.type == "error" else None)
    page.on("pageerror", lambda _error: script_errors.append(True))
    page.wait_for_url(f"{ORIGIN}/**", timeout=120000)
    page.goto(f"{ORIGIN}/inventory", wait_until="domcontentloaded")
    panel = page.locator("#inventory-nfc-find")
    button = panel.locator("[data-nfc-find-scan]")
    status = panel.locator("[data-nfc-find-status]")
    uid = panel.locator("#nfc-find-uid")
    button.wait_for(state="visible")
    try:
        wait_native_nfc(page)
    except PlaywrightTimeout as error:
        try:
            state = page.evaluate("""() => ({
                complete: document.readyState === 'complete',
                local: location.origin === 'http://127.0.0.1:8765',
                page: location.pathname === '/inventory',
                native: typeof window.SimpleOfficeAndroid === 'object',
                shim: typeof window.SimpleOfficeNativeNfc?.start === 'function',
            })""")
        except PlaywrightError:
            state = {}
        print("Android NFC readiness:", state, "console_errors=", len(console_errors),
              "script_errors=", len(script_errors), flush=True)
        raise AssertionError("Native NFC bridge did not become ready on the inventory page") from error
    requests = []

    def seen(request):
        if request.url == ORIGIN + LOOKUP:
            requests.append(request.method)

    page.on("request", seen)
    button.click()
    status.filter(has_text=READER_FALLBACK).wait_for()
    assert not requests, "NFC failure incorrectly triggered a lookup"
    if "Direktleser" in status.inner_text() or "direct NFC reader" in status.inner_text():
        assert uid.evaluate("(field) => document.activeElement === field"), "Fallback did not focus the UID field"
    print("Android NFC finder displays the native no-reader/disabled fallback", flush=True)
    uid.fill(FIXTURE)
    with page.expect_response(lambda reply: reply.url == ORIGIN + LOOKUP and reply.request.method == "POST") as result:
        panel.locator('button[type="submit"]').click()
    reply = result.value
    assert reply.status == 200 and reply.request.post_data_json == {"uid": FIXTURE}, "Manual UID did not reach lookup"
    assert reply.json()["matches"] == [], "Disposable empty inventory unexpectedly matched a UID"
    status.filter(has_text=re.compile(r"No item has this tag|Kein Gegenstand mit diesem Tag")).wait_for()
    assert requests == ["POST"] and page.url == f"{ORIGIN}/inventory", "Fallback sent extra requests or navigated"
    assert page.locator("#nfc-id").input_value() == "", "Manual finder changed the capture form"
    print("simpleoffice_nfc_native_fallback=pass", flush=True)


@contextmanager
def apk_webview(serial):
    from playwright.sync_api import sync_playwright

    launch = _adb("shell", "am", "start", "-W", "-a", "android.intent.action.MAIN",
                  "-c", "android.intent.category.LAUNCHER", "-n", f"{APP}/.BootstrapActivity",
                  serial=serial, timeout=45)
    if "Status: ok" not in launch:
        raise AssertionError("Android launcher did not start the APK")
    port = webview_port(serial)
    completed = False
    try:
        with sync_playwright() as runtime:
            browser = runtime.chromium.connect_over_cdp(
                f"http://127.0.0.1:{port}", no_defaults=True, timeout=15000,
            )
            pages = browser.contexts[0].pages
            if len(pages) != 1:
                pages = [p for p in pages if p.url.startswith(ORIGIN + "/") and
                         p.evaluate("() => document.visibilityState === 'visible' && document.hasFocus()")]
            if len(pages) != 1:
                raise AssertionError("Exactly one active bundled WebView is required")
            page = pages[0]
            page.set_default_timeout(25000)
            page.wait_for_url(f"{ORIGIN}/**", timeout=120000)
            yield page
        completed = True
    finally:
        try:
            _adb("forward", "--remove", f"tcp:{port}", serial=serial, timeout=5)
        except (OSError, subprocess.SubprocessError):
            if completed:
                raise
            print("simpleoffice_android_cdp_cleanup=failed_after_primary_failure", flush=True)


def verify_offline_photo_ocr(page):
    from tools.android_photo_ocr_acceptance import verify as verify_photo_ocr

    verify_photo_ocr(page)
    print("simpleoffice_android_native_photo_ocr_offline=pass", flush=True)


def verify_native_photo_capture(page, serial):
    from tools.android_photo_capture_acceptance import verify as verify_photo_capture

    verify_photo_capture(page, serial)
    print("simpleoffice_android_native_capture_intents=pass", flush=True)


# API 35 WindowManager's InsetsSource.dump (not a guessed dp or the app's
# own padding): https://android.googlesource.com/platform/frameworks/base/+/refs/tags/android-15.0.0_r5/core/java/android/view/InsetsSource.java
_RECT = r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]"
_SOURCE = re.compile(
    rf"(?m)^\s*InsetsSource id=[0-9a-f]+ type=(statusBars|navigationBars|displayCutout|ime) "
    rf"frame={_RECT}(?: visibleFrame=\[-?\d+,-?\d+\]\[-?\d+,-?\d+\])? visible=(true|false)\b"
)


def system_content_bounds(dump, width, height, *, keyboard):
    """Use visible system source frames from the API 35 portrait test display."""
    sources = {}
    for match in _SOURCE.finditer(dump):
        kind, *coords, visible = match.groups()
        if visible == "true":
            frame = tuple(map(int, coords))
            if frame[0] < frame[2] and frame[1] < frame[3]:
                sources.setdefault(kind, set()).add(frame)
    status = sources.get("statusBars", set())
    navigation = sources.get("navigationBars", set())
    ime = sources.get("ime", set())
    if len(status) != 1 or len(navigation) > 1 or len(ime) > 1:
        raise AssertionError("Expected unambiguous measured Android system bar frames")
    if not keyboard and len(navigation) != 1:
        raise AssertionError("Navigation bar must be visible with the keyboard closed")
    if bool(ime) != keyboard:
        raise AssertionError("Android keyboard visibility does not match the requested state")
    top = next(iter(status))
    if not (top[0] == 0 and top[1] == 0 and top[2] == width and 0 < top[3] < height):
        raise AssertionError("Expected a visible status bar on the portrait display")
    bottom = height
    for frame in navigation:
        if not (frame[0] == 0 and frame[2] == width and frame[3] == height and 0 < frame[1] < height):
            raise AssertionError("Expected a visible bottom-edge navigation bar")
        bottom = min(bottom, frame[1])
    for frame in ime:
        if not (frame[0] == 0 and frame[2] == width and frame[3] >= bottom and 0 < frame[1] < bottom):
            raise AssertionError("Expected a bottom-edge keyboard, overlapping or meeting the navigation bar")
        bottom = min(bottom, frame[1])
    left, top_edge, right = 0, top[3], width
    for frame in sources.get("displayCutout", set()):
        # The API reports cutout safe insets as edge-aligned source rectangles.
        sides = (frame[0] == 0 and frame[3] - frame[1] == height,
                 frame[1] == 0 and frame[2] - frame[0] == width,
                 frame[2] == width and frame[3] - frame[1] == height,
                 frame[3] == height and frame[2] - frame[0] == width)
        if sum(sides) != 1:
            raise AssertionError("Unexpected Android display cutout source")
        if sides[0]: left = max(left, frame[2])
        if sides[1]: top_edge = max(top_edge, frame[3])
        if sides[2]: right = min(right, frame[0])
        if sides[3]: bottom = min(bottom, frame[1])
    if not (left < right and top_edge < bottom):
        raise AssertionError("Measured Android insets left no content area")
    return left, top_edge, right, bottom


def assert_measured_content(bounds, expected, viewport):
    # Native coordinates plus actual CSS visual-viewport dimensions in pixels.
    # The latter detects a full-display WebView hidden under clipped accessibility
    # bounds, as well as duplicate padding that needlessly shrinks usable space.
    if bounds != expected:
        raise AssertionError(("Android WebView does not match the measured safe rectangle", bounds, expected))
    width, height = expected[2] - expected[0], expected[3] - expected[1]
    if abs(viewport[0] - width) > 2 or abs(viewport[1] - height) > 2:
        raise AssertionError(("Android visual viewport differs from measured safe area", viewport, (width, height)))


def display_size(device):
    assert device.adb("shell", "getprop", "ro.build.version.sdk") == "35", "API 35 emulator required"
    sizes = re.findall(r"(?:Physical|Override) size:\s*(\d+)x(\d+)", device.adb("shell", "wm", "size"))
    if not sizes:
        raise AssertionError("Android display size unavailable")
    return tuple(map(int, sizes[-1]))


def verify_content_insets(page, serial):
    """Prove actual WebView geometry with bars and the real soft keyboard."""
    device = NativeSourceDevice("adb", serial)
    width, height = display_size(device)
    def display_dump():
        return device.adb("shell", "dumpsys", "window", "displays")

    def measure(keyboard):
        deadline = time.monotonic() + 15
        last_error = None
        while time.monotonic() < deadline:
            try:
                expected = system_content_bounds(display_dump(), width, height, keyboard=keyboard)
                node = device.wait_node(
                    lambda element: element.get("class") == "android.webkit.WebView"
                    and element.get("package") == APP, "app WebView bounds", seconds=5,
                )
                coords = re.findall(r"-?\d+", node.get("bounds", ""))
                bounds = tuple(map(int, coords))
                if len(bounds) != 4:
                    raise AssertionError("App WebView bounds unavailable")
                viewport = page.evaluate("""() => {
                    const v = window.visualViewport;
                    return [v.width * v.scale * devicePixelRatio, v.height * v.scale * devicePixelRatio];
                }""")
                # Reject samples straddling a keyboard animation/frame change.
                assert expected == system_content_bounds(display_dump(), width, height, keyboard=keyboard)
                assert_measured_content(bounds, expected, viewport)
                print(f"Android measured safe rectangle keyboard={keyboard}: {expected}; viewport={viewport}", flush=True)
                return expected
            except AssertionError as error:
                last_error = error
                time.sleep(0.35)
        raise AssertionError(f"Android content geometry did not settle (keyboard={keyboard})") from last_error

    previous_setting = device.adb("shell", "settings", "get", "secure", "show_ime_with_hard_keyboard")
    if previous_setting not in {"null", "0", "1"}:
        raise AssertionError("Unexpected disposable emulator keyboard setting")
    device.adb("shell", "settings", "put", "secure", "show_ime_with_hard_keyboard", "1")
    try:
        # Only send Back when the system's IME source really is visible.
        if any(m[1] == "ime" and m[6] == "true" for m in _SOURCE.finditer(display_dump())):
            device.adb("shell", "input", "keyevent", "KEYCODE_BACK")
        page.evaluate("document.activeElement?.blur()")
        closed = measure(False)
        # A real screen tap avoids Playwright emulation of a desktop keyboard.
        field = page.locator("#nfc-find-uid")
        field.scroll_into_view_if_needed()
        center = field.evaluate("""field => {
            const r = field.getBoundingClientRect(), v = window.visualViewport;
            const x = r.left + r.width / 2, y = r.top + r.height / 2;
            if (document.elementFromPoint(x, y) !== field) throw new Error('UID field not tappable');
            return [(x - v.offsetLeft) * v.scale * devicePixelRatio,
                    (y - v.offsetTop) * v.scale * devicePixelRatio];
        }""")
        x, y = closed[0] + round(center[0]), closed[1] + round(center[1])
        assert closed[0] <= x < closed[2] and closed[1] <= y < closed[3]
        device.adb("shell", "input", "tap", str(x), str(y))
        opened = measure(True)
        assert opened[:3] == closed[:3] and opened[3] < closed[3], "Keyboard did not reduce the usable content area"
        device.adb("shell", "input", "keyevent", "KEYCODE_BACK")
        page.evaluate("document.activeElement?.blur()")
        assert measure(False) == closed, "WebView did not restore its previous geometry after keyboard dismissal"
    finally:
        if previous_setting == "null":
            device.adb("shell", "settings", "delete", "secure", "show_ime_with_hard_keyboard")
        else:
            device.adb("shell", "settings", "put", "secure", "show_ime_with_hard_keyboard", previous_setting)
    print("simpleoffice_android_content_insets=pass", flush=True)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--serial", required=True)
    cli.add_argument("--pdf-reader", action="store_true", help="Verify the native PDF Reader and explicit download")
    cli.add_argument("--photo-ocr", action="store_true", help="Also verify bundled photo OCR offline")
    cli.add_argument("--photo-capture", action="store_true", help="Also verify native camera and gallery launches")
    cli.add_argument("--content-insets", action="store_true", help="Verify actual WebView bounds exclude system bars")
    cli.add_argument("--device-source-dialogs", action="store_true")
    cli.add_argument("--folder-picker", action="store_true")
    cli.add_argument("--staged-file-picker", action="store_true")
    cli.add_argument("--staged-folder-picker", action="store_true", help="Verify mixed staged SAF folder on its own disposable emulator")
    cli.add_argument("--staged-file-picker-only", action="store_true",
                     help="Verify only the same staged picker on its own disposable emulator")
    cli.add_argument("--acoustic-media", action="store_true")
    cli.add_argument("--contact-preview", action="store_true")
    cli.add_argument("--calendar-roundtrip-day", type=date.fromisoformat)
    args = cli.parse_args()
    if args.staged_file_picker_only and any((args.staged_file_picker, args.staged_folder_picker, args.folder_picker, args.pdf_reader,
            args.photo_ocr, args.photo_capture, args.content_insets, args.device_source_dialogs,
            args.acoustic_media, args.contact_preview, args.calendar_roundtrip_day is not None)):
        cli.error("The dedicated staged file picker must not share other acceptance scenarios")
    if args.staged_folder_picker and any((args.staged_file_picker, args.staged_file_picker_only,
            args.folder_picker, args.pdf_reader, args.photo_ocr, args.photo_capture, args.content_insets,
            args.device_source_dialogs, args.acoustic_media, args.contact_preview,
            args.calendar_roundtrip_day is not None)):
        cli.error("The dedicated staged-folder picker must not share other acceptance scenarios")
    if args.staged_folder_picker and (args.serial != "emulator-5574"
            or os.environ.get("GITHUB_ACTIONS") != "true"
            or os.environ.get("SIMPLEOFFICE_ANDROID_STAGED_FOLDER_SERIAL") != args.serial):
        cli.error("Dedicated staged-folder mode requires the newly provisioned CI emulator")
    if args.contact_preview and args.calendar_roundtrip_day is not None:
        cli.error("Use separate disposable emulators for the calendar and contact scenarios")
    serial = args.serial
    if not re.fullmatch(r"emulator-\d+", serial):
        cli.error("Only a fresh disposable emulator serial is accepted")
    if _adb("shell", "getprop", "ro.hardware", serial=serial).strip() not in {"ranchu", "goldfish"}:
        cli.error("Android hardware is not an emulator")
    if args.staged_file_picker_only:
        if (serial != "emulator-5566" or os.environ.get("GITHUB_ACTIONS") != "true"
                or os.environ.get("SIMPLEOFFICE_ANDROID_STAGED_DIAGNOSTIC_SERIAL") != serial):
            cli.error("Dedicated staged-file mode requires the newly provisioned CI emulator")
        from tools.android_staged_file_picker_acceptance import verify_staged_single_import

        with apk_webview(serial) as page:
            verify_staged_single_import(page=page, device=NativeSourceDevice("adb", serial), origin=ORIGIN, serial=serial)
        return
    if args.staged_folder_picker:
        if _adb("shell", "getprop", "ro.boot.qemu.avd_name", serial=serial).strip() != "simpleoffice-staged-folder-picker":
            cli.error("The connected emulator is not the dedicated staged-folder AVD")
        from tools.android_staged_folder_picker_acceptance import verify_staged_folder_import

        with apk_webview(serial) as page:
            verify(page)
            verify_staged_folder_import(page, NativeSourceDevice("adb", serial), ORIGIN, serial)
        return
    if args.photo_ocr:
        _adb("shell", "cmd", "connectivity", "airplane-mode", "enable", serial=serial, timeout=15)
        _adb("shell", "svc", "wifi", "disable", serial=serial, timeout=15)
        _adb("shell", "svc", "data", "disable", serial=serial, timeout=15)
        if _adb("shell", "settings", "get", "global", "airplane_mode_on", serial=serial, timeout=15).strip() != "1":
            raise AssertionError("Android must be in airplane mode before first app launch")
    contact_identity = None
    if args.acoustic_media:
        from tools.android_acoustic_media_acceptance import verify_media
    if args.pdf_reader:
        from tools.android_pdf_reader_acceptance import verify as verify_pdf_reader

    with apk_webview(serial) as page:
        if args.photo_ocr and not args.folder_picker:
            verify_offline_photo_ocr(page)
        verify(page)
        if args.content_insets:
            verify_content_insets(page, serial)
        if args.pdf_reader and not args.folder_picker:
            verify_pdf_reader(page, NativeSourceDevice("adb", serial), ORIGIN)
        if args.photo_capture and not args.folder_picker:
            verify_native_photo_capture(page, serial)
        if args.folder_picker:
            from tools.android_folder_picker_acceptance import verify_selection

            verify_selection(page, NativeSourceDevice("adb", serial), ORIGIN, serial)
        if args.device_source_dialogs:
            from tools.android_device_source_dialog_acceptance import verify_dialogs

            verify_dialogs(page, NativeSourceDevice("adb", serial))
            print("simpleoffice_device_source_consent_dialogs=pass", flush=True)
        if args.contact_preview:
            from tools.android_contact_preview_acceptance import verify_contact_import

            contact_identity = verify_contact_import(page, NativeSourceDevice("adb", serial), verify_write=True)
            print("simpleoffice_contact_preview_import=pass", flush=True)
            print("simpleoffice_contact_birthday_webview_write=pass", flush=True)
        if args.calendar_roundtrip_day is not None:
            from tools.android_calendar_roundtrip_acceptance import CalendarRoundtrip

            identity = CalendarRoundtrip(page, NativeSourceDevice("adb", serial), args.calendar_roundtrip_day).verify()
            print("simpleoffice_calendar_webview_write=pass", flush=True)

        if args.acoustic_media and not args.folder_picker:
            verify_media(page, NativeSourceDevice("adb", serial), ORIGIN, serial)
        if args.staged_file_picker and not args.folder_picker:
            from tools.android_staged_file_picker_acceptance import verify_staged_single_import

            verify_staged_single_import(page, NativeSourceDevice("adb", serial), ORIGIN, serial)

    if args.folder_picker:
        from tools.android_folder_picker_acceptance import verify_restored_import, verify_single_import

        _adb("shell", "am", "force-stop", APP, serial=serial, timeout=15)
        with apk_webview(serial) as page:
            verify_restored_import(page, ORIGIN)
            verify_single_import(page, NativeSourceDevice("adb", serial), ORIGIN, serial)
            if args.staged_file_picker:
                from tools.android_staged_file_picker_acceptance import verify_staged_single_import

                verify_staged_single_import(page, NativeSourceDevice("adb", serial), ORIGIN, serial)
            # Reuse the same authenticated WebView and its verified Documents view.
            if args.pdf_reader:
                verify_pdf_reader(page, NativeSourceDevice("adb", serial), ORIGIN)
            if args.acoustic_media:
                verify_media(page, NativeSourceDevice("adb", serial), ORIGIN, serial)
            # Photo OCR creates two real documents. The folder scenario asserts
            # an initially empty catalog and its exact originals after restart.
            # Keep both assertions: run OCR only after those checks finish.
            if args.photo_ocr:
                verify_offline_photo_ocr(page)
            # Saving a native photo also creates a document. Keep the entire
            # folder selection, restart and import baseline unmodified.
            if args.photo_capture:
                verify_native_photo_capture(page, serial)

    if args.contact_preview:
        from tools.android_contact_later_edit_acceptance import resume_contact_roundtrip

        if contact_identity is None:
            raise AssertionError("No reviewed contact identity was returned")
        resume_contact_roundtrip(serial, contact_identity, apk_webview, NativeSourceDevice("adb", serial))
        print("simpleoffice_contact_later_android_edit=pass", flush=True)
        print("simpleoffice_contact_permission_revocation=pass", flush=True)

    if args.calendar_roundtrip_day is not None:
        from tools.android_calendar_later_edit_acceptance import verify_later_android_edit, verify_revoked_calendar

        def fixture(stage):
            subprocess.run(
                ["bash", "tools/run_android_calendar_roundtrip_fixture.sh", serial, stage,
                 args.calendar_roundtrip_day.isoformat()], check=True, timeout=100,
            )

        fixture("verify-exported")
        fixture("mutate-android")
        # Instrumentation stops the target process; launch a fresh WebView without clearing data.
        calendar_device = NativeSourceDevice("adb", serial)
        with apk_webview(serial) as page:
            office_id = verify_later_android_edit(
                CalendarRoundtrip(page, calendar_device, args.calendar_roundtrip_day), identity,
            )
        fixture("verify-android-edited")
        print("simpleoffice_calendar_later_android_edit=pass", flush=True)
        verify_revoked_calendar(serial, args.calendar_roundtrip_day, office_id, apk_webview, calendar_device)
        print("simpleoffice_calendar_permission_revocation=pass", flush=True)


if __name__ == "__main__":
    main()
