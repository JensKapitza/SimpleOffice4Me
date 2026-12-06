"""Render exact registered location-code payloads; never infer EAN from text."""
from __future__ import annotations

from reportlab.graphics import renderSVG
from reportlab.graphics.barcode import createBarcodeDrawing
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing

from .location_codes import normalize_code

FORMATS = {"code128": "Code 128", "qr": "QR", "ean8": "EAN-8", "ean13": "EAN-13"}


def _ean_payload(code, width):
    if len(code) != width or not code.isascii() or not code.isdigit():
        raise ValueError(f"EAN-{width} benötigt genau {width} Ziffern.")
    base, actual = code[:-1], int(code[-1])
    weighted = sum(int(digit) * (3 if index % 2 == 0 else 1)
                   for index, digit in enumerate(reversed(base)))
    if (-weighted) % 10 != actual:
        raise ValueError(f"Die EAN-{width}-Prüfziffer stimmt nicht. Der gespeicherte Code wird nicht geändert.")
    # ReportLab computes the same check digit from this already verified base.
    return base


def validate_label(value, kind):
    if kind not in FORMATS:
        raise ValueError("Unbekanntes Etikettenformat.")
    code = normalize_code(value)
    if kind in {"ean8", "ean13"}:
        _ean_payload(code, 8 if kind == "ean8" else 13)
    return code


def label_svg(value, kind):
    code = validate_label(value, kind)
    if kind == "qr":
        widget = QrCodeWidget(code, barWidth=180, barHeight=180, barBorder=4)
        drawing = Drawing(180, 180)
        drawing.add(widget)
    elif kind == "code128":
        drawing = createBarcodeDrawing("Code128", value=code, barWidth=1.1, barHeight=66,
                                       humanReadable=True, quiet=True)
    else:
        width = 8 if kind == "ean8" else 13
        drawing = createBarcodeDrawing(f"EAN{width}", value=_ean_payload(code, width),
                                       barWidth=1.2, barHeight=67, humanReadable=True, quiet=True)
    return renderSVG.drawToString(drawing)
