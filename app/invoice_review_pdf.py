"""Generate a shareable discussion copy, not an invoice or an export snapshot."""
from __future__ import annotations

import io
import json
from typing import Any

from pypdf import PdfReader, PdfWriter
from reportlab.lib import colors
from reportlab.pdfgen import canvas

from .business_document_generation import _invoice_content_pdf

_REVIEW_MARK = "ZUR FREIGABE - KEINE RECHNUNG - NICHT ZAHLEN"
_REVIEW_LINE_FIELDS = ("line_id", "description", "quantity", "unit", "net_unit_price", "vat_rate", "net_total")


def _review_data(draft: dict[str, Any]) -> dict[str, Any]:
    # The shareable copy uses the safe default renderer, never an uploaded
    # letterhead/PDF or the editable draft export. Do not copy entire records.
    return {
        "invoice_number": "",
        "buyer": {"label": draft["buyer"]["label"]},
        "seller": {"name": draft["seller"]["name"]},
        "issue_date": draft["issue_date"],
        "currency": draft.get("currency", "EUR"),
        "service_date": draft["service_date"],
        "due_date": "",
        "payment_terms": "Nur zur Abstimmung. Bitte nicht zahlen.",
        "lines": [{field: line[field] for field in _REVIEW_LINE_FIELDS} for line in draft["lines"]],
        "totals": {field: draft["totals"][field] for field in ("net", "tax", "gross")},
    }


def invoice_review_pdf(draft: dict[str, Any]) -> bytes:
    if draft.get("status") != "draft":
        raise ValueError("review copies require an editable invoice draft")
    fields = _review_data(draft)
    if len(json.dumps(fields, ensure_ascii=False).encode()) > 128 * 1024:
        raise ValueError("review document is too large")
    reader = PdfReader(io.BytesIO(_invoice_content_pdf(fields, review=True)))
    writer = PdfWriter()
    for page in reader.pages:
        width, height = float(page.mediabox.width), float(page.mediabox.height)
        stamp = io.BytesIO()
        layer = canvas.Canvas(stamp, pagesize=(width, height))
        layer.setFont("Helvetica-Bold", 10)
        layer.setFillColor(colors.HexColor("#9a2121"))
        layer.drawCentredString(width / 2, 28, _REVIEW_MARK)
        layer.save()
        stamp.seek(0)
        writer.add_page(page).merge_page(PdfReader(stamp).pages[0])
    result = io.BytesIO()
    writer.write(result)
    return result.getvalue()
