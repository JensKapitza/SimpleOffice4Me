"""Check the inventory's actual Android camera and gallery intents on a fresh AVD."""
from __future__ import annotations

import re
import time
from subprocess import CalledProcessError, TimeoutExpired

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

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


CAMERA_BUTTON_BOUNDS = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")
SHUTTER_IDS = {"shutter_button"}
CONFIRM_IDS = {"btn_done", "done_button", "shutter_done_button"}
CAMERA_UI_DUMP = "/data/local/tmp/simpleoffice-test-camera-ui.xml"
MAX_CAMERA_UI_DUMP_CHARS = 1024 * 1024


def camera_button_center(dump, package, ids):
    """Select exactly one enabled control from the focused camera package."""
    if len(dump) > MAX_CAMERA_UI_DUMP_CHARS:
        return None
    try:
        tree = ElementTree.fromstring(dump, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    except (ElementTree.ParseError, DefusedXmlException):
        return None
    ids = {f"{package}:id/{name}" for name in ids}
    hits = []
    for node in tree.iter("node"):
        if (node.get("package") != package or node.get("enabled") != "true"
                or node.get("clickable") != "true" or node.get("resource-id") not in ids):
            continue
        coords = CAMERA_BUTTON_BOUNDS.fullmatch(node.get("bounds", ""))
        if coords:
            left, top, right, bottom = map(int, coords.groups())
            if left < right and top < bottom:
                hits.append(((left + right) // 2, (top + bottom) // 2))
    return hits[0] if len(hits) == 1 else None


def tap_camera_control(serial, focused, cameras, ids):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        package = focused()
        if package not in cameras:
            time.sleep(.25)
            continue
        try:
            _adb("shell", "rm", "-f", CAMERA_UI_DUMP, serial=serial, timeout=5)
            _adb("shell", "uiautomator", "dump", CAMERA_UI_DUMP, serial=serial, timeout=8)
            xml = _adb("shell", "cat", CAMERA_UI_DUMP, serial=serial, timeout=4)
        except (CalledProcessError, TimeoutExpired):
            time.sleep(.25)
            continue
        point = camera_button_center(xml, package, ids)
        if point and focused() == package:
            _adb("shell", "input", "tap", *map(str, point), serial=serial, timeout=5)
            return
        time.sleep(.25)
    raise AssertionError("Camera control did not become uniquely clickable: " + ", ".join(sorted(ids)))


def new_gallery_document(before, after):
    """Match one new rendered document, without using a response body after reload."""
    valid_path = re.compile(r"/documents/[a-zA-Z0-9_-]+")
    if any(not isinstance(path, str) or not valid_path.fullmatch(path) for path in [*before, *after]):
        raise AssertionError("Gallery did not expose a valid document link")
    existing, current = set(before), set(after)
    if len(existing) != len(before) or len(current) != len(after):
        raise AssertionError("Gallery contained duplicate document links")
    added = current - existing
    if existing - current or len(added) != 1:
        raise AssertionError("Saving should add exactly one new gallery document")
    return added.pop()


def verify_snapshot_save(page, serial, cameras, requests):
    if not re.fullmatch(r"emulator-\d+", serial or ""):
        raise AssertionError("The snapshot probe requires a disposable Android emulator")
    from playwright.sync_api import expect

    field = page.locator("#photo-snapshot-file")
    preview = page.locator("#photo-snapshot-preview")
    save = page.locator("#photo-snapshot-submit")

    def focused():
        return focused_package(_adb("shell", "dumpsys", "window", "displays", serial=serial, timeout=5))

    try:
        expect(save).to_be_disabled()
        expect(page.locator("#photo-snapshot-ocr")).not_to_be_checked()
        gallery = page.locator('main .card:has(img.card-img-top) form a[href^="/documents/"]')
        before = gallery.evaluate_all("links => links.map(link => link.getAttribute('href'))")
        page.locator("#photo-snapshot-entry").click(timeout=15000)
        wait_for_foreground(serial, cameras, "its camera app from the snapshot entry")
        tap_camera_control(serial, focused, cameras, SHUTTER_IDS)
        tap_camera_control(serial, focused, cameras, CONFIRM_IDS)
        wait_for_foreground(serial, {APP}, "SimpleOffice after camera confirmation")
        expect(preview).to_be_visible(timeout=15000)
        expect(save).to_be_enabled()
        assert field.evaluate("e => e.files.length === 1 && e.files[0].size > 0"), "Camera delivered no photo"
        assert not requests, "Camera uploaded the file before Save"
        with page.expect_response(
            lambda response: response.url == PHOTO_UPLOAD and response.request.method == "POST"
        ) as posted:
            save.click()
        assert posted.value.ok, "Saving the captured photo failed"
        # Successful save reloads the gallery; the old WebView response body can be gone.
        expect(gallery).to_have_count(len(before) + 1, timeout=15000)
        after = gallery.evaluate_all("links => links.map(link => link.getAttribute('href'))")
        href = new_gallery_document(before, after)
        expect(gallery.and_(page.locator(f'a[href="{href}"]'))).to_be_visible(timeout=15000)
        assert len(requests) == 1, "Save did not issue exactly one upload"
        print("simpleoffice_android_snapshot_save=pass", flush=True)
    finally:
        try:
            _adb("shell", "rm", "-f", CAMERA_UI_DUMP, serial=serial, timeout=5)
        except (CalledProcessError, TimeoutExpired):
            pass  # The entire disposable device is removed by the smoke harness.


def verify(page, serial):
    if not re.fullmatch(r"emulator-\d+", serial or ""):
        raise AssertionError("The camera probe requires a disposable Android emulator")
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

        def focused_statement_camera():
            return focused_package(_adb("shell", "dumpsys", "window", "displays", serial=serial, timeout=5))

        # Confirm a real virtual-camera still, but leave analysis to an explicit
        # separate action. The browser test exercises that submit with a known JPEG.
        from playwright.sync_api import expect

        page.locator("#scan-camera-open").click(timeout=15000)
        wait_for_foreground(serial, cameras, "its camera app for a statement still")
        tap_camera_control(serial, focused_statement_camera, cameras, SHUTTER_IDS)
        tap_camera_control(serial, focused_statement_camera, cameras, CONFIRM_IDS)
        wait_for_foreground(serial, {APP}, "SimpleOffice after statement camera confirmation")
        expect(page.locator("#scan-camera-image")).to_be_visible(timeout=15000)
        expect(page.locator("#scan-camera-preview")).to_be_enabled()
        assert page.locator("#scan-camera-photo").evaluate(
            "e => e.files.length === 1 && e.files[0].size > 0"
        ), "Statement camera returned no usable still"
        assert not requests, "Selecting a statement photo uploaded before Analyse"
        print("simpleoffice_android_statement_snapshot_preview=pass", flush=True)
        page.goto(SNAPSHOT, wait_until="load")
        page.wait_for_url(SNAPSHOT)
        verify_snapshot_save(page, serial, cameras, requests)
    finally:
        page.remove_listener("request", record)
        try:
            _adb("shell", "rm", "-f", CAMERA_UI_DUMP, serial=serial, timeout=5)
        except (CalledProcessError, TimeoutExpired):
            pass  # The disposable emulator is removed irrespective of the result.
