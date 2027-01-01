"""Portable, bounded editing format for an existing outgoing invoice draft."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from flask import g, has_request_context
from werkzeug.datastructures import MultiDict
from werkzeug.exceptions import Conflict

from .einvoice_snapshot import snapshot_digest

FORMAT = "simpleoffice-invoice-draft-v1"
MAX_BYTES = 192_000
MAX_LINES = 150
HEADER = {
    "issue_date": 10, "service_date": 10, "service_date_from": 10, "service_date_to": 10,
    "payment_days": 4, "currency": 3, "payment_terms": 1000,
    "buyer_reference": 100, "order_reference": 100, "contract_reference": 100,
}
LINE = {
    "description": 1500, "category": 160, "quantity": 22, "unit": 8, "net_unit_price": 22,
    "vat_rate": 12, "discount_percent": 12, "vat_category": 4, "exemption_reason": 500,
}
_AMOUNT = re.compile(r"-?[0-9]{1,10}(?:[.,][0-9]{1,6})?")


def export_draft(row: dict) -> dict:
    period = row.get("service_period") or {}
    fields = {key: str(row.get(key) or "") for key in HEADER}
    fields.update(
        service_date_from=str(period.get("from") or ""), service_date_to=str(period.get("to") or ""),
        payment_days=str((date.fromisoformat(row["due_date"]) - date.fromisoformat(row["issue_date"])).days),
    )
    lines = [{"position": index, **{key: str(line.get(key, "") if line.get(key) is not None else "") for key in LINE}}
             for index, line in enumerate(row["lines"], 1)]
    return {"format": FORMAT, "invoice_id": row["invoice_id"], "base": snapshot_digest(row),
            "header": fields, "positions": lines}


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _text_fields(value: object, schema: dict) -> dict:
    if not isinstance(value, dict) or set(value) != set(schema):
        raise ValueError("unexpected fields")
    if any(not isinstance(text, str) or len(text) > schema[key] or
           any(ord(char) < 32 and char not in "\r\n\t" or 0xD800 <= ord(char) <= 0xDFFF for char in text)
           for key, text in value.items()):
        raise ValueError("invalid or oversized fields")
    return value


def read_exchange(raw: bytes) -> dict:
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError("file is empty or too large")
    body = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_pairs)
    if (not isinstance(body, dict) or set(body) != {"format", "invoice_id", "base", "header", "positions"}
            or body["format"] != FORMAT or not isinstance(body["invoice_id"], str)
            or not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", body["invoice_id"])
            or not isinstance(body["base"], str) or not re.fullmatch(r"[0-9a-f]{64}", body["base"])):
        raise ValueError("invalid exchange envelope")
    header = _text_fields(body["header"], HEADER)
    for key in ("issue_date", "service_date", "service_date_from", "service_date_to"):
        if header[key] or key in {"issue_date", "service_date"}:
            if date.fromisoformat(header[key]).isoformat() != header[key]:
                raise ValueError("date is not in YYYY-MM-DD format")
    if not re.fullmatch(r"[A-Z]{3}", header["currency"]) or not re.fullmatch(r"[0-9]{1,4}", header["payment_days"]):
        raise ValueError("invalid currency or payment days")
    validate_exchange_positions(body["positions"])
    return body


def validate_exchange_positions(positions: object) -> None:
    if not isinstance(positions, list) or not 1 <= len(positions) <= MAX_LINES:
        raise ValueError("invalid number of positions")
    for index, line in enumerate(positions, 1):
        if not isinstance(line, dict) or type(line.get("position")) is not int or line["position"] != index:
            raise ValueError("positions must retain their original ordering")
        line = _text_fields({key: value for key, value in line.items() if key != "position"}, LINE)
        if not line["description"].strip() or any(
            not _AMOUNT.fullmatch(line[key] or ("0" if key == "discount_percent" else ""))
            for key in ("quantity", "net_unit_price", "vat_rate", "discount_percent")
        ):
            raise ValueError("invalid position values")

def exchange_form(row: dict, body: dict) -> MultiDict:
    if body["invoice_id"] != row["invoice_id"] or body["base"] != snapshot_digest(row):
        raise ValueError("different or stale draft")
    buyer = row["buyer"]
    electronic = buyer.get("electronic_address") or {}
    mode = buyer.get("address_mode") or ("existing" if buyer.get("address_id") else "manual")
    old_lines = row["lines"]
    if len(body["positions"]) < len(old_lines):
        raise ValueError("existing positions may only be removed in SimpleOffice")
    form = MultiDict(body["header"])
    form.update({
        "draft_updated_at": row["updated_at"], "address_mode": mode, "address": buyer.get("address_id", ""),
        "billing_street": buyer.get("street", ""), "billing_postal": buyer.get("postal", ""),
        "billing_city": buyer.get("city", ""), "billing_country": buyer.get("country", ""),
        "billing_free_text": buyer.get("free_text", ""), "recipient_type": buyer.get("recipient_type", ""),
        "recipient_company": buyer.get("company", ""), "recipient_contact": buyer.get("contact_name", ""),
        "buyer_ea_id": electronic.get("id", ""), "buyer_ea_scheme": electronic.get("scheme", ""),
        "template_id": row.get("template_id", ""), "bank_account_id": row["seller"].get("bank_account_id", ""),
        "ledger_account": row.get("ledger_account", ""), "task_id": row.get("task_id", ""),
        "reference_invoice_id": row.get("reference_invoice_id", ""),
    })
    for index, proposed in enumerate(body["positions"]):
        old = old_lines[index] if index < len(old_lines) else {}
        for key in LINE:
            form.add("line_" + ("net_price" if key == "net_unit_price" else key), proposed[key])
        for key, value in {
            "object_id": old.get("object_id", ""), "project_id": old.get("project_id", ""),
            "existing_id": str(old.get("line_id", "")) if old.get("object_id") else "",
            "source_type": old.get("project_source_type") or old.get("source_type", ""),
            "source_id": old.get("project_source_id") or old.get("source_id", ""),
        }.items():
            form.add("line_" + key, value)
    return form


def reviewed_digest(row: dict) -> str:
    """Exclude regenerated timestamps, not material content or protected links."""
    return snapshot_digest({key: value for key, value in row.items() if key not in {"updated_at", "history"}})


@dataclass(frozen=True)
class DraftExchangeGuard:
    base_digest: str
    candidate_digest: str

    def matches_base(self, row: dict) -> bool:
        return snapshot_digest(row) == self.base_digest

    def require_review(self, root: Path, row: dict, actor: str) -> None:
        """Recheck the preview and live source eligibility under the draft lock."""
        from .business_document_generation import _validate_project_sources

        if reviewed_digest(row) != self.candidate_digest:
            raise Conflict(description="The reviewed invoice values changed. Preview the import again.")
        try:
            _validate_project_sources(root, row, actor)
        except ValueError as exc:
            en = has_request_context() and g.get("language") == "en"
            raise Conflict(description=(
                "A linked project item or billable appointment has changed. Check the draft in the invoice editor."
                if en else "Eine verknüpfte Projektleistung oder ein Abrechnungstermin hat sich geändert. "
                           "Bitte die Position im Rechnungseditor prüfen."
            )) from exc


def preview_exchange(root: Path, row: dict, payload: dict, actor: str) -> tuple[MultiDict, dict]:
    from .business_documents import _invoice_row_from_form
    from .business_document_generation import _validate_project_sources

    form = exchange_form(row, payload)
    candidate = {**row, **_invoice_row_from_form(root, row["contact_id"], form, actor, row)}
    candidate.pop("draft_review", None)
    _validate_project_sources(root, candidate, actor)
    if any(candidate[key] != row.get(key) for key in ("buyer", "seller", "template_id")):
        raise ValueError("invoice address, issuer or template changed; review in the normal editor")
    return form, candidate
