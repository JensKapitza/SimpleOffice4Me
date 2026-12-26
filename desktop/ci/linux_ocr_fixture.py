"""Generate one deterministic raster-only PDF for the isolated AppImage smoke."""
from __future__ import annotations

import re
import subprocess
import struct
import zlib
from pathlib import Path

OCR_WORD = "QUARTZ"
OCR_NAME = "SyntheticRasterOriginal.pdf"
PHOTO_WORD = "KOMPASS"
PHOTO_NAME = "SyntheticPhotoOriginal.png"


def pdf_bytes(objects: list[bytes]) -> bytes:
    data = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for index, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f"{index} 0 obj\n".encode("ascii") + obj + b"\nendobj\n")
    xref = len(data)
    data.extend(f"xref\n0 {len(objects)+1}\n0000000000 65535 f \n".encode("ascii"))
    for offset in offsets:
        data.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    data.extend(f"trailer\n<< /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("ascii"))
    return bytes(data)


def stream(content: bytes, dictionary: bytes = b"") -> bytes:
    return b"<< /Length " + str(len(content)).encode("ascii") + b" " + dictionary + b" >>\nstream\n" + content + b"\nendstream"


def render_pixels(root: Path, *, photo: bool = False) -> tuple[int, int, bytes]:
    # Render fixed test text only, not a document from the user or a remote source.
    vector = root / ("photo-source-vector.pdf" if photo else "ocr-source-vector.pdf")
    title = b"PHOTO KOMPASS" if photo else b"SCANNED QUARTZ"
    vector.write_bytes(pdf_bytes([
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 550 250] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>",
        stream(b"BT /F1 48 Tf 75 110 Td (" + title + b") Tj ET"),
    ]))
    prefix = root / ("photo-fixture-pixels" if photo else "ocr-fixture-pixels")
    subprocess.run(["pdftoppm", "-r", "180", "-gray", "-singlefile", str(vector), str(prefix)],
                   capture_output=True, check=True, timeout=15)
    pgm = prefix.with_suffix(".pgm").read_bytes()
    match = re.match(rb"P5\s+(\d+)\s+(\d+)\s+255\n", pgm)
    if not match:
        raise RuntimeError("Unexpected synthetic PGM header")
    width, height = (int(match.group(i)) for i in (1, 2))
    pixels = pgm[match.end():]
    if not 0 < width * height <= 4_000_000 or len(pixels) != width * height:
        raise RuntimeError("Unexpected synthetic raster dimensions")
    return width, height, pixels


def raster_fixture(root: Path) -> bytes:
    width, height, pixels = render_pixels(root)
    payload = pdf_bytes([
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 550 250] /Resources << /XObject << /Im0 4 0 R >> >> /Contents 5 0 R >>",
        stream(zlib.compress(pixels), f"/Type /XObject /Subtype /Image /Width {width} /Height {height} /ColorSpace /DeviceGray /BitsPerComponent 8 /Filter /FlateDecode".encode("ascii")),
        stream(b"q 550 0 0 250 0 0 cm /Im0 Do Q"),
    ])
    raster = root / "ocr-fixture.pdf"
    raster.write_bytes(payload)
    extracted = subprocess.run(["pdftotext", str(raster), "-"], capture_output=True, check=True, timeout=15).stdout
    if extracted.strip():
        raise RuntimeError("OCR fixture unexpectedly contains a text layer")
    return payload


def photo_fixture(root: Path) -> bytes:
    width, height, pixels = render_pixels(root, photo=True)
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = b"".join(b"\x00" + pixels[i:i + width] for i in range(0, len(pixels), width))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
