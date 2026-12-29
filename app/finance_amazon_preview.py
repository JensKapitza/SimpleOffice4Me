"""Private Amazon.de order and PDF matching preview; no persistence or network."""

import csv
from dataclasses import dataclass
from datetime import date
import hashlib
import json
from io import StringIO
import re
import shutil
from threading import BoundedSemaphore


CSV_LIMIT = 4 * 1024 * 1024
PDF_LIMIT = 3 * 1024 * 1024
MAX_PDFS = 6
_MAX_ROWS = 12000
_ORDER_ID = re.compile(r"[0-9]{3}-[0-9]{7}-[0-9]{7}")
_ORDER_LABEL = re.compile(
    r"(?im)^[ \t]*(?:Amazon[ \t]+)?(?:Bestell(?:nummer|-Nr\.?|[ \t]+Nr\.?)|"
    r"Order[ \t]+(?:ID|Number|No\.?))[ \t]*[:#]?[ \t]*(?:\n[ \t]*)?"
    r"([0-9]{3}-[0-9]{7}-[0-9]{7})(?![0-9-])"
)
_DOC_LABEL = re.compile(r"(?im)^[ \t]*(?:tax[ \t]+)?(credit[ \t]+(?:note|memo)|gutschrift|rechnung|invoice)\b")
_SLOT = BoundedSemaphore(1)


class AmazonPreviewError(ValueError):
    """Stable user-facing error key."""


@dataclass(frozen=True)
class Order:
    id: str
    day: str
    rows: int
    sources: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True)
class OrderPreview:
    orders: tuple[Order, ...]
    unknown_rows: int


def _order_day(value: str) -> str:
    value = value.strip()
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:[T ].*)?", value):
        return ""
    try:
        return date.fromisoformat(value[:10]).isoformat()
    except ValueError:
        return ""


def parse_orders(payload: bytes, *, maximum=CSV_LIMIT, max_rows=_MAX_ROWS) -> OrderPreview:
    if not payload or len(payload) > maximum:
        raise AmazonPreviewError("csv_size")
    try:
        text = payload.decode("utf-8-sig")
        if "\0" in text:
            raise AmazonPreviewError("csv_format")
        for dialect in ("excel", "excel-tab", "excel-semicolon"):
            delim = {"excel": ",", "excel-tab": "\t", "excel-semicolon": ";"}[dialect]
            reader = csv.reader(StringIO(text, newline=""), delimiter=delim, strict=True)
            raw = next(reader, [])
            headers = [field.strip().casefold() for field in raw]
            if not headers or len(headers) > 160:
                continue
            ids = [i for i, key in enumerate(headers) if key in {"order id", "orderid", "bestellnummer", "order number"}]
            dates = [i for i, key in enumerate(headers) if key in {"order date", "orderdate", "bestelldatum"}]
            if len(ids) != 1 or len(dates) > 1:
                continue
            groups: dict[str, tuple[set[str], int]] = {}
            unknown = 0
            for index, row in enumerate(reader):
                if index >= max_rows:
                    raise AmazonPreviewError("csv_rows")
                if not row or not any(row):
                    continue
                if len(row) != len(headers):
                    unknown += 1
                    continue
                identifier = row[ids[0]].strip()
                if not _ORDER_ID.fullmatch(identifier):
                    unknown += 1
                    continue
                day = _order_day(row[dates[0]]) if dates else ""
                seen, count = groups.get(identifier, (set(), 0))
                if day:
                    seen.add(day)
                groups[identifier] = (seen, count + 1)
            orders = tuple(
                Order(identifier, next(iter(days)) if len(days) == 1 else "", rows)
                for identifier, (days, rows) in groups.items()
            )
            return OrderPreview(orders, unknown)
    except (UnicodeError, csv.Error):
        raise AmazonPreviewError("csv_format") from None
    raise AmazonPreviewError("csv_format")


def _unique_json_fields(pairs):
    record = {}
    for key, value in pairs:
        if key in record:
            raise AmazonPreviewError("json_format")
        record[key] = value
    return record


def parse_physical_orders(payload: bytes, *, maximum=CSV_LIMIT, max_rows=_MAX_ROWS) -> OrderPreview:
    """Read an extracted Amazon Data Portability Physical Orders JSON array."""
    if not payload or len(payload) > maximum:
        raise AmazonPreviewError("order_size")
    try:
        records = json.loads(payload.decode("utf-8-sig"), object_pairs_hook=_unique_json_fields)
    except (UnicodeError, ValueError, RecursionError):
        raise AmazonPreviewError("json_format") from None
    if not isinstance(records, list):
        raise AmazonPreviewError("json_format")
    if len(records) > max_rows:
        raise AmazonPreviewError("csv_rows")
    groups: dict[str, tuple[set[str], int]] = {}
    unknown = 0
    for row in records:
        if not isinstance(row, dict) or row.get("marketplace") != "DE":
            unknown += 1
            continue
        identifier, placed = row.get("orderId"), row.get("orderDate")
        event = row.get("eventDate")
        day = _order_day(placed) if isinstance(placed, str) else ""
        if (not isinstance(identifier, str) or not _ORDER_ID.fullmatch(identifier)
                or not day or not isinstance(event, str) or not _order_day(event)):
            unknown += 1
            continue
        days, count = groups.get(identifier, (set(), 0))
        days.add(day)
        groups[identifier] = (days, count + 1)
    return OrderPreview(tuple(
        Order(identifier, next(iter(days)) if len(days) == 1 else "", rows)
        for identifier, (days, rows) in groups.items()
    ), unknown)


def match_pdf_text(text: str, known_ids: set[str]) -> tuple[str, str, str]:
    """Only explicit order labels may yield a unique proposal; amount and filename do not."""
    refs = set(_ORDER_LABEL.findall(text))
    kinds = {"credit" if match.casefold().startswith(("credit", "gutschrift")) else "invoice"
             for match in _DOC_LABEL.findall(text)}
    kind = next(iter(kinds)) if len(kinds) == 1 else "unknown"
    if len(refs) != 1:
        return ("ambiguous" if refs else "unverified", "", kind)
    ref = next(iter(refs))
    if ref not in known_ids or kind == "unknown":
        return "unverified", ref, kind
    return "suggested", ref, kind


def limit_amazon_preview_request() -> None:
    from flask import request

    if request.endpoint == "contact_audit.euer.finance.amazon_archive_preview":
        from .finance_amazon_archive_web import limit_archive_request
        return limit_archive_request()

    # The configured global upload cap applies; ZIP safety is enforced after upload.
    request.max_form_parts = min(request.max_form_parts or MAX_PDFS + 2, MAX_PDFS + 2)
    request.max_form_memory_size = min(request.max_form_memory_size or 64 * 1024, 64 * 1024)


def _pdf_text(payload: bytes) -> str:
    from .private_read_aloud import ReadAloudError
    from .reader_page_ocr import bounded_ocr_environment
    from .reader_speech_text import bounded_tool_output

    reader = shutil.which("pdftotext")
    if not reader or not payload.startswith(b"%PDF-"):
        return ""
    try:
        raw = bounded_tool_output(
            [reader, "-f", "1", "-l", "4", "-enc", "UTF-8", "-", "-"],
            payload=payload, max_output=96 * 1024, timeout=3,
            unavailable_code="unavailable", failure_code="invalid", timeout_code="timeout",
            env=bounded_ocr_environment(),
        )
    except (ReadAloudError, OSError):
        return ""
    return raw.decode("utf-8", errors="replace")


def show_amazon_preview(profile, *, error="", orders=None, documents=(), archive=None, status=200):
    from flask import current_app, g, make_response, render_template, url_for
    from .db import get_db
    from .finance_source_profiles import list_source_profiles, source_profile_display_refs
    from .finance_web_response import finance_access_denied_response, finance_session_is_current, private_finance_response

    def selected_ref():
        return source_profile_display_refs(list_source_profiles(
            get_db(), g.user["id"], profile["usage"],
        )).get(profile["id"], "")

    if not finance_session_is_current():
        return finance_access_denied_response()
    if profile is not None:
        denied = check_zip_access(profile)
        if denied is not None:
            return denied
    display_ref = selected_ref() if profile is not None else ""
    response = make_response(render_template(
        "finance/amazon_preview.html", error=error, orders=orders, documents=documents,
        profile=profile, archive=archive, profile_display_ref=display_ref,
        amazon_staging_url=url_for(".amazon_zip_staging_initialize") if profile and current_app.config.get("UPLOAD_STAGING_AVAILABLE", False) else "",
    ), status)
    if not finance_session_is_current():
        return finance_access_denied_response()
    if profile is not None:
        denied = check_zip_access(profile)
        if denied is not None:
            return denied
        if selected_ref() != display_ref:
            message = ("Source changed. Choose it again." if g.language == "en"
                       else "Die Quelle wurde geändert. Bitte erneut auswählen.")
            return private_finance_response(make_response(message, 409))
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def check_zip_access(profile):
    from flask import g, make_response
    from .db import get_db
    from .finance_source_profiles import lookup_source_profile
    from .finance_web_response import finance_access_denied_response, finance_session_is_current, private_finance_response

    if not finance_session_is_current():
        return finance_access_denied_response()
    current = lookup_source_profile(get_db(), g.user["id"], profile["id"], "amazon")
    if current is None or dict(current) != dict(profile):
        message = ("Source changed. Choose it again." if g.language == "en"
                   else "Die Quelle wurde geändert. Bitte erneut auswählen.")
        return private_finance_response(make_response(message, 409))
    return None


def preview_zip_response(stream, profile):
    """One ZIP parser/render path; caller must own the preview semaphore."""
    from .finance_amazon_zip import preview_amazon_zip

    denied = check_zip_access(profile)
    if denied is not None:
        return denied
    try:
        preview, documents, archive = preview_amazon_zip(stream, _pdf_text)
    except AmazonPreviewError as exc:
        denied = check_zip_access(profile)
        if denied is not None:
            return denied
        response = show_amazon_preview(profile, error=str(exc), status=400)
    else:
        denied = check_zip_access(profile)
        if denied is not None:
            return denied
        response = show_amazon_preview(profile, orders=preview, documents=documents, archive=archive)
    denied = check_zip_access(profile)
    return denied if denied is not None else response


def amazon_purchase_preview():
    from flask import abort, g, request
    from .db import get_db
    from .finance_source_profiles import lookup_source_profile

    selection = request.args.getlist("source")
    if len(selection) > 1:
        abort(400)
    profile = lookup_source_profile(get_db(), g.user["id"], selection[0], "amazon") if selection else None
    if selection and profile is None:
        abort(404)

    def show(**kwargs):
        return show_amazon_preview(profile, **kwargs)

    if request.method == "GET":
        return show()
    orders = request.files.getlist("orders")
    pdfs = [f for f in request.files.getlist("pdfs") if f.filename]
    if len(orders) != 1 or not orders[0].filename or len(pdfs) > MAX_PDFS or set(request.files) - {"orders", "pdfs"}:
        return show(error="invalid", status=400)
    is_zip = orders[0].filename.lower().endswith(".zip")
    if is_zip and profile is None:
        return show(error="zip_source", status=400)
    if is_zip and pdfs:
        return show(error="zip_separate", status=400)
    if not _SLOT.acquire(blocking=False):
        return show(error="busy", status=503)
    try:
        if is_zip:
            return preview_zip_response(orders[0].stream, profile)
        try:
            data = orders[0].stream.read(CSV_LIMIT + 1)
            parser = parse_physical_orders if orders[0].filename.lower().endswith(".json") else parse_orders
            preview = parser(data)
        except AmazonPreviewError as exc:
            return show(error=str(exc), status=400)
        known_ids = {order.id for order in preview.orders}
        seen = set()
        documents = []
        for number, item in enumerate(pdfs, 1):
            payload = item.stream.read(PDF_LIMIT + 1)
            if len(payload) > PDF_LIMIT:
                state, ref, kind = "large", "", "unknown"
            else:
                digest = hashlib.sha256(payload).digest()
                if digest in seen:
                    state, ref, kind = "duplicate", "", "unknown"
                else:
                    seen.add(digest)
                    state, ref, kind = match_pdf_text(_pdf_text(payload), known_ids)
            documents.append((number, state, ref, kind))
        return show(orders=preview, documents=documents)
    finally:
        _SLOT.release()
