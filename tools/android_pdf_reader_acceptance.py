"""Exercise the local PDF Reader on an already authenticated APK WebView."""
from __future__ import annotations

import hashlib
import re
from io import BytesIO
from urllib.parse import urlsplit

from playwright.sync_api import expect

NAME = "android-reader-two-page-fixture.pdf"
TARGET = f"/sdcard/Download/{NAME}"
READER = re.compile(r"^(PDF im Reader anzeigen|Show PDF in Reader)$")
DOWNLOAD = re.compile(r"^(PDF herunterladen|Download PDF)$")


def fixture_pdf() -> bytes:
    # Different page sizes and painted content distinguish the rendered pages.
    streams = [b"0.9 0.1 0.1 rg 20 20 120 160 re f\n", b"0.1 0.1 0.9 rg 20 20 240 120 re f\n"]
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 300] /Resources << >> /Contents 5 0 R >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Resources << >> /Contents 6 0 R >>",
    ]
    objects.extend(
        f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"endstream"
        for stream in streams
    )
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


def verify(page, device, origin):
    from tools.android_acoustic_media_acceptance import cancel_system_save, choose_downloads, saved_digest
    from tools.android_sms_download_acceptance import APP, DOCS_UI, system_save

    device.adb("shell", "test", "!", "-e", TARGET)
    fixture = fixture_pdf()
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
    reader.click()
    image = page.locator("[data-reader-pdf-image]")
    frame = page.locator("[data-reader-pdf-frame]")
    expect(image).to_have_attribute("loading", "eager", timeout=20000)
    expect(image).to_be_visible(timeout=20000)
    image.evaluate("(img) => img.decode()")
    first = image.get_attribute("src")
    assert first and first.startswith("data:image/"), "Expected native page image"
    assert frame.get_attribute("src") is None
    assert_no_picker()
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
