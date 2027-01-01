"""Build invoice lines from editable fields and authoritative catalog snapshots."""
from pathlib import Path
from typing import Any

from .einvoice_snapshot import VAT_CATEGORIES
from .invoice_line_amounts import calculate_line_amounts, format_line_discount
from .invoice_units import INVOICE_UNITS
from .object_store import ObjectStore

LINE_FIELDS = (
    "object_id", "existing_id", "description", "quantity", "net_price", "vat_rate",
    "category", "unit", "project_id", "source_type", "source_id", "discount_percent",
    "vat_category", "exemption_reason",
)


def _catalog_defaults(store, object_id, existing, index):
    if existing is not None:
        # Keep original master-data snapshot; the editor can change invoice fields.
        return {key: existing.get(key, "") for key in
                ("object_id", "object_display_id", "object_name", "category", "price_group")}, {
            "description": existing["description"], "unit": existing.get("unit", "C62"),
            "net_price": existing["net_unit_price"], "vat_rate": existing["vat_rate"],
        }
    try:
        obj = store.object(object_id)
    except ValueError as exc:
        raise ValueError(f"invoice line {index}: unknown catalog object") from exc
    effective = obj["invoice_effective"]
    if effective.get("invalid"):
        raise ValueError(f"invoice line {index}: invalid catalog price")
    if obj.get("status") != "active" or not effective.get("use_in_invoice"):
        raise ValueError(f"invoice line {index}: object is inactive or not enabled for invoices")
    return {
        "object_id": obj["object_id"], "object_display_id": obj["display_id"],
        "object_name": obj["name"], "category": effective.get("category", ""),
        "price_group": effective.get("price_group", ""),
    }, {**effective, "description": effective.get("description") or obj["name"]}


def build_invoice_lines(root: Path, form, existing: dict | None = None) -> list[dict[str, Any]]:
    store = ObjectStore(root)
    columns = {key: form.getlist("line_" + key) for key in LINE_FIELDS}
    count = max(map(len, columns.values()), default=0)
    saved = {str(line["line_id"]): line for line in (existing or {}).get("lines", [])
             if line.get("object_id") and "line_id" in line}
    used = set()
    lines = []
    for offset in range(count):
        index = offset + 1
        data = {key: str(values[offset]) if offset < len(values) else ""
                for key, values in columns.items()}
        object_id, existing_id = data["object_id"].strip(), data["existing_id"].strip()
        previous = saved.get(existing_id) if existing_id else None
        if existing_id:
            # One saved row may be reused once, regardless of editor ordering.
            if previous is None or existing_id in used or previous["object_id"] != object_id:
                raise ValueError(f"invoice line {index}: invalid saved catalog position")
            used.add(existing_id)
        description = data["description"].replace("\r\n", "\n").replace("\r", "\n").strip()
        category = data["category"].strip()
        snapshot: dict[str, Any] = {"category": category}
        defaults = {}
        if object_id:
            catalog, defaults = _catalog_defaults(store, object_id, previous, index)
            snapshot.update(catalog)
            if category or previous is not None:
                snapshot["category"] = category
        if not object_id and not description:
            raise ValueError(f"invoice line {index}: description is required")
        unit = (data["unit"].strip().upper() or defaults.get("unit") or "C62")
        if unit not in INVOICE_UNITS:
            raise ValueError(f"invoice line {index}: invalid unit")
        project_id = data["project_id"].strip()
        source_type, source_id = data["source_type"].strip(), data["source_id"].strip()
        if project_id:
            if not all((source_type, source_id)) or source_type not in {"time_group", "time_entry"}:
                raise ValueError(f"invoice line {index}: invalid project billing source")
            snapshot.update({"project_id": project_id, "project_source_type": source_type, "project_source_id": source_id})
        elif source_type or source_id:
            if source_type != "calendar_event" or not source_id:
                raise ValueError(f"invoice line {index}: invalid appointment billing source")
            snapshot.update({"source_type": "calendar_event", "source_id": source_id})
        quantity, net, vat, discount, net_total, tax_total, gross = calculate_line_amounts(
            data["quantity"] if offset < len(columns["quantity"]) else "1",
            data["net_price"] or defaults.get("net_price") or "0",
            data["vat_rate"] or defaults.get("vat_rate") or "0",
            data["discount_percent"], index,
        )
        vat_category, exemption = data["vat_category"].strip().upper(), data["exemption_reason"].strip()
        if vat_category and vat_category not in VAT_CATEGORIES:
            raise ValueError(f"invoice line {index}: invalid VAT category")
        if len(exemption) > 500:
            raise ValueError(f"invoice line {index}: exemption reason is too long")
        lines.append({
            "line_id": index, **snapshot, "description": description or defaults.get("description") or "Position",
            "quantity": format(quantity, "f"), "unit": unit, "net_unit_price": f"{net:.2f}",
            "discount_percent": format_line_discount(discount), "vat_rate": format(vat, "f"),
            "vat_category": vat_category, "exemption_reason": exemption,
            "net_total": f"{net_total:.2f}", "tax_total": f"{tax_total:.2f}", "gross_total": f"{gross:.2f}",
        })
    if not lines:
        raise ValueError("at least one invoice line is required")
    return lines


def saved_catalog_rows(root: Path, draft: dict | None) -> list[dict]:
    """Annotate a view copy, without replacing saved invoice data."""
    store = ObjectStore(root)
    rows = []
    for line in (draft or {}).get("lines", []):
        row = dict(line)
        if line.get("object_id"):
            row["existing_id"] = str(line.get("line_id", ""))
            try:
                obj = store.object(line["object_id"])
                row["catalog_inactive"] = obj.get("status") != "active" or not obj["invoice_effective"].get("use_in_invoice")
            except ValueError:
                row["catalog_inactive"] = True
        rows.append(row)
    return rows
