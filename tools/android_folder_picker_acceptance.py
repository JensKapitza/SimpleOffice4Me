"""Drive the real Android Files folder picker in a disposable regular-APK test."""
from __future__ import annotations

import hashlib
import re
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urljoin, urlsplit

FILES_PACKAGES = {"com.android.documentsui", "com.google.android.documentsui"}
APP_PACKAGE = "de.simpleoffice4me.android"
TEST_DIRECTORY = "SimpleOffice-Test"
SINGLE_NAME = "simpleoffice-single-picker-proof.txt"
SINGLE_BYTES = b"SimpleOffice native single-file picker fixture\n" * 32
FIXTURE_PATHS = {
    "eins/same.txt": b"SimpleOffice synthetic folder fixture A\n" * 1700,
    "zwei/same.txt": b"SimpleOffice synthetic folder fixture B distinct\n" * 1600,
    "zwei/other.txt": b"SimpleOffice synthetic folder fixture C\n" * 1500,
}


def is_files_node(node: Mapping[str, str]) -> bool:
    return node.get("package") in FILES_PACKAGES and node.get("enabled") == "true"


def exact_text(node: Mapping[str, str], values: set[str]) -> bool:
    return is_files_node(node) and (node.get("text") or "").strip().casefold() in values


def drawer_trigger(node: Mapping[str, str]) -> bool:
    return (is_files_node(node)
            and (node.get("content-desc") or "").strip().casefold()
            in {"show roots", "open navigation drawer", "speicherorte anzeigen", "navigation öffnen"})


def use_folder(node: Mapping[str, str]) -> bool:
    return exact_text(node, {"use this folder", "diesen ordner verwenden"})


def confirm_folder(node: Mapping[str, str]) -> bool:
    return exact_text(node, {"allow", "zulassen"}) and node.get("resource-id") == "android:id/button1"


def safe_emulator(serial: str, hardware: str) -> bool:
    return re.fullmatch(r"emulator-[0-9]+", serial) is not None and hardware in {"ranchu", "goldfish"}


def picker_step(device, predicate, label):
    try:
        return device.wait_node(predicate, label)
    except AssertionError:
        # Only report generic UI resource IDs and constant state markers on the disposable AVD.
        try:
            device.foreground("folder-picker")
            nodes = device.nodes()
            resources = sorted({
                node.get("resource-id", "").split(":id/", 1)[-1]
                for node in nodes if node.get("package") in FILES_PACKAGES
                and re.fullmatch(r"(?:com\.(?:google\.)?android\.documentsui|android):id/[a-zA-Z0-9_]+",
                                 node.get("resource-id", ""))
            })
            print("simpleoffice_android_files_ui="
                  f"visible:{any(is_files_node(node) for node in nodes)};"
                  f"use_folder:{any(use_folder(node) for node in nodes)};"
                  f"resources:{','.join(resources[:35])}", flush=True)
        except Exception as diagnostic_error:
            print(f"simpleoffice_android_files_ui=diagnostic_{type(diagnostic_error).__name__}", flush=True)
        raise


def enter_fixture_folder(device, storage_label: str, *, selected_name: str | None = None,
                         directory: str = TEST_DIRECTORY):
    """Reach a visible test folder or a named file already on screen."""
    labels = {"internal storage", "interner speicher", storage_label.strip().casefold()} - {""}

    def folder(node):
        return exact_text(node, {directory.casefold()})

    def documents(node):
        return exact_text(node, {"documents", "dokumente"})

    def storage(node):
        return exact_text(node, labels)

    # A picker can open with its root drawer expanded or in the last visited directory.
    def file(node):
        return selected_name is not None and exact_text(node, {selected_name.casefold()})

    choices = (file, folder, documents, storage, drawer_trigger)
    node = picker_step(device, lambda item: any(test(item) for test in choices),
                       "Files fixture, Documents, storage root or navigation")
    visible = [node, *device.nodes()]
    node = next(candidate for test in choices for candidate in visible if test(candidate))
    if file(node):
        return node
    if drawer_trigger(node):
        device.click(node)
        node = picker_step(device, storage, "emulator internal storage")
    if storage(node):
        device.click(node)
        node = picker_step(device, documents, "Documents folder")
    if documents(node):
        device.click(node)
        node = picker_step(device, folder, "synthetic fixture folder")
    if not folder(node):
        raise AssertionError("Expected the named synthetic fixture folder")
    device.click(node)
    return None


def pick_fixture_folder(device, storage_label: str, *, directory: str = TEST_DIRECTORY) -> None:
    """Tap visible Files controls only; never supply an injected URI or result."""
    enter_fixture_folder(device, storage_label, directory=directory)
    device.click(picker_step(device, use_folder, "Use this folder"))
    device.click(picker_step(device, confirm_folder, "Android folder permission confirmation"))


def seed_documents(device, serial: str) -> None:
    if not safe_emulator(serial, device.adb("shell", "getprop", "ro.hardware").strip()):
        raise AssertionError("This test can only seed a disposable Android emulator")
    base = f"/sdcard/Documents/{TEST_DIRECTORY}"
    device.adb("shell", "test", "!", "-e", base)
    with tempfile.TemporaryDirectory(prefix="simpleoffice-folder-fixture-") as directory:
        root = Path(directory)
        for relative, content in FIXTURE_PATHS.items():
            local = root / relative
            local.parent.mkdir(exist_ok=True)
            local.write_bytes(content)
            parent = (Path(base) / relative).parent.as_posix()
            device.adb("shell", "mkdir", "-p", parent)
            device.adb("push", str(local), f"{base}/{relative}")


def open_import(page, origin: str) -> None:
    from playwright.sync_api import expect

    page.goto(f"{origin}/documents/", wait_until="domcontentloaded")
    expect(page).to_have_url(f"{origin}/documents/")
    expect(page.locator("#pick-document-folder")).to_be_enabled()
    expect(page.locator(".document-tree-document")).to_have_count(0)


def verify_selection(page, device, origin: str, serial: str) -> None:
    from playwright.sync_api import expect

    seed_documents(device, serial)
    model = device.adb("shell", "getprop", "ro.product.model").strip()
    open_import(page, origin)
    pick = page.locator("#pick-document-folder")
    start = page.locator("#start-folder-import")
    status = page.locator("#document-selection")
    pick.click()
    device.wait_node(is_files_node, "actual Android Files picker")
    device.adb("shell", "input", "keyevent", "KEYCODE_BACK")
    expect(status).to_contain_text(re.compile("abgebrochen|cancelled|canceled", re.I))
    expect(start).to_be_hidden()
    open_import(page, origin)
    print("simpleoffice_android_folder_picker_cancel=pass", flush=True)

    pick.click()
    pick_fixture_folder(device, model)
    expect(start).to_be_visible()
    expect(start).to_be_enabled()
    expect(page.locator(".document-tree-document")).to_have_count(0)
    print("simpleoffice_android_folder_picker_queue=pass", flush=True)


def imported_documents(page):
    return page.locator(".document-tree-document").evaluate_all("""rows => rows.map(row => {
      const file = row.querySelector('summary .text-truncate').textContent.trim();
      const names = [file];
      for (let folder = row.parentElement.closest('.document-tree-folder'); folder;
           folder = folder.parentElement.closest('.document-tree-folder')) {
        names.unshift(folder.querySelector(':scope > summary').firstChild.textContent.trim());
      }
      return [names.slice(-2).join('/'), row.querySelector('a[target="_blank"]').getAttribute('href')];
    })""")


def find_new_original_href(before, after, filename: str) -> str:
    def by_href(rows):
        result = {}
        for path, href in rows:
            if not isinstance(href, str) or not href or href in result:
                raise AssertionError("Expected distinct original-file links for each document row")
            result[href] = path
        return result

    previous, current = by_href(before), by_href(after)
    if any(current.get(href) != path for href, path in previous.items()):
        raise AssertionError("Previous originals did not survive the single-file import")
    added = current.keys() - previous.keys()
    if len(added) == 1:
        href, = added
        # Single imports are nested (normally inbox/name, or archive/hash/name).
        # Folder assertions still use parent/name; only this check needs the base name.
        if current[href].rsplit("/", 1)[-1] == filename:
            return href
    raise AssertionError("Expected one new original with the exact selected filename")


def same_origin_document_url(origin, raw_href):
    path = urlsplit(raw_href)
    if path.scheme or path.netloc or not path.path.startswith("/documents/"):
        raise AssertionError("Expected an original-file link on the embedded app")
    return urljoin(origin, raw_href)


def verify_original_bytes(page, origin: str, href: str, expected: bytes) -> None:
    # BrowserContext cookie management is unsupported by Android WebView CDP,
    # and runner loopback is not emulator loopback. Fetch inside the real page.
    url = same_origin_document_url(origin, href)
    actual = page.evaluate("""async ({url, expectedSize}) => {
      const response = await fetch(url, {
        credentials: "same-origin", mode: "same-origin", redirect: "error", cache: "no-store"
      });
      if (!response.ok) return null;
      const bytes = await response.arrayBuffer();
      if (bytes.byteLength !== expectedSize) return null;
      const digest = await crypto.subtle.digest("SHA-256", bytes);
      return Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, "0")).join("");
    }""", {"url": url, "expectedSize": len(expected)})
    if actual != hashlib.sha256(expected).hexdigest():
        raise AssertionError("Persisted document bytes did not match the synthetic fixture")


def confirm_and_wait_for_document_refresh(page, origin: str, start, status, expect) -> None:
    documents_url = f"{origin}/documents"

    def documents_navigation(frame):
        return frame == page.main_frame and frame.url in {documents_url, documents_url + "/"}

    # The APK navigates once shortly after the final status. A separate reload
    # beforehand races that navigation and can destroy the DOM or fetch context.
    with page.expect_event("framenavigated", predicate=documents_navigation, timeout=60000):
        start.click()
        expect(status).to_contain_text(re.compile("Ordnerimport abgeschlossen|Folder import complete", re.I),
                                       timeout=60000)
    page.wait_for_load_state("domcontentloaded")


def _restored_folder_copy(language: str | None) -> tuple[str, str, str]:
    # The native bridge passes the current document's exact language into
    # AndroidFolderImportTask. Locale.ROOT formats MiB identically in DE/EN.
    count = len(FIXTURE_PATHS)
    mib = sum(map(len, FIXTURE_PATHS.values())) / 1048576
    if language == "de":
        return (
            "1 Ordner aus einem unterbrochenen Import wiederhergestellt. Zum sicheren Fortsetzen erneut prüfen.",
            f"{count} Datei(en), {mib:.1f} MiB aus 1 Ordner(n). Import erfolgt in Teilpaketen. Bitte bestätigen.",
            "Import bestätigen",
        )
    if language == "en":
        return (
            "1 folders restored from an interrupted import. Check again to resume safely.",
            f"{count} file(s), {mib:.1f} MiB from 1 folder(s). Import runs in batches. Please confirm.",
            "Confirm import",
        )
    raise AssertionError("Expected the restored Documents page to use German or English")


def verify_restored_import(page, origin: str) -> None:
    from playwright.sync_api import expect

    open_import(page, origin)
    expected_restored, expected_preview, expected_confirm = _restored_folder_copy(page.locator("html").get_attribute("lang"))
    status = page.locator("#document-selection")
    expect(status).to_have_text(expected_restored)
    start = page.locator("#start-folder-import")
    expect(start).to_be_enabled()
    start.click()
    expect(status).to_have_text(expected_preview)
    expect(start).to_have_text(expected_confirm)
    expect(page.locator(".document-tree-document")).to_have_count(0)
    confirm_and_wait_for_document_refresh(page, origin, start, status, expect)
    expect(page.locator(".document-tree-document")).to_have_count(len(FIXTURE_PATHS), timeout=60000)
    rows = imported_documents(page)
    if len(rows) != len(FIXTURE_PATHS) or {row[0] for row in rows} != set(FIXTURE_PATHS):
        raise AssertionError("Expected three separate original records in their fixture subfolders")
    for path, href in rows:
        verify_original_bytes(page, origin, href, FIXTURE_PATHS[path])
    print("simpleoffice_android_folder_picker_reopen_import=pass", flush=True)

def pick_fixture_file(device, storage_label: str) -> None:
    node = enter_fixture_folder(device, storage_label, selected_name=SINGLE_NAME)
    if node is None:
        node = picker_step(device, lambda item: exact_text(item, {SINGLE_NAME.casefold()}),
                           "synthetic single file in Android Files")
    device.click(node)


def resumed_activity_package(dump: str) -> str | None:
    # Only use a top/resumed ActivityRecord; history and mFocusedApp can
    # name a different owner. Disagreement or unknown formats are not proof.
    top, fallback = set(), set()
    for line in dump.splitlines():
        field = re.fullmatch(r"\s*(m?topResumedActivity|mResumedActivity)\s*[:=]\s*(.*?)\s*",
                             line, re.I)
        if field:
            component = re.search(r"^ActivityRecord\{[^}]*?\bu[0-9]+\s+([A-Za-z0-9_.]+)/", field[2])
            (fallback if field[1].casefold() == "mresumedactivity" else top).add(
                component[1] if component else None
            )
    packages = top or fallback
    return next(iter(packages)) if len(packages) == 1 else None


def active_file_picker_owner(device, allowed):
    # UIAutomator uses the active window. Confirm that its owner also matches
    # Android's resumed activity immediately before allowing a Back event.
    nodes = device.nodes()
    package = resumed_activity_package(device.adb("shell", "dumpsys", "activity", "activities", timeout=5))
    if (package in allowed and nodes and nodes[0].get("package") == package
            and any(node.get("package") == package and node.get("enabled") == "true" for node in nodes)):
        return package
    return None


def cancel_single_file_picker(page, device) -> None:
    from tools.android_sms_download_acceptance import wait_for

    deadline = time.monotonic() + 35
    back_events = 0

    def wait_owner(allowed, label):
        return wait_for(lambda: active_file_picker_owner(device, allowed), label, deadline - time.monotonic())

    try:
        # Back can close the picker or first dismiss an in-picker UI state.
        # Only repeat after a fresh foreground observation, never from the app.
        owner = wait_owner(FILES_PACKAGES, "active Android Files picker")
        while owner in FILES_PACKAGES and back_events < 4:
            device.adb("shell", "input", "keyevent", "KEYCODE_BACK", timeout=5)
            back_events += 1
            allowed = FILES_PACKAGES | {APP_PACKAGE} if back_events < 4 else {APP_PACKAGE}
            owner = wait_owner(allowed, "Android Files or SimpleOffice after Back")

        # An empty file input is not a return signal. Poll focus via timer
        # because a hidden WebView can pause animation frames.
        page.wait_for_function(
            "() => document.visibilityState === 'visible' && document.hasFocus()",
            polling=100,
            timeout=15000,
        )
    except Exception:
        print(f"simpleoffice_android_single_file_picker_back_events={back_events}", flush=True)
        device.foreground("single-file-picker-return")
        raise


def verify_single_import(page, device, origin: str, serial: str) -> None:
    from playwright.sync_api import expect

    if not safe_emulator(serial, device.adb("shell", "getprop", "ro.hardware").strip()):
        raise AssertionError("This test can only seed a disposable Android emulator")
    base = f"/sdcard/Documents/{TEST_DIRECTORY}/{SINGLE_NAME}"
    device.adb("shell", "test", "!", "-e", base)
    with tempfile.TemporaryDirectory(prefix="simpleoffice-single-file-") as directory:
        source = Path(directory) / SINGLE_NAME
        source.write_bytes(SINGLE_BYTES)
        device.adb("push", str(source), base)
    model = device.adb("shell", "getprop", "ro.product.model").strip()
    pick = page.locator("#pick-document-files")
    submit = page.locator("#document-upload-form button[type=submit]")
    rows = page.locator(".document-tree-document")
    expect(rows).to_have_count(len(FIXTURE_PATHS))
    before_import = imported_documents(page)
    expected_documents_url = page.url
    pick.click()
    cancel_single_file_picker(page, device)
    expect(page).to_have_url(expected_documents_url)
    expect(page.locator("#document-files")).to_have_js_property("value", "")
    expect(rows).to_have_count(len(FIXTURE_PATHS))
    if set(map(tuple, imported_documents(page))) != set(map(tuple, before_import)):
        raise AssertionError("Cancelling the file picker changed the original document rows")
    print("simpleoffice_android_single_file_picker_cancel=pass", flush=True)

    pick.click()
    pick_fixture_file(device, model)
    selected = page.locator("#document-files")
    expect(selected).to_have_value(re.compile(re.escape(SINGLE_NAME) + "$"))
    expect(rows).to_have_count(len(FIXTURE_PATHS))
    documents = origin + "/documents"
    with page.expect_event("framenavigated", predicate=lambda frame: (
        frame == page.main_frame and frame.url in {documents, documents + "/"}
    ), timeout=60000):
        submit.click()
    page.wait_for_load_state("domcontentloaded")
    expect(rows).to_have_count(len(FIXTURE_PATHS) + 1)
    new_href = find_new_original_href(before_import, imported_documents(page), SINGLE_NAME)
    verify_original_bytes(page, origin, new_href, SINGLE_BYTES)
    print("simpleoffice_android_single_file_picker_import_refresh=pass", flush=True)
