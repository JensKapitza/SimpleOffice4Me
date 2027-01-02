"""Private commercial contact metadata and conservative merge protection."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

CRM_FILE = "contact-crm.json"
CRM_LOCK_FILE = ".contact-crm-write.lock"
COMMERCIAL_FIELDS = {
    "salutation": 120,
    "name_addon": 120,
    "register_number": 120,
    "creditworthiness": 240,
    "price_basis": 5,
    "gln": 64,
    "webshop_username": 120,
}
PRICE_BASES = frozenset({"", "net", "gross"})


def commercial_fields(values: Mapping[str, Any], old: Mapping[str, Any]) -> dict[str, str]:
    """Absent fields preserve the previous value; explicit blank clears it."""
    result = {}
    for key, limit in COMMERCIAL_FIELDS.items():
        if key not in values:
            if key in old:
                result[key] = old[key]
            continue
        value = values[key]
        if not isinstance(value, str) or len(value) > limit or any(
            not char.isprintable() for char in value
        ):
            raise ValueError(f"Invalid commercial field: {key}")
        value = value.strip()
        if key == "price_basis" and value not in PRICE_BASES:
            raise ValueError("Invalid commercial field: price_basis")
        result[key] = value
    return result


def commercial_form_values(form: Mapping[str, Any]) -> dict[str, Any]:
    """Only explicit, allowlisted form inputs may update private metadata."""
    return {key: form[key] for key in COMMERCIAL_FIELDS if key in form}


def without_commercial_values(record: Mapping[str, Any]) -> dict[str, Any]:
    """Keep these values out of the general contact revision event."""
    return {key: value for key, value in record.items() if key not in COMMERCIAL_FIELDS}


def _has_commercial_values(record: Mapping[str, Any]) -> bool:
    return any(record.get(key) not in ("", None) for key in COMMERCIAL_FIELDS)


def decode_crm_json(raw: str) -> Any:
    """Reject ambiguous JSON rather than silently discarding earlier values."""
    def unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate CRM JSON field")
            result[key] = value
        return result

    return json.loads(raw, object_pairs_hook=unique_keys)


def _records(control: Path) -> dict[str, Any]:
    """Called under the CRM lock; fail closed if the sidecar is unreadable."""
    try:
        data = decode_crm_json((control / CRM_FILE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError("CRM data must be readable before merging contacts") from exc
    if not isinstance(data, dict) or not isinstance(data.get("records"), dict):
        raise ValueError("CRM data must be readable before merging contacts")
    return data["records"]


def guard_commercial_merge(
    control: Path, target: Mapping[str, Any], sources: Sequence[Mapping[str, Any]],
) -> None:
    """Refuse orphaned metadata or newly granted access; do not silently merge it.

    Caller holds CRM and contact write locks in that order. Explicit
    commercial conflict resolution is a separate workflow.
    """
    records = _records(control)

    def private_record(contact: Mapping[str, Any]) -> Mapping[str, Any]:
        record = records.get(str(contact.get("contact_id", "")), {})
        if not isinstance(record, dict):
            raise ValueError("CRM data must be readable before merging contacts")
        return record

    if any(_has_commercial_values(private_record(source)) for source in sources):
        raise ValueError("Kaufmännische Zusatzdaten des Quellkontakts zuerst separat abgleichen.")
    if _has_commercial_values(private_record(target)):
        managers = {str(value) for value in target.get("managers", [])}
        if target.get("owner"):
            managers.add(str(target["owner"]))
        for source in sources:
            added = {str(value) for value in source.get("managers", [])} - managers
            if added:
                raise ValueError("Kontaktzusammenführung würde den Zugriff auf kaufmännische Zusatzdaten erweitern.")
