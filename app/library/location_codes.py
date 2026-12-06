"""Location code registry rules for the existing LibraryStore write transaction."""

from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from enum import Enum, auto

CODE_RE = re.compile(r"[A-Z0-9][A-Z0-9._:/-]{1,79}")
OPERATIONS = frozenset({"create", "add", "transfer", "deactivate", "reactivate"})


def normalize_code(value: str) -> str:
    raw = str(value or "").strip()
    code = raw.upper()
    if not raw.isascii() or not CODE_RE.fullmatch(code):
        raise ValueError("Standortcode hat ein ungültiges Format")
    return code


def _registry(state):
    result = state.get("location_codes", {})
    if not isinstance(result, dict):
        raise ValueError("Standortcode-Register ist ungültig")
    return result


def code_record(state, code):
    registry = _registry(state)
    if code in registry:
        record = registry[code]
        if not isinstance(record, dict) or not isinstance(record.get("links"), dict) or not isinstance(record.get("history"), list):
            raise ValueError("Standortcode-Eintrag ist ungültig")
        return deepcopy(record)

    links, history = {}, []
    for row in state.get("locations", []):
        if not isinstance(row, dict) or str(row.get("code", "")).upper() != code or not row.get("location_id"):
            continue
        target = str(row["location_id"])
        links[target] = True
        history.append({"action": "legacy", "location_id": target, "active": True,
                        "actor": str(row.get("created_by", "")), "at": str(row.get("created_at", ""))})
    return {"links": links, "history": history} if links else None


def register_primary_code(state, row):
    """Retain the reservation even if the primary location is later retired."""
    code = normalize_code(row["code"])
    if code_record(state, code) is not None:
        raise ValueError("Dieser Standortcode ist bereits vergeben oder reserviert")
    location_id = row["location_id"]
    state.setdefault("location_codes", {})[code] = {
        "links": {location_id: True},
        "history": [{"action": "create-location", "location_id": location_id, "active": True,
                     "actor": row["created_by"], "at": row["created_at"]}],
    }


def resolve_code(state, value):
    try:
        code = normalize_code(value)
    except ValueError:
        return {"status": "unknown", "code": "", "active": [], "inactive": []}
    record = code_record(state, code)
    if record is None:
        return {"status": "unknown", "code": code, "active": [], "inactive": []}
    known_locations = {str(r["location_id"]) for r in state["locations"] if isinstance(r, dict) and r.get("location_id")}
    active = sorted(key for key, enabled in record["links"].items() if enabled is True and key in known_locations)
    inactive = sorted(set(record["links"]) - set(active))
    return {"status": "shared" if len(active) > 1 else "single" if active else "inactive",
            "code": code, "active": active, "inactive": inactive}


class LocationLabelReason(Enum):
    INACTIVE_CODE = auto()
    SELECT_CODE = auto()
    NO_PRINTABLE_CODE = auto()
    LOCATION_CHANGED = auto()


class LocationLabelUnavailable(ValueError):
    """The location cannot print a uniquely scannable current label."""

    def __init__(self, reason: LocationLabelReason):
        super().__init__(reason.name)
        self.reason = reason


def location_label_conflict_message(reason: LocationLabelReason) -> str:
    """Map known failures to fixed, actionable public text."""
    if reason is LocationLabelReason.INACTIVE_CODE:
        return "Der gewählte Code ist hier nicht mehr eindeutig aktiv. Bitte neu auswählen."
    if reason is LocationLabelReason.SELECT_CODE:
        return "Bitte einen eindeutigen Code für diesen Standort auswählen."
    if reason is LocationLabelReason.LOCATION_CHANGED:
        return "Der Standort hat sich geändert. Bitte das neue Etikett erneut prüfen."
    return "Dieser Standort hat keinen eindeutig aktiven Code für ein neues Etikett."


def printable_codes(locations, codes):
    """Index codes by the sole location they currently resolve to."""
    labels = {}
    for code, record in codes.items():
        try:
            if normalize_code(code) != code:
                continue
        except ValueError:
            continue
        active = [key for key, enabled in record["links"].items() if enabled is True and key in locations]
        if len(active) == 1:
            labels.setdefault(active[0], []).append(code)
    return {key: tuple(sorted(values)) for key, values in labels.items()}


def label_code_for(choices, requested=None):
    if requested is not None:
        code = normalize_code(requested)
        if code not in choices:
            raise LocationLabelUnavailable(LocationLabelReason.INACTIVE_CODE)
        return code
    if len(choices) == 1:
        return choices[0]
    if choices:
        raise LocationLabelUnavailable(LocationLabelReason.SELECT_CODE)
    raise LocationLabelUnavailable(LocationLabelReason.NO_PRINTABLE_CODE)


def plan_change(state, value, action, target, *, source="", actor):
    """Describe exactly one operation; no writes or implicit reactivation."""
    code = normalize_code(value)
    if action not in OPERATIONS or not str(actor).strip():
        raise ValueError("Ungültige Standortcode-Aktion")
    known_ids = {row["location_id"] for row in state["locations"] if isinstance(row, dict) and row.get("location_id")}
    if target not in known_ids or (action == "transfer" and source not in known_ids):
        raise ValueError("Unbekannter Ziel- oder Quellstandort")
    if (source and action != "transfer") or (action == "transfer" and source == target):
        raise ValueError("Ungültige Quelle")
    current = code_record(state, code)
    record = current or {"links": {}, "history": []}
    links = record["links"]
    active_count = len(resolve_code(state, code)["active"])
    if action == "create":
        legal = current is None
    elif action == "add":
        legal = target not in links and active_count > 0
    elif action == "deactivate":
        legal = links.get(target) is True
    elif action == "reactivate":
        legal = links.get(target) is False
    else:
        legal = links.get(source) is True and target not in links
    if not legal:
        raise ValueError("Code ist reserviert oder die verlangte Zuordnung ist in diesem Zustand nicht möglich")
    snapshot = json.dumps([code, action, source, target, str(actor), current], sort_keys=True, ensure_ascii=False)
    return {
        "code": code, "action": action, "source": source, "target": target,
        "revision": hashlib.sha256(snapshot.encode("utf-8")).hexdigest(),
        "before": resolve_code(state, code),
    }


def apply_change(state, value, action, target, *, source="", actor, expected, at):
    """Commit only against the reviewed state; caller holds LibraryStore's lock."""
    plan = plan_change(state, value, action, target, source=source, actor=actor)
    if plan["revision"] != expected:
        raise ValueError("Standortcode wurde inzwischen geändert; bitte erneut prüfen")
    code = plan["code"]
    record = code_record(state, code) or {"links": {}, "history": []}
    changes = [(target, action != "deactivate")]
    if action == "transfer":
        changes.insert(0, (source, False))
    for location_id, active in changes:
        record["links"][location_id] = active
        record["history"].append({"action": action, "location_id": location_id, "active": active,
                                  "actor": str(actor), "at": str(at)})
    state.setdefault("location_codes", {})[code] = record
    return resolve_code(state, code)
