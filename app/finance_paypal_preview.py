"""Read-only, bounded PayPal Activity Download CSV preview (English headers)."""
from __future__ import annotations

import csv
from collections import Counter
from dataclasses import dataclass
import hashlib
from io import StringIO
import re

CSV_LIMIT = 4 * 1024 * 1024
MAX_ROWS = 2000
_REQUIRED = ("Date", "Type", "Status", "Currency", "Gross", "Fee", "Net",
             "Transaction ID", "Reference Txn ID", "Balance Impact")
_STATUS = frozenset(("Completed", "Denied", "Reversed", "Pending", "Active", "Expired",
                     "Unverified", "Voided", "Processing", "Processed", "Created", "Canceled",
                     "Error", "Draft", "Unpaid", "Paid", "Unpaid (sent)", "Marked as paid",
                     "Marked as refunded", "Refunded", "Partially refunded", "Scheduled",
                     "Partially paid", "Payment pending"))
_IMPACT = frozenset(("Debit", "Credit", "Memo"))
# Current report currency codes: https://developer.paypal.com/reports/reference/supported-currencies
_CURRENCIES = frozenset("AUD BRL CAD CNY CZK DKK EUR HKD HUF ILS JPY MYR MXN TWD NZD NOK PHP PLN GBP SGD SEK CHF THB USD".split())
_MONEY = re.compile(r"[+-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?", re.ASCII)


class PayPalPreviewError(ValueError):
    """Stable error code, not source content."""


@dataclass(frozen=True)
class ActivityRow:
    line: int
    end_line: int
    day: str
    time: str
    timezone: str
    kind: str
    status: str
    currency: str
    gross: str
    fee: str
    net: str
    transaction: str
    reference: str
    impact: str
    balance: str


@dataclass(frozen=True)
class ActivityPreview:
    digest: str
    rows: tuple[ActivityRow, ...]
    repeated_ids: frozenset[str]


def _value(row, field, limit, *, required=False):
    value = row.get(field, "").strip()
    if (required and not value) or len(value) > limit or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise PayPalPreviewError("format")
    return value


def _money(row, field, *, required=False):
    value = _value(row, field, 25, required=required)
    if value and not _MONEY.fullmatch(value):
        raise PayPalPreviewError("numbers")
    # Keep the supplied sign and all decimal digits; no exchange, rounding or fee inference.
    return value.replace(",", "")


def _activity_row(row, line, end_line):
    status = _value(row, "Status", 127, required=True)
    impact = _value(row, "Balance Impact", 64, required=True)
    currency = _value(row, "Currency", 3, required=True)
    if status not in _STATUS or impact not in _IMPACT or currency not in _CURRENCIES:
        raise PayPalPreviewError("format")
    return ActivityRow(
        line, end_line, _value(row, "Date", 10, required=True),
        _value(row, "Time", 8), _value(row, "TimeZone", 32),
        _value(row, "Type", 100, required=True), status, currency,
        _money(row, "Gross", required=True), _money(row, "Fee"), _money(row, "Net"),
        _value(row, "Transaction ID", 24, required=True),
        _value(row, "Reference Txn ID", 24), impact, _money(row, "Balance"),
    )


def parse_activity_csv(payload: bytes) -> ActivityPreview:
    """Preview documented fields, retaining repeat rows and CSV physical line ranges."""
    if not payload or len(payload) > CSV_LIMIT:
        raise PayPalPreviewError("size")
    try:
        text = payload.decode("utf-8-sig")
        if "\0" in text:
            raise PayPalPreviewError("format")
        reader = csv.reader(StringIO(text, newline=""), strict=True)
        headers = [field.strip() for field in next(reader, [])]
        if (len(headers) > 160 or len(set(headers)) != len(headers)
                or not set(_REQUIRED).issubset(headers)):
            raise PayPalPreviewError("format")
        rows = []
        while True:
            start = reader.line_num + 1
            values = next(reader, None)
            if values is None:
                break
            if len(rows) >= MAX_ROWS:
                raise PayPalPreviewError("rows")
            if len(values) != len(headers):
                raise PayPalPreviewError("format")
            rows.append(_activity_row(dict(zip(headers, values)), start, reader.line_num))
        if not rows:
            raise PayPalPreviewError("format")
    except (UnicodeError, csv.Error):
        raise PayPalPreviewError("format") from None
    repeats = Counter(row.transaction for row in rows)
    return ActivityPreview(hashlib.sha256(payload).hexdigest(), tuple(rows),
                           frozenset(key for key, count in repeats.items() if count > 1))


def limit_paypal_preview_request():
    """Limit this parser's request before the shared CSRF hook reads multipart data."""
    from flask import abort, request

    if request.endpoint != "contact_audit.euer.finance.paypal_activity_preview" or request.method != "POST":
        return
    if request.mimetype != "multipart/form-data":
        abort(415)
    limit = CSV_LIMIT + 64 * 1024
    previous = request.max_content_length
    request.max_content_length = min(previous, limit) if previous is not None else limit
    if request.content_length is None or request.content_length > request.max_content_length or request.headers.get("Transfer-Encoding"):
        abort(413)
    request.max_form_parts = min(request.max_form_parts or 2, 2)
    request.max_form_memory_size = min(request.max_form_memory_size or 64 * 1024, 64 * 1024)


def paypal_activity_preview():
    from flask import abort, g, make_response, redirect, render_template, request, url_for
    from .db import get_db
    from .finance_source_profiles import list_source_profiles, lookup_source_profile, source_profile_display_refs
    from .finance_web_response import finance_access_denied_response, finance_session_is_current, private_finance_response

    if not finance_session_is_current():
        return finance_access_denied_response()
    sources = request.args.getlist("source")
    if request.method == "GET" and not sources:
        # A normal entry without a source opens the explicit selection, not an account.
        return private_finance_response(redirect(url_for(".source_profiles_view"), code=303))
    if len(sources) != 1:
        abort(400)
    profile = lookup_source_profile(get_db(), g.user["id"], sources[0], "paypal")
    if profile is None:
        abort(404)

    def identity():
        return source_profile_display_refs(list_source_profiles(
            get_db(), g.user["id"], profile["usage"],
        )).get(profile["id"], "")

    def recheck(ref):
        if not finance_session_is_current():
            return finance_access_denied_response()
        current = lookup_source_profile(get_db(), g.user["id"], profile["id"], "paypal")
        if current is None or dict(current) != dict(profile) or identity() != ref:
            message = ("Source changed. Choose it again." if g.language == "en"
                       else "Die Quelle wurde geändert. Bitte erneut auswählen.")
            return private_finance_response(make_response(message, 409))
        return None

    ref = identity()
    preview, error = None, ""
    if request.method == "POST":
        files = request.files.getlist("activity")
        if len(files) != 1 or not files[0].filename or set(request.files) != {"activity"}:
            error = "format"
        else:
            try:
                preview = parse_activity_csv(files[0].stream.read(CSV_LIMIT + 1))
            except PayPalPreviewError as exc:
                error = str(exc)
    denied = recheck(ref)
    if denied is not None:
        return denied
    response = private_finance_response(make_response(render_template(
        "finance/paypal_preview.html", profile=profile, display_ref=ref,
        preview=preview, error=error, max_rows=MAX_ROWS,
    ), 400 if error else 200))
    denied = recheck(ref)
    return denied if denied is not None else response
