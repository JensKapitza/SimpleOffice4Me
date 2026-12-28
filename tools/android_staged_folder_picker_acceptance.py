"""Actual mixed-size native SAF folder import; only the newly provisioned CI AVD."""
from __future__ import annotations

import hashlib
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from tools.android_folder_picker_acceptance import (
    cancel_single_file_picker, imported_documents, is_files_node, pick_fixture_folder,
    safe_emulator, verify_original_bytes,
)
from tools.android_staged_file_picker_acceptance import SIZE, MIB, _verify_original

DIRECTORY = "SimpleOffice-FolderStage-Test"
LARGE_NAME = "m-large.bin"
SMALL = {"a-before.txt": b"before\n", "z-after.txt": b"after test\n"}
LARGE_SHA = "710f20aa268a659c0a8e2f1a42db6d9eaa22b1913639d04ae12565c3cbf56b1a"
PATHS = {f"{DIRECTORY}/{name}" for name in (*SMALL, LARGE_NAME)}
ORIGINAL = re.compile(r"/documents/([0-9a-f]{32}|[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})/preview")
PROGRESS_MARKER = "simpleoffice_staged_folder_fixture_middle_confirmed"
DONE_MARKER = "simpleoffice_staged_folder_fixture_three_confirmed"


def fixture_parts():
    block = bytes([55]) * MIB
    remaining = SIZE
    while remaining:
        part = block[:min(remaining, MIB)]
        yield part
        remaining -= len(part)


def _require_disposable(device, serial):
    if (os.environ.get("GITHUB_ACTIONS") != "true" or serial != "emulator-5574"
            or os.environ.get("SIMPLEOFFICE_ANDROID_STAGED_FOLDER_SERIAL") != serial
            or not safe_emulator(serial, device.adb("shell", "getprop", "ro.hardware").strip())
            or device.adb("shell", "getprop", "ro.boot.qemu.avd_name").strip() != "simpleoffice-staged-folder-picker"):
        raise AssertionError("Native folder fixture requires the newly provisioned disposable CI AVD")


def _seed(device, serial):
    _require_disposable(device, serial)
    base = f"/sdcard/Documents/{DIRECTORY}"
    device.adb("shell", "test", "!", "-e", base)
    device.adb("shell", "mkdir", "-p", base)
    digest = hashlib.sha256()
    with tempfile.TemporaryDirectory(prefix="simpleoffice-native-staged-folder-") as directory:
        root = Path(directory)
        for name, contents in SMALL.items():
            local = root / name
            local.write_bytes(contents)
            device.adb("push", str(local), f"{base}/{name}")
        large = root / LARGE_NAME
        with large.open("wb") as stream:
            for part in fixture_parts():
                stream.write(part)
                digest.update(part)
        if large.stat().st_size != SIZE or digest.hexdigest() != LARGE_SHA:
            raise AssertionError("Generated staged folder fixture differs from expected bytes")
        device.adb("push", str(large), f"{base}/{LARGE_NAME}", timeout=180)
    return digest.hexdigest()


def _rows_by_id(rows):
    result = {}
    for path, href in rows:
        parsed = urlsplit(href)
        match = ORIGINAL.fullmatch(parsed.path)
        if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment or not match:
            raise AssertionError("Expected a relative original-file link with one document ID")
        identifier = match.group(1).replace("-", "")
        if identifier in result:
            raise AssertionError("Duplicate original document ID in catalog")
        result[identifier] = (path, href)
    return result


def new_originals(before, after):
    previous, current = _rows_by_id(before), _rows_by_id(after)
    if any(current.get(identifier) != row for identifier, row in previous.items()):
        raise AssertionError("An existing original changed during folder import")
    added = [row for identifier, row in current.items() if identifier not in previous]
    if len(added) != len(PATHS) or {path for path, href in added} != PATHS:
        raise AssertionError("Expected exactly three distinct new originals with the source folder paths")
    return dict(added)


def _stage_advertised(raw_route, raw_limit):
    if raw_route != "/documents/upload/folder-staging" or not isinstance(raw_limit, str):
        return False
    if not re.fullmatch(r"0|[1-9][0-9]*", raw_limit) or len(raw_limit) > 16:
        return False
    cap = int(raw_limit)
    return cap == 0 or SIZE <= cap <= (1 << 53) - 1


def verify_staged_folder_import(page, device, origin, serial):
    from playwright.sync_api import expect

    expected = _seed(device, serial)
    model = device.adb("shell", "getprop", "ro.product.model").strip()
    page.goto(origin + "/documents/", wait_until="domcontentloaded")
    expect(page).to_have_url(origin + "/documents/")
    page.wait_for_function(
        "() => typeof window.SimpleOfficeFolderImport?.count === 'function'",
        timeout=30000, polling=100,
    )
    form = page.locator("#document-upload-form")
    if not _stage_advertised(form.get_attribute("data-folder-stage-url"),
                             form.get_attribute("data-folder-stage-total-limit")):
        raise AssertionError("Native folder stage unavailable or configured cap too small")
    pick = page.locator("#pick-document-folder")
    start = page.locator("#start-folder-import")
    status = page.locator("#document-selection")
    rows = page.locator(".document-tree-document")
    expect(pick).to_be_enabled()
    before = imported_documents(page)
    _rows_by_id(before)
    assert not PATHS.intersection(path for path, _ in before)

    # Real system picker cancellation, not a synthetic URI/activity result.
    pick.click()
    device.wait_node(is_files_node, "actual Android Files folder picker")
    cancel_single_file_picker(page, device)
    expect(status).to_contain_text(re.compile("abgebrochen|cancelled|canceled", re.I))
    expect(start).to_be_hidden()
    assert _rows_by_id(imported_documents(page)) == _rows_by_id(before)

    pick.click()
    pick_fixture_folder(device, model, directory=DIRECTORY)
    expect(start).to_be_visible(timeout=30000)
    expect(start).to_be_enabled(timeout=30000)
    assert page.evaluate("window.SimpleOfficeFolderImport.count()") == 1
    assert _rows_by_id(imported_documents(page)) == _rows_by_id(before)
    start.click()
    expect(status).to_contain_text(
        re.compile(r"3 (?:Datei\(en\)|file\(s\)), 257\.0 MiB"), timeout=60000)
    expect(start).to_have_text(re.compile("Import bestätigen|Confirm import", re.I))
    expect(start).to_be_enabled()
    assert _rows_by_id(imported_documents(page)) == _rows_by_id(before)

    # Observe the real native event + already-rendered status. CDP cannot see native HTTP
    # requests; this proves middle-file confirmed progress, not transport ACK-loss timing.
    seen = set()
    def observe(message):
        if message.text in {PROGRESS_MARKER, DONE_MARKER}:
            seen.add(message.text)

    page.on("console", observe)
    try:
        page.evaluate("""({progress, done}) => {
          window.addEventListener('simpleoffice:folder-import', event => {
            const d=event.detail || {}, text=document.getElementById('document-selection')?.textContent || '';
            if(d.total!==3 || text!==d.message)return;
            const m=/^(?:Datei|File) 2: (\\d+(?:\\.\\d+)?) (?:von|of) 257\\.0 MiB (?:bestätigt|confirmed)\\.$/.exec(text);
            if(d.state==='uploading' && d.completed===1 && m && Number(m[1])>0)
              console.info(progress);
            if(d.state==='done' && d.completed===3) console.info(done);
          });
        }""", {"progress": PROGRESS_MARKER, "done": DONE_MARKER})
        documents = origin + "/documents"
        with page.expect_event("framenavigated", predicate=lambda frame: (
            frame == page.main_frame and frame.url in {documents, documents + "/"}
        ), timeout=300000):
            start.click()
        page.wait_for_load_state("domcontentloaded")
        if seen != {PROGRESS_MARKER, DONE_MARKER}:
            raise AssertionError("Native middle-file progress or completed count was not observed")
    finally:
        page.remove_listener("console", observe)

    expect(rows).to_have_count(len(before) + 3, timeout=60000)
    added = new_originals(before, imported_documents(page))
    for name, contents in SMALL.items():
        verify_original_bytes(page, origin, added[f"{DIRECTORY}/{name}"], contents)
    # Reuse the Phase3 bounded streaming SHA helper, not its WebView upload path.
    _verify_original(page, origin, added[f"{DIRECTORY}/{LARGE_NAME}"], expected)
    print("simpleoffice_android_staged_folder_picker=pass bytes=269484049 three-originals native-confirmed-progress streamed-original-sha256",
          flush=True)
