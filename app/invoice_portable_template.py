"""Portable invoice lines, deliberately disconnected from the source record."""
from __future__ import annotations

import json
import re

from flask import abort, g, request

from .access_control import has_feature
from .invoice_draft_exchange import LINE, MAX_BYTES, MAX_LINES, _unique_pairs, validate_exchange_positions
from .invoice_internal_package import MAX_UPLOAD_BYTES, read_internal_exchange

TEMPLATE_FORMAT = "simpleoffice-invoice-template-v1"


def _currency(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Z]{3}", value):
        raise ValueError("invalid template currency")
    return value


def write_invoice_template(lines: list[dict], currency: str) -> bytes:
    if len(lines) > MAX_LINES:
        raise ValueError("too many lines")
    positions = [{"position": index, **{
        key: str(line.get(key, "") if line.get(key) is not None else "") for key in LINE
    }} for index, line in enumerate(lines, 1)]
    validate_exchange_positions(positions)
    data = json.dumps({"format": TEMPLATE_FORMAT, "positions": positions, "currency": _currency(currency)}, ensure_ascii=False, indent=2).encode()
    if len(data) > MAX_BYTES:
        raise ValueError("template too large")
    return data


def read_template_lines(raw: bytes) -> dict:
    if len(raw) > MAX_UPLOAD_BYTES:
        raise ValueError("template too large")
    if raw.startswith(b"PK\x03\x04"):
        body = read_internal_exchange(raw)
        positions, currency = body["positions"], body["header"]["currency"]
    else:
        if len(raw) > MAX_BYTES:
            raise ValueError("template too large")
        body = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_pairs)
        if isinstance(body, dict) and body.get("format") == TEMPLATE_FORMAT:
            if set(body) != {"format", "positions", "currency"}:
                raise ValueError("unknown template fields")
            positions, currency = body["positions"], body["currency"]
            validate_exchange_positions(positions)
        else:
            body = read_internal_exchange(raw)
            positions, currency = body["positions"], body["header"]["currency"]
    return {"positions": [{key: line[key] for key in LINE} for line in positions], "currency": _currency(currency)}


def template_lines_from_request() -> dict | None:
    if request.method != "POST":
        return None
    if "invoice_template" not in request.files and request.form.get("action") != "preview_template":
        return None
    if not has_feature(g.user, "documents"):
        abort(403)
    if (request.form.get("action") != "preview_template" or request.form.get("invoice_id")
            or request.form.get("task_id") or request.args):
        abort(400, "Eine Vorlage kann nur in einen neuen Rechnungsentwurf übernommen werden.")
    source = request.files.get("invoice_template")
    if source is None or not source.filename:
        abort(400, "Bitte eine interne Datei auswählen.")
    try:
        return read_template_lines(source.stream.read(MAX_UPLOAD_BYTES + 1))
    except (ValueError, KeyError, TypeError, RecursionError):
        abort(422, "Keine gültige interne Rechnungsvorlage oder Entwurfsdatei.")
