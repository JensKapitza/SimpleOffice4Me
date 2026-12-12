"""Exercise the local PDF Reader on an already authenticated APK WebView."""
from __future__ import annotations

import re
from io import BytesIO

from playwright.sync_api import expect

NAME = "android-reader-two-page-fixture.pdf"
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
    from tools.android_sms_download_acceptance import DOCS_UI, system_save

    def assert_no_picker():
        assert not any(n.get("package") in DOCS_UI for n in device.nodes()), "Unexpected Android file dialog"

    page.goto(origin + "/documents/", wait_until="domcontentloaded")
    form = page.locator("#document-upload-form")
    form.locator("#document-files").set_input_files({
        "name": NAME, "mimeType": "application/pdf", "buffer": fixture_pdf(),
    })
    form.locator("button[type=submit]").click()
    detail_link = page.get_by_role("link", name=NAME, exact=True).first
    expect(detail_link).to_be_visible(timeout=30000)
    detail_link.click()
    reader = page.get_by_role("link", name=READER)
    expect(reader).to_be_visible()
    assert_no_picker()
    reader.click()
    image = page.locator("[data-reader-pdf-image]")
    frame = page.locator("[data-reader-pdf-frame]")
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
    page.go_back(wait_until="domcontentloaded")
    expect(page.get_by_role("link", name=DOWNLOAD)).to_be_visible()
    page.get_by_role("link", name=DOWNLOAD).click()
    device.wait_node(system_save, "Save PDF")
    device.adb("shell", "input", "keyevent", "KEYCODE_BACK")
    print("simpleoffice_android_pdf_reader_no_implicit_download=pass", flush=True)
