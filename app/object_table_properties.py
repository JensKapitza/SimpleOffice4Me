"""Opt-in projections of existing inventory properties; never write to ObjectStore."""
from collections.abc import Mapping
from datetime import date
from decimal import Decimal
import re

FIELD_LIMIT = 80
FIELD_COLUMN = "custom_property"
FORMATS = ("text", "number", "date")
NUMBER = re.compile(r"[+-]?[0-9]{1,24}(?:[.,][0-9]{1,12})?\Z")
ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")


def _field_text(row, name):
    fields = row.get("fields")
    if not isinstance(fields, Mapping):
        return ""
    value = fields.get(name)
    return value.strip()[:200] if isinstance(value, str) else ""


def property_value(text, kind):
    """Compare by type, preserving the original written representation for display."""
    if not text:
        return None
    if kind == "number":
        return Decimal(text.replace(",", ".")) if NUMBER.fullmatch(text) else None
    if kind == "date":
        if ISO_DATE.fullmatch(text):
            try:
                return date.fromisoformat(text)
            except ValueError:
                pass
        return None
    return text.casefold()


def property_context(rows, args, *, selected_type=""):
    preferred = args.get("property", "")
    if not 0 < len(preferred) <= FIELD_LIMIT:
        preferred = ""
    matching = (row for row in rows if not selected_type or str(row.get("type", "")).strip().casefold() == selected_type.casefold())
    names = set()
    for row in matching:
        existing = row.get("fields")
        if not isinstance(existing, Mapping):
            continue
        for name in existing:
            if isinstance(name, str) and 0 < len(name) <= FIELD_LIMIT and name.isprintable():
                names.add(name)
        # Deterministic bounding even if an unusual inventory has many properties.
        if len(names) > FIELD_LIMIT:
            names = set(sorted(names, key=lambda name: (name.casefold(), name))[:FIELD_LIMIT])
    field = preferred if preferred in names else ""
    kind = args.get("property_kind", "text")
    if kind not in FORMATS:
        kind = "text"
    target = args.get("property_match", "").strip()[:120] if field else ""
    key = property_value(target, kind)
    return {
        "options": sorted(names, key=lambda name: (name.casefold(), name)),
        "field": field, "kind": kind, "target": target, "target_key": key,
        "invalid": bool(field and target and key is None),
    }


def apply_property(rows, config, *, sort, descending):
    field, kind, target, match = (config[key] for key in ("field", "kind", "target", "target_key"))
    if not field:
        return rows
    if config["invalid"]:
        return []
    valid, other, display = [], [], []
    for row in rows:
        original = _field_text(row, field)
        key = property_value(original, kind)
        if target and key != match:
            continue
        display_row = {**row, FIELD_COLUMN: original}
        display.append(display_row)
        if key is None:
            other.append(display_row)
        else:
            valid.append((key, display_row))
    if not sort:
        return display
    valid.sort(key=lambda entry: entry[0], reverse=descending)
    return [row for _, row in valid] + other
