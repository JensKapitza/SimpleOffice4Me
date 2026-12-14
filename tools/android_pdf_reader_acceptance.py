"""Exercise the local PDF Reader on an already authenticated APK WebView."""
from __future__ import annotations

import hashlib
import json
import re
from io import BytesIO
from urllib.parse import urlsplit

from playwright.sync_api import expect

NAME = "android-reader-search-fixture.pdf"
TARGET = f"/sdcard/Download/{NAME}"
READER = re.compile(r"^(PDF im Reader anzeigen|Show PDF in Reader)$")
DOWNLOAD = re.compile(r"^(PDF herunterladen|Download PDF)$")


FIND_PHRASE = "Quokka search marker"


def fixture_pdf(page_count: int = 2) -> bytes:
    # Preserve the first two contrasting pages used by the navigation checks.
    # Only the last page of the extended search fixture has selectable text.
    if page_count not in (2, 33):
        raise ValueError("unexpected PDF fixture size")
    page_refs = " ".join(f"{4 + offset * 2} 0 R" for offset in range(page_count))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{page_refs}] /Count {page_count} >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for offset in range(page_count):
        width, height = (300, 200) if offset == 1 else (200, 300)
        if offset == 0:
            stream = b"0.9 0.1 0.1 rg 20 20 120 160 re f\n"
        elif offset == 1:
            stream = b"0.1 0.1 0.9 rg 20 20 240 120 re f\n"
        elif offset == 32:
            stream = f"BT /F1 14 Tf 10 240 Td ({FIND_PHRASE}) Tj ET\n".encode()
        else:
            stream = b""
        objects.append((
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width} {height}] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {5 + offset * 2} 0 R >>"
        ).encode())
        objects.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream")
    out = BytesIO(b"%PDF-1.4\n")
    out.seek(0, 2)
    offsets = []
    for index, obj in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(f"{index} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(offsets) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        out.write(f"{offset:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(offsets) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


def verify_native_zoom(page):
    box = page.locator("[data-reader-native-pdf]")

    def wait_zoom(percent):
        page.wait_for_function("""percent => {
          const box = document.querySelector('[data-reader-native-pdf]');
          const img = document.querySelector('[data-reader-pdf-image]');
          if (!box || !img || box.classList.contains('d-none') ||
              img.style.width !== `${percent}%` || !img.complete || !img.naturalWidth) return false;
          const displayedWidth = img.getBoundingClientRect().width;
          return box.clientWidth > 0 && img.naturalWidth <= 2048 &&
            Math.abs(displayedWidth - box.clientWidth * percent / 100) <= 2;
        }""", arg=percent, timeout=20000)

    wait_zoom(100)
    page.locator("[data-reader-font-plus]").click()
    wait_zoom(110)
    assert box.evaluate("""box => {
      box.scrollLeft = box.scrollWidth;
      return box.scrollWidth > box.clientWidth && box.scrollLeft > 0;
    }"""), "Zoomed page must be horizontally scrollable"
    page.locator("[data-reader-prev]").click()
    expect(page.locator("[data-reader-position]")).to_have_value("1")
    wait_zoom(110)
    page.locator("[data-reader-font-minus]").click()
    wait_zoom(100)
    page.locator("[data-reader-font-minus]").click()
    wait_zoom(90)
    assert box.evaluate("box => box.scrollWidth <= box.clientWidth + 1"), "Reduced page must fit"
    print("simpleoffice_android_pdf_reader_visual_zoom=pass", flush=True)


def verify_native_find(page):
    image = page.locator("[data-reader-pdf-image]")
    previous = image.get_attribute("src")
    assert previous and previous.startswith("data:image/"), "Native PDF page is not ready"
    query = page.locator("[data-reader-find-query]")
    more = page.locator("[data-reader-find-next]")
    results = page.locator("[data-reader-find-results]")
    query.fill(FIND_PHRASE.lower())
    page.locator("[data-reader-find-start]").click()
    expect(more).to_be_visible(timeout=20000)
    expect(more).to_be_enabled()
    expect(results.locator("li")).to_have_count(0)
    expect(page.locator("[data-reader-find-status]")).to_contain_text("1–32 / 33")
    more.click()
    expect(results.locator("mark")).to_have_text(FIND_PHRASE, timeout=20000)
    expect(results.locator("li")).to_have_count(1)
    expect(more).to_be_hidden()
    expect(page.locator("[data-reader-position]")).to_have_value("33")
    page.wait_for_function(
        """previous => {
          const img = document.querySelector("[data-reader-pdf-image]");
          return img && img.src.startsWith("data:image/jpeg;base64,") && img.src !== previous
            && img.complete && img.naturalWidth > 0;
        }""", arg=previous, timeout=20000,
    )
    print("simpleoffice_android_pdf_reader_native_find=pass", flush=True)


def verify(page, device, origin):
    from tools.android_acoustic_media_acceptance import cancel_system_save, choose_downloads, saved_digest
    from tools.android_sms_download_acceptance import APP, DOCS_UI, system_save

    device.adb("shell", "test", "!", "-e", TARGET)
    fixture = fixture_pdf(33)
    picker_baseline = device.download_phases().count("picker-opened")

    def assert_no_picker():
        assert not any(n.get("package") in DOCS_UI for n in device.nodes()), "Unexpected Android file dialog"
        assert device.download_phases().count("picker-opened") == picker_baseline, "Unexpected native download"

    # Seed only the synthetic fixture through the authenticated WebView and
    # actual upload route. The Android Files picker is not part of this setup.
    documents = origin + "/documents/"
    if page.url.rstrip("/") != documents.rstrip("/"):
        response = page.goto(documents, wait_until="domcontentloaded")
        if not response or not response.ok or page.url.rstrip("/") != documents.rstrip("/"):
            code = response.status if response is not None else "no response"
            raise AssertionError(f"Documents is unavailable: HTTP {code}, path {urlsplit(page.url).path}")
    expect(page.locator("#capture-first")).to_be_visible()
    result = page.evaluate("""async ({name, bytes}) => {
      const csrf = document.querySelector('meta[name="csrf-token"]')?.content;
      if (!csrf) throw new Error("Missing CSRF token for test fixture");
      const data = new FormData();
      data.set('batch_upload', '1');
      data.append('files', new Blob([Uint8Array.from(bytes)], {type: 'application/pdf'}), name);
      const response = await fetch('/documents/upload', {
        method: 'POST', credentials: 'same-origin', mode: 'same-origin',
        redirect: 'error', headers: {'X-CSRF-Token': csrf}, body: data,
      });
      if (!response.ok) throw new Error('PDF fixture upload failed: HTTP ' + response.status);
      return await response.json();
    }""", {"name": NAME, "bytes": list(fixture)})
    assert result.get("ok") is True and result.get("stored") == 1, "PDF fixture was not stored"

    page.reload(wait_until="domcontentloaded")
    row = page.locator(".document-tree-document").filter(has=page.get_by_text(NAME, exact=True))
    expect(row).to_have_count(1, timeout=30000)
    page.locator('[data-tree-action="open"]').click()
    expect(row.locator("summary")).to_be_visible()
    row.get_by_role("link", name=re.compile(r"^(Open|Öffnen)$")).click()
    detail = page.url
    reader = page.get_by_role("link", name=READER)
    expect(reader).to_be_visible()
    assert_no_picker()
    # Hold the real bridge on this one Reader document until its warning
    # appears. The native shim still runs normally and registers its listeners.
    # No renderer, JPEG, fetch or clock is replaced.
    reader_href = reader.get_attribute("href")
    assert reader_href is not None
    reader_path = urlsplit(reader_href).path
    page.add_init_script(script="""(readerPath => {
      if (location.pathname !== readerPath) return;
      let bridge;
      let released = false;
      Object.defineProperty(window, 'SimpleOfficePdf', {
        configurable: true,
        get: () => released ? bridge : undefined,
        set: value => { bridge = value; },
      });
      window.__simpleofficePdfAcceptance = {
        available: () => typeof bridge?.render === 'function',
        release: () => {
          released = true;
          window.dispatchEvent(new Event('simpleoffice:native-ready'));
        },
      };
    })(""" + json.dumps(reader_path) + ");")
    reader.click()
    image = page.locator("[data-reader-pdf-image]")
    frame = page.locator("[data-reader-pdf-frame]")
    error = page.locator("[data-reader-error]")
    note = page.locator("[data-reader-add-note]")
    page.wait_for_function("() => window.__simpleofficePdfAcceptance?.available()")
    expect(error).to_have_text(re.compile(r"PDF-Reader ist .*nicht bereit"), timeout=15000)
    expect(error).to_be_visible()
    expect(image).not_to_be_visible()
    expect(note).to_be_disabled()
    assert frame.get_attribute("src") is None
    assert_no_picker()
    page.evaluate("() => window.__simpleofficePdfAcceptance.release()")
    expect(image).to_have_attribute("loading", "eager", timeout=20000)
    expect(image).to_be_visible(timeout=20000)
    image.evaluate("(img) => img.decode()")
    first = image.get_attribute("src")
    assert first and first.startswith("data:image/"), "Expected native page image"
    expect(error).not_to_be_visible()
    expect(note).to_be_enabled()
    assert frame.get_attribute("src") is None
    assert_no_picker()
    print("simpleoffice_android_pdf_reader_delayed_bridge_recovery=pass", flush=True)
    page.locator("[data-reader-next]").click()
    expect(page.locator("[data-reader-position]")).to_have_value("2")
    page.wait_for_function(
        """previous => {
          const img = document.querySelector("[data-reader-pdf-image]");
          return img && img.src.startsWith("data:image/jpeg;base64,") && img.src !== previous
            && img.complete && img.naturalWidth > 0;
        }""", arg=first,
    )
    expect(image).to_be_visible()
    assert frame.get_attribute("src") is None
    assert_no_picker()

    # Real WebView number input: a decimal must not replace the rendered page
    # or start a second native request. Integer navigation above still works.
    second = image.get_attribute("src")
    position = page.locator("[data-reader-position]")
    position.fill("1.5")
    expect(position).to_have_value("1.5")
    position.dispatch_event("change")
    expect(position).to_have_value("2")
    expect(image).to_be_visible()
    assert image.get_attribute("src") == second
    expect(note).to_be_enabled()
    assert frame.get_attribute("src") is None
    assert_no_picker()
    print("simpleoffice_android_pdf_reader_integer_page_input=pass", flush=True)

    verify_native_zoom(page)
    verify_native_find(page)
    assert frame.get_attribute("src") is None
    assert_no_picker()

    page.goto(detail, wait_until="domcontentloaded")
    expect(page.get_by_role("link", name=DOWNLOAD)).to_be_visible()
    page.get_by_role("link", name=DOWNLOAD).click()
    device.wait_node(system_save, "Save PDF")
    cancel_system_save(device)
    device.wait_node(lambda node: node.get("package") == APP, "return to SimpleOffice after canceling PDF download")
    page.wait_for_function("() => document.visibilityState === 'visible' && document.hasFocus()")
    device.adb("shell", "test", "!", "-e", TARGET)
    print("simpleoffice_android_pdf_reader_no_implicit_download=pass", flush=True)

    page.get_by_role("link", name=DOWNLOAD).click()
    device.click(choose_downloads(device))
    actual_digest = saved_digest(device, len(fixture), remote_path=TARGET)
    assert actual_digest == hashlib.sha256(fixture).digest(), "Saved PDF differs from the uploaded bytes"
    device.wait_node(lambda node: node.get("package") == APP, "return to SimpleOffice after saving PDF")
    page.wait_for_function("() => document.visibilityState === 'visible' && document.hasFocus()")
    print("simpleoffice_android_pdf_reader_explicit_save_bytes=pass", flush=True)
