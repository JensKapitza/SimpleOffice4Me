"""Opt-in projections of existing inventory properties; never write to ObjectStore."""
from datetime import date
from decimal import Decimal
import re

from .object_store import ObjectStore

FIELD_LIMIT = 80
PROPERTY_MATCH_LIMIT = 200
FIELD_COLUMN = "custom_property"
FORMATS = ("text", "number", "date")
STATES = ("value", "missing", "invalid")
NUMBER = re.compile(r"[+-]?[0-9]{1,24}(?:[.,][0-9]{1,12})?\Z")
ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")


def _field_text(row, name):
    value = ObjectStore.effective_fields(row).get(name)
    return value.strip() if isinstance(value, str) else ""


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
        for name in ObjectStore.effective_fields(row):
            if isinstance(name, str) and 0 < len(name) <= FIELD_LIMIT and name.isprintable():
                names.add(name)
        # Deterministic bounding even if an unusual inventory has many properties.
        if len(names) > FIELD_LIMIT:
            names = set(sorted(names, key=lambda name: (name.casefold(), name))[:FIELD_LIMIT])
    field = preferred if preferred in names else ""
    kind = args.get("property_kind", "text")
    if kind not in FORMATS:
        kind = "text"
    state = args.get("property_state", "value")
    if not field or state not in STATES:
        state = "value"
    raw_target = args.get("property_match", "").strip() if field and state == "value" else ""
    too_long = len(raw_target) > PROPERTY_MATCH_LIMIT
    target = raw_target[:PROPERTY_MATCH_LIMIT]
    key = None if too_long else property_value(target, kind)
    return {
        "options": sorted(names, key=lambda name: (name.casefold(), name)),
        "field": field, "kind": kind, "target": target, "target_key": key, "state": state,
        "invalid": bool(field and target and key is None), "too_long": too_long,
        "match_limit": PROPERTY_MATCH_LIMIT,
    }


def apply_property(rows, config, *, sort, descending):
    field, kind, target, match = (config[key] for key in ("field", "kind", "target", "target_key"))
    if not field:
        return rows
    state = config["state"]
    if config["invalid"] or (state == "invalid" and kind == "text"):
        return []
    valid, other, display = [], [], []
    for row in rows:
        original = _field_text(row, field)
        key = property_value(original, kind)
        if state == "missing" and original:
            continue
        if state == "invalid" and (not original or key is not None):
            continue
        if target and key != match:
            continue
        visible = original if len(original) <= PROPERTY_MATCH_LIMIT else original[:PROPERTY_MATCH_LIMIT] + "…"
        override = row.get("overrides", {}).get(field)
        manual = isinstance(override, dict) and bool(str(override.get("value", "") or "").strip())
        display_row = {**row, FIELD_COLUMN: visible, "table_property_source": "manual" if manual else "stored"}
        display.append(display_row)
        if key is None:
            other.append(display_row)
        else:
            valid.append((key, display_row))
    if not sort:
        return display
    valid.sort(key=lambda entry: entry[0], reverse=descending)
    return [row for _, row in valid] + other
