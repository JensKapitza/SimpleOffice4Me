"""Check the inventory's actual Android camera and gallery intents on a fresh AVD."""
from __future__ import annotations

import re
import time

from tools.android_emulator_smoke import _adb

APP = "de.simpleoffice4me.android"
ORIGIN = "http://127.0.0.1:8765"
CAPTURE = ORIGIN + "/inventory/capture"
SNAPSHOT = ORIGIN + "/documents/images"
PHOTO_UPLOAD = ORIGIN + "/documents/photos/upload"
STATEMENT_SAMPLE = ORIGIN + "/documents/business/bookkeeping/finances/statements/scan-sample"
COMPONENT = re.compile(r"\b([\w.]+)/([\w.$]+)\b")
FOREGROUND = re.compile(r"\b(?:mResumedActivity|topResumedActivity)\b")
GALLERY_PACKAGES = {
    "com.android.documentsui", "com.google.android.documentsui",
    "com.android.providers.media.module", "com.google.android.providers.media.module",
    "com.android.photopicker", "com.google.android.photopicker", "com.android.intentresolver",
}


def resumed_packages(snapshot):
    return {match[1] for line in snapshot.splitlines() if FOREGROUND.search(line)
            for match in COMPONENT.finditer(line)}


def wait_for_foreground(serial, expected, description):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        status = _adb("shell", "dumpsys", "activity", "activities", serial=serial, timeout=5)
        if resumed_packages(status) & expected:
            return
        time.sleep(0.25)
    raise AssertionError(f"Android did not bring {description} to the foreground")


def focused_package(snapshot):
    """Read the actual focused window, not a stale task in the back stack."""
    for line in snapshot.splitlines():
        if line.strip().startswith("mCurrentFocus="):
            component = COMPONENT.search(line)
            return component[1] if component else None
    return None


def cancel_gallery(serial):
    deadline = time.monotonic() + 30
    backs = 0
    package = None
    while time.monotonic() < deadline:
        # DisplayContent exposes mCurrentFocus; the windows dump lists WindowState objects.
        status = _adb("shell", "dumpsys", "window", "displays", serial=serial, timeout=5)
        package = focused_package(status)
        if package == APP:
            return
        if package in GALLERY_PACKAGES and backs < 6:
            # Back in a nested Files folder may navigate up rather than close.
            # Do not send a key to an unknown surface or the resumed app.
            _adb("shell", "input", "keyevent", "KEYCODE_BACK", serial=serial, timeout=5)
            backs += 1
            time.sleep(0.75)
        else:
            time.sleep(0.25)
    raise AssertionError(f"Android gallery did not return to SimpleOffice (Back presses: {backs}; focused package: {package})")


def verify(page, serial):
    handlers = _adb("shell", "cmd", "package", "query-activities", "--brief", "-a",
                    "android.media.action.IMAGE_CAPTURE", serial=serial, timeout=5)
    cameras = {match[1] for match in COMPONENT.finditer(handlers)} - (GALLERY_PACKAGES | {APP, "android"})
    if not cameras:
        raise AssertionError("The disposable Android image did not provide a camera app")
    # Permission UX is covered separately; this check discriminates the actual
    # camera from a document picker after camera access has been granted.
    _adb("shell", "pm", "grant", APP, "android.permission.CAMERA", serial=serial, timeout=10)
    page.goto(CAPTURE, wait_until="load")
    page.wait_for_url(CAPTURE)
    requests = []

    def record(request):
        if request.method == "POST" and request.url.startswith((CAPTURE, PHOTO_UPLOAD, STATEMENT_SAMPLE)):
            requests.append(True)

    page.on("request", record)
    try:
        # A second launch proves Back cancelled the first request and did not
        # leave the native bridge or WebView callback busy.
        for _ in range(2):
            page.locator("#capture-take").click(timeout=15000)
            wait_for_foreground(serial, cameras, "its camera app")
            _adb("shell", "input", "keyevent", "KEYCODE_BACK", serial=serial, timeout=5)
            wait_for_foreground(serial, {APP}, "SimpleOffice after cancelling the camera")
        for _ in range(2):
            page.locator("#capture-choose").click(timeout=15000)
            wait_for_foreground(serial, GALLERY_PACKAGES, "a system file or photo picker")
            cancel_gallery(serial)
        assert page.url == CAPTURE and not requests, "Cancel uploaded a photo or changed the inventory page"
        page.goto(SNAPSHOT, wait_until="load")
        page.wait_for_url(SNAPSHOT)
        for _ in range(2):
            page.locator("#photo-snapshot-open").click(timeout=15000)
            wait_for_foreground(serial, cameras, "its camera app from the image page")
            _adb("shell", "input", "keyevent", "KEYCODE_BACK", serial=serial, timeout=5)
            wait_for_foreground(serial, {APP}, "SimpleOffice after cancelling the snapshot")
        assert page.url == SNAPSHOT and not requests, "Cancel uploaded a photo or changed the image page"
        assert not page.locator("#photo-snapshot-submit").is_enabled(), "Cancel enabled save without a still"
        page.goto(STATEMENT_SAMPLE, wait_until="load")
        page.wait_for_url(STATEMENT_SAMPLE)
        page.locator("#scan-camera-open").click(timeout=15000)
        wait_for_foreground(serial, cameras, "its camera app from the statement sample page")
        _adb("shell", "input", "keyevent", "KEYCODE_BACK", serial=serial, timeout=5)
        wait_for_foreground(serial, {APP}, "SimpleOffice after cancelling the statement photo")
        assert page.url == STATEMENT_SAMPLE and not requests, "Cancel uploaded a statement photo"
        assert not page.locator("#scan-camera-preview").is_enabled(), "Cancel enabled statement analysis without a photo"
    finally:
        page.remove_listener("request", record)
