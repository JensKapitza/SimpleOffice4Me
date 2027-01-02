"""Read-only, bounded inventory projection; not a native Fakturama DB reader."""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from .fakturama_preview import MAX_FILE_BYTES, PreviewError

PROFILE = "simpleoffice-fakturama-inventory"
SOURCE_VERSION = "2.2.0"
VERSION = "1"
MAX_RECORDS = 1000
MAX_FIELDS = 100
MAX_TEXT = 4096
MAX_DEPTH = 8
NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
AMOUNT = re.compile(r"-?[0-9]{1,12}(?:[.,][0-9]{1,4})?")
CONTROL_AMOUNT = re.compile(r"-?[0-9]{1,15}(?:[.,][0-9]{1,4})?")
STATUSES = frozenset("draft open processing sent finalized unpaid partial paid overdue cancelled corrected written_off".split())
KINDS = frozenset("offer order order_confirmation delivery_note invoice correction reminder proforma letter".split())
# Projection fields are deliberately separate from native table names.
# Recognition is a source inventory mapping, not proof of target-model support.
COMMON = "source_id name deleted date_added modified modified_by valid_from valid_to version"
SCHEMAS = {
    "contacts": ("source_id", "customer_number supplier_number category roles salutation title first_name last_name company name_addon alias birthday discount payment_id reliability net_gross vat_id vat_id_valid tax_number website webshop_username gln mandate_reference bank_account register_number note"),
    "addresses": ("source_id contact_id", "street postal_code city city_addon country address_type address_addon consultant email phone additional_phone fax mobile"),
    "products": ("source_id", "description note category item_number supplier_item_number gtin unit selling_unit net_price gross_price price1 price2 price3 price4 price5 block_prices quantity weight cost_price allowance vat_id attributes cdf01 cdf02 cdf03 image_file_id active webshop_id"),
    "taxes": ("source_id", "tax_value category code description sales_equalization_tax standard"),
    "payments": ("source_id", "category account description discount_days discount_value net_days paid_text unpaid_text deposit_text code standard"),
    "shipping": ("source_id", "category description shipping_value shipping_vat_id auto_vat code standard net_gross"),
    "documents": ("source_id kind number document_date currency total_value status", "net_gross order_date service_date service_from service_to due_days customer_ref consultant vat_mode items_rebate shipping_id shipping_value shipping_auto_vat payment_id deposit paid_value paid pay_date message message2 message3 additional_info printed source_document_id invoice_reference_id template_id odt_file_id pdf_file_id xml_file_id reminder_level reminder_fee transaction_id webshop_id webshop_date"),
    "receivers": ("source_id document_id role name", "origin_contact_id origin_address_id company title first_name last_name customer_number alias consultant street city_addon city postal_code country manual_address email phone mobile fax supplier_number gln mandate_reference vat_id description name_addon"),
    "positions": ("source_id document_id position_number", "product_id item_number name description quantity origin_quantity unit net_price gross_price price item_rebate vat_id vat_rate no_vat net_total gross_total optional weight gtin supplier_item_number item_type service_from service_to"),
    "vouchers": ("source_id voucher_type number voucher_date currency total_value", "document_number account paid_value discounted do_not_book original_file_id"),
    "voucher_positions": ("source_id voucher_id position_number", "account_type vat_id price item_voucher_type"),
    "templates": ("source_id", "kind file_id description"),
    "files": ("source_id kind availability", "relative_name sha256"),
    "settings": ("source_id key", "value"),
    "number_ranges": ("source_id kind", "format next_value scope"),
    "text_blocks": ("source_id", "category description text"),
}

SETTING_REFERENCES = {
    "default_vat_id": "taxes",
    "default_payment_id": "payments",
    "default_shipping_id": "shipping",
}
REFERENCES = {
    "addresses": {"contact_id": "contacts"},
    "contacts": {"payment_id": "payments"},
    "products": {"vat_id": "taxes", "image_file_id": "files"},
    "shipping": {"shipping_vat_id": "taxes"},
    "documents": {"payment_id": "payments", "shipping_id": "shipping", "source_document_id": "documents", "invoice_reference_id": "documents", "template_id": "templates", "odt_file_id": "files", "pdf_file_id": "files", "xml_file_id": "files"},
    "receivers": {"document_id": "documents", "origin_contact_id": "contacts", "origin_address_id": "addresses"},
    "positions": {"document_id": "documents", "product_id": "products", "vat_id": "taxes"},
    "vouchers": {"original_file_id": "files"},
    "voucher_positions": {"voucher_id": "vouchers", "vat_id": "taxes"},
    "templates": {"file_id": "files"},
}
MONEY = frozenset("total_value paid_value deposit net_price gross_price price price1 price2 price3 price4 price5 cost_price shipping_value tax_value discount_value quantity origin_quantity item_rebate items_rebate vat_rate net_total gross_total reminder_fee allowance".split())
DATES = frozenset("document_date voucher_date order_date service_date service_from service_to pay_date birthday webshop_date".split())
KINDS_WITH_RECEIVER = KINDS - {"letter"}
# Settings containing credentials must NOT be projected, even as strings.
SETTING_KEYS = frozenset("seller_name seller_owner seller_street seller_postal seller_city seller_country seller_phone seller_mobile seller_fax seller_email seller_website seller_vat_id seller_tax_number seller_tax_office seller_bank seller_iban seller_bic creditor_id locale currency decimals backup_count address_template greeting_template name_format default_vat_id default_payment_id default_shipping_id document_options mail_enabled webshop_enabled einvoice_enabled output_options".split())


@dataclass
class ManifestRow:
    section: str
    index: int
    values: dict[str, str | None]
    unknown: list[str]
    missing: list[str]
    invalid: list[str]
    conflicts: list[str]

    @property
    def status(self) -> str:
        if self.invalid or self.conflicts:
            return "rejected"
        if self.unknown or self.missing:
            return "unmapped"
        return "recognized"


@dataclass
class ManifestPreview:
    sections: dict[str, list[ManifestRow]]
    missing_sections: list[str]
    unknown_sections: list[str]
    controls: list[str]
    counts: dict[str, int]
    groups: list[dict[str, Any]]
    totals: list[dict[str, Any]]
    excluded_documents: int

    @property
    def blocked(self) -> bool:
        return bool(self.missing_sections or self.unknown_sections or self.controls or
                    self.counts.get("unmapped") or self.counts.get("rejected"))


def example_manifest() -> str:
    return json.dumps({
        "profile": PROFILE, "version": VERSION, "source_version": SOURCE_VERSION,
        "sections": {key: [] for key in SCHEMAS},
        "source_counts": {key: 0 for key in SCHEMAS}, "source_totals": [],
    }, ensure_ascii=False, indent=2) + "\n"


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise PreviewError("manifest_duplicate_key")
        if not NAME.fullmatch(key):
            raise PreviewError("manifest_structure")
        result[key] = value
    return result


def _reject_number(_):
    raise PreviewError("manifest_number")


def _int(value: str) -> int:
    if len(value) > 10:
        raise PreviewError("manifest_number")
    return int(value)


def _depth(value: Any, depth: int = 0) -> None:
    if depth > MAX_DEPTH:
        raise PreviewError("manifest_structure")
    if isinstance(value, dict):
        for item in value.values():
            _depth(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _depth(item, depth + 1)


def _safe_text(value: Any) -> bool:
    return isinstance(value, str) and len(value) <= MAX_TEXT and all(
        char.isprintable() or char in "\n\r\t" for char in value
    )


def _identifier(value: Any) -> bool:
    return _safe_text(value) and 0 < len(value) <= 200 and value == value.strip() and value.isprintable()


def _decimal(value: Any, *, aggregate: bool = False) -> Decimal | None:
    pattern = CONTROL_AMOUNT if aggregate else AMOUNT
    return Decimal(value.replace(",", ".")) if isinstance(value, str) and pattern.fullmatch(value) else None


def _date(value: str) -> bool:
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _safe_file_name(value: str) -> bool:
    # Metadata only: never resolve the name against a host filesystem.
    return bool(value and not any(c in value for c in "\\:\x00\r\n\t") and
                all(part not in ("", ".", "..") for part in value.split("/")))


def _read_row(section: str, index: int, data: Any) -> ManifestRow:
    row = ManifestRow(section, index, {}, [], [], [], [])
    if not isinstance(data, dict) or len(data) > MAX_FIELDS:
        row.invalid.append("record")
        return row
    required, optional = SCHEMAS[section]
    fields = set((COMMON + " " + required + " " + optional).split())
    refs = REFERENCES.get(section, {})
    for key, value in data.items():
        if key not in fields:
            row.unknown.append(key)
            continue
        if value is not None and not _safe_text(value):
            row.invalid.append(key)
            continue
        row.values[key] = value
        if value in ("", None):
            continue
        if (key == "source_id" or key in refs) and not _identifier(value):
            row.invalid.append(key)
        elif key in MONEY and _decimal(value) is None:
            row.invalid.append(key)
        elif key in DATES and not _date(value):
            row.invalid.append(key)
        elif key in ("currency", "country") and not re.fullmatch(r"[A-Z]{3}" if key == "currency" else r"[A-Z]{2}", value):
            row.invalid.append(key)
    row.missing.extend(key for key in required.split() if row.values.get(key) in ("", None))
    v = row.values
    if section == "documents":
        if v.get("kind") not in KINDS:
            row.invalid.append("kind")
        if v.get("status") not in STATUSES:
            row.invalid.append("status")
        for field in ("source_document_id", "invoice_reference_id"):
            if v.get(field) and v.get(field) == v.get("source_id"):
                row.conflicts.append(field)
    if section == "vouchers" and v.get("voucher_type") not in {"income", "expense"}:
        row.invalid.append("voucher_type")
    if section == "files":
        if v.get("availability") != "declared_present":
            row.conflicts.append("file_not_declared_present")
        if not _safe_file_name(v.get("relative_name") or ""):
            row.invalid.append("relative_name")
        if not re.fullmatch(r"[0-9a-f]{64}", v.get("sha256") or ""):
            row.invalid.append("sha256")
    if section == "settings" and v.get("key") not in SETTING_KEYS:
        row.unknown.append("setting_key")
        row.values.pop("value", None)
    return row


def _check_links(sections: dict[str, list[ManifestRow]]) -> None:
    by_id: dict[tuple[str, str], list[ManifestRow]] = {}
    all_rows = [row for rows in sections.values() for row in rows]
    for row in all_rows:
        source_id = row.values.get("source_id")
        if _identifier(source_id):
            by_id.setdefault((row.section, source_id), []).append(row)
    for rows in by_id.values():
        if len(rows) > 1:
            for row in rows:
                row.conflicts.append("duplicate_source_id")
    reverse: dict[int, list[tuple[ManifestRow, str]]] = {}
    for row in all_rows:
        refs = REFERENCES.get(row.section, {})
        if row.section == "settings" and row.values.get("key") in SETTING_REFERENCES:
            refs = {"value": SETTING_REFERENCES[row.values["key"]]}
        for field, target in refs.items():
            value = row.values.get(field)
            if value:
                matches = by_id.get((target, value), [])
                if len(matches) != 1:
                    row.conflicts.append(field)
                else:
                    reverse.setdefault(id(matches[0]), []).append((row, field))
    for section, parent in (("positions", "document_id"), ("voucher_positions", "voucher_id")):
        rows = sections.get(section, [])
        positions = Counter((row.values.get(parent), row.values.get("position_number")) for row in rows)
        for row in rows:
            key = (row.values.get(parent), row.values.get("position_number"))
            if all(key) and positions[key] > 1:
                row.conflicts.append("duplicate_position_number")
    for row in sections.get("receivers", []):
        if row.values.get("role") not in {"billing", "shipping", "other"}:
            row.invalid.append("role")
    _propagate_conflicts(all_rows, reverse)
    receivers = Counter(row.values.get("document_id") for row in sections.get("receivers", [])
                        if row.status == "recognized" and row.values.get("role") == "billing")
    for row in sections.get("documents", []):
        if row.values.get("kind") in KINDS_WITH_RECEIVER and receivers[row.values.get("source_id")] != 1:
            row.conflicts.append("billing_receiver")
    _propagate_conflicts(all_rows, reverse)


def _propagate_conflicts(rows: list[ManifestRow], reverse: dict[int, list[tuple[ManifestRow, str]]]) -> None:
    """Propagate invalid target records along the explicit reference graph once."""
    queue = [row for row in rows if row.status != "recognized"]
    seen = {id(row) for row in queue}
    for target in queue:
        for row, field in reverse.get(id(target), []):
            if field not in row.conflicts:
                row.conflicts.append(field)
            if id(row) not in seen:
                seen.add(id(row))
                queue.append(row)


def _summaries(rows: list[ManifestRow]) -> tuple[list[dict], list[dict], int]:
    groups: dict[tuple, dict] = {}
    totals: dict[str, dict] = {}
    excluded = 0
    for row in rows:
        v = row.values
        total = _decimal(v.get("total_value"))
        paid = _decimal(v.get("paid_value"))
        if row.status != "recognized" or total is None:
            excluded += 1
            continue
        currency = v["currency"]
        key = (v["kind"], v["document_date"][:4], v["status"], currency)
        for group in (groups.setdefault(key, dict(zip(("kind", "year", "status", "currency"), key))),
                      totals.setdefault(currency, {"currency": currency})):
            group["count"] = group.get("count", 0) + 1
            group["total_value"] = group.get("total_value", Decimal(0)) + total
            group["paid_count"] = group.get("paid_count", 0) + (paid is not None)
            group["paid_value"] = group.get("paid_value", Decimal(0)) + (paid if paid is not None else Decimal(0))
    return list(groups.values()), list(totals.values()), excluded


def _control_errors(declared_counts: Any, declared_totals: Any, sections: dict, totals: list[dict]) -> list[str]:
    errors = []
    if not isinstance(declared_counts, dict) or set(declared_counts) != set(SCHEMAS):
        errors.append("source_counts")
    else:
        for section in SCHEMAS:
            number = declared_counts[section]
            if type(number) is not int or number < 0 or section not in sections or number != len(sections[section]):
                errors.append("count:" + section)
    if not isinstance(declared_totals, list) or len(declared_totals) > MAX_RECORDS:
        return errors + ["source_totals"]
    actual = {item["currency"]: item for item in totals}
    seen = set()
    for entry in declared_totals:
        if not isinstance(entry, dict) or set(entry) != {"currency", "count", "total_value", "paid_count", "paid_value"}:
            errors.append("source_totals")
            continue
        currency = entry["currency"]
        if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
            errors.append("source_totals")
            continue
        if currency in seen or currency not in actual:
            errors.append("totals:" + currency)
        else:
            expected = actual[currency]
            if any(type(entry[k]) is not int or entry[k] != expected[k] for k in ("count", "paid_count")) or any(
                _decimal(entry[k], aggregate=True) != expected[k] for k in ("total_value", "paid_value")
            ):
                errors.append("totals:" + currency)
        seen.add(currency)
    errors.extend("totals:" + currency for currency in actual.keys() - seen)
    return sorted(set(errors))


def preview_manifest(payload: bytes) -> ManifestPreview:
    if len(payload) > MAX_FILE_BYTES:
        raise PreviewError("file_size")
    try:
        decoded = payload.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise PreviewError("encoding") from exc
    try:
        data = json.loads(decoded, object_pairs_hook=_pairs, parse_float=_reject_number,
                          parse_constant=_reject_number, parse_int=_int)
        _depth(data)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise PreviewError("manifest_structure") from exc
    if not isinstance(data, dict) or set(data) != {"profile", "version", "source_version", "sections", "source_counts", "source_totals"}:
        raise PreviewError("manifest_structure")
    if (data["profile"], data["version"], data["source_version"]) != (PROFILE, VERSION, SOURCE_VERSION):
        raise PreviewError("manifest_profile")
    raw = data["sections"]
    if not isinstance(raw, dict):
        raise PreviewError("manifest_structure")
    if any(not isinstance(rows, list) for rows in raw.values()):
        raise PreviewError("manifest_structure")
    if sum(map(len, raw.values())) > MAX_RECORDS:
        raise PreviewError("manifest_limit")
    sections = {key: [_read_row(key, i, row) for i, row in enumerate(raw[key], 1)]
                for key in SCHEMAS if key in raw}
    _check_links(sections)
    groups, totals, excluded = _summaries(sections.get("documents", []))
    controls = _control_errors(data["source_counts"], data["source_totals"], sections, totals)
    return ManifestPreview(sections, sorted(set(SCHEMAS) - raw.keys()), sorted(raw.keys() - SCHEMAS),
                           controls, dict(Counter(row.status for rows in sections.values() for row in rows)),
                           groups, totals, excluded)
