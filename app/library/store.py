"""Persistent library workflow state.

The library module keeps only library-specific metadata here. Books and other
physical items remain canonical ObjectStore records. Structured shelf
assignments, printer preferences and a short human-readable activity trail live
under .simpleoffice-meta/library.

Library locations are also represented by ObjectStore items. A shelf is a
physical object just like a book, tool or device; the library record only adds
hierarchy, barcode-label and bulk-assignment semantics.
"""
from __future__ import annotations

import json
import uuid
from datetime import date
from pathlib import Path
from typing import Any

from ..document_store import CONTROL_DIR, atomic_json_write, utc_now
from ..file_lock import exclusive_file_lock
from .presence import observe, recent_observations
from .lot_movements import record_canonical_location_change

from .location_codes import (
    apply_change, code_record, label_code_for, normalize_code, plan_change, printable_codes,
    register_primary_code, resolve_code,
)


def default_printer_settings() -> dict[str, Any]:
    return {
        "uri": "",
        "model": "QL-820NWB",
        "label": "62",
        "font_name": "DejaVuSans",
        "font_size": 56,
        "color": "black",
        "align": "center",
        "bold": False,
        "cut": True,
    }


class LibraryStore:
    """Small locked JSON store for shelves, assignments and print preferences."""

    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser().resolve()
        self.directory = self.root / CONTROL_DIR / "library"
        self.state_path = self.directory / "state.json"
        self.lock_path = self.directory / ".library-write.lock"

    def _read(self) -> dict[str, Any]:
        try:
            value = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, json.JSONDecodeError):
            value = {}
        if not isinstance(value, dict):
            value = {}
        value.setdefault("version", 1)
        value.setdefault("next_location", 1)
        value.setdefault("locations", [])
        value.setdefault("assignments", {})
        value.setdefault("printer", default_printer_settings())
        value.setdefault("events", [])
        if not isinstance(value["locations"], list):
            value["locations"] = []
        if not isinstance(value["assignments"], dict):
            value["assignments"] = {}
        if not isinstance(value["printer"], dict):
            value["printer"] = default_printer_settings()
        if "presence" not in value:
            value["presence"] = {}
        if not isinstance(value["events"], list):
            value["events"] = []
        merged = default_printer_settings()
        merged.update(value["printer"])
        value["printer"] = merged
        return value

    def _write(self, state: dict[str, Any]) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        state["version"] = 2
        atomic_json_write(self.state_path, state)

    @staticmethod
    def _event(state: dict[str, Any], kind: str, actor: str, detail: dict[str, Any]) -> None:
        events = state.setdefault("events", [])
        events.append({
            "event_id": str(uuid.uuid4()),
            "kind": str(kind),
            "at": utc_now(),
            "actor": str(actor or ""),
            "detail": detail,
        })
        if len(events) > 500:
            del events[:-500]

    def locations(self) -> list[dict[str, Any]]:
        rows = [dict(row) for row in self._read()["locations"] if isinstance(row, dict)]
        return sorted(rows, key=lambda row: (str(row.get("name", "")).casefold(), str(row.get("code", ""))))

    def location(self, location_id: str) -> dict[str, Any]:
        wanted = str(location_id or "").strip()
        row = next((item for item in self.locations() if str(item.get("location_id", "")) == wanted), None)
        if row is None:
            raise ValueError("Unbekannter Bibliotheksstandort")
        return row

    def find_location(self, value: str) -> dict[str, Any] | None:
        needle = str(value or "").strip().casefold()
        if not needle:
            return None
        state = self._read()
        rows = [row for row in state["locations"] if isinstance(row, dict)]
        direct = next((row for row in rows if str(row.get("location_id", "")).casefold() == needle), None)
        if direct:
            return direct
        resolution = resolve_code(state, value)
        if resolution["status"] == "single":
            return next(row for row in rows if row.get("location_id") == resolution["active"][0])
        if resolution["status"] != "unknown":
            return None
        names = [row for row in rows if str(row.get("name", "")).casefold() == needle]
        return names[0] if len(names) == 1 else None

    def resolve_location_code(self, value: str) -> dict[str, Any]:
        return resolve_code(self._read(), value)

    def location_code_inventory(self):
        state = self._read()
        rows = {str(row["location_id"]): row for row in state["locations"]
                if isinstance(row, dict) and row.get("location_id")}
        registry = state.get("location_codes", {})
        if not isinstance(registry, dict):
            raise ValueError("Standortcode-Register ist ungültig")
        codes = sorted(set(registry) | {str(row["code"]).upper() for row in rows.values() if row.get("code")})
        result = {key: {"code": key, **(code_record(state, key) or {})} for key in codes}
        return rows, result

    def location_label_inventory(self):
        locations, codes = self.location_code_inventory()
        return locations, printable_codes(locations, codes)

    def location_label(self, location_id, *, requested=None, inventory=None):
        rows, labels = self.location_label_inventory() if inventory is None else inventory
        if location_id not in rows:
            raise LookupError("Unbekannter Bibliotheksstandort")
        code = label_code_for(labels.get(location_id, ()), requested)
        caption = self.location_path(location_id, locations=rows) or rows[location_id]["name"]
        return code, caption

    def plan_location_code_change(self, value: str, action: str, target: str, actor: str, *, source: str = ""):
        return plan_change(self._read(), value, action, target, source=source, actor=actor)

    def apply_location_code_change(self, value: str, action: str, target: str, actor: str, *, source: str = "", expected: str):
        self.directory.mkdir(parents=True, exist_ok=True)
        with exclusive_file_lock(self.lock_path):
            state = self._read()
            changed = apply_change(state, value, action, target, source=source, actor=actor, expected=expected, at=utc_now())
            self._write(state)
        return changed

    def location_path(self, location_id: str, *, locations: dict | None = None) -> str:
        rows = {str(row.get("location_id", "")): row for row in self.locations()} if locations is None else locations
        current = str(location_id or "")
        names: list[str] = []
        seen: set[str] = set()
        while current and current in rows and current not in seen and len(names) < 12:
            seen.add(current)
            row = rows[current]
            names.append(str(row.get("name", "") or row.get("code", "")))
            current = str(row.get("parent_id", ""))
        return " / ".join(reversed([name for name in names if name]))

    def create_location(self, name: str, actor: str, *, parent_id: str = "", code: str = "", temporary: bool = False) -> dict[str, Any]:
        clean_name = " ".join(str(name or "").split()).strip()[:200]
        if not clean_name:
            raise ValueError("Name des Regals/Standorts fehlt")
        clean_parent = str(parent_id or "").strip()
        requested_code = str(code or "").strip()
        self.directory.mkdir(parents=True, exist_ok=True)
        with exclusive_file_lock(self.lock_path):
            state = self._read()
            locations = state["locations"]
            if clean_parent and not any(str(row.get("location_id", "")) == clean_parent for row in locations if isinstance(row, dict)):
                raise ValueError("Übergeordneter Standort ist unbekannt")
            clean_code = self._location_code(state, requested_code)
            now = utc_now()
            row = {
                "location_id": str(uuid.uuid4()),
                "object_id": "",
                "code": clean_code,
                "name": clean_name,
                "parent_id": clean_parent,
                "temporary": bool(temporary),
                "created_at": now,
                "created_by": actor,
                "updated_at": now,
                "updated_by": actor,
            }
            register_primary_code(state, row)
            locations.append(row)
            self._event(state, "location_created", actor, {"location_id": row["location_id"], "code": clean_code, "name": clean_name})
            self._write(state)
        self.ensure_location_object(row["location_id"], actor)
        return self.location(row["location_id"])

    @staticmethod
    def _location_code(state: dict[str, Any], requested_code: str) -> str:
        if requested_code:
            clean_code = normalize_code(requested_code)
            if code_record(state, clean_code) is not None:
                raise ValueError("Dieser Standortcode ist bereits vergeben oder reserviert")
            return clean_code
        sequence = max(1, int(state.get("next_location", 1) or 1))
        while code_record(state, f"LIB-L{sequence:04d}") is not None:
            sequence += 1
        state["next_location"] = sequence + 1
        return f"LIB-L{sequence:04d}"

    def ensure_location_object(self, location_id: str, actor: str) -> dict[str, Any]:
        """Create or reconnect the canonical ObjectStore item for one shelf/location."""
        from ..object_store import ObjectStore

        location = self.location(location_id)
        objects = ObjectStore(self.root)
        object_id = str(location.get("object_id", "")).strip()
        if object_id:
            try:
                return objects.object(object_id)
            except ValueError:
                object_id = ""
        item = self._find_location_object(objects, location)
        if item is None:
            parent_path = self.location_path(str(location.get("parent_id", "")))
            item = objects.create(
                {
                    "name": str(location.get("name", "")),
                    "type": "shelf",
                    "status": "active",
                    "description": "Strukturierter Bibliotheks-/Lagerstandort.",
                    "identifier": str(location.get("code", "")),
                    "location": parent_path,
                    "tags": "Bibliothek,Regal,Lagerort",
                    "fields": {
                        "library_location_id": str(location.get("location_id", "")),
                        "library_location_code": str(location.get("code", "")),
                        "library_parent_id": str(location.get("parent_id", "")),
                    },
                },
                actor,
            )
        self._link_location_object(location["location_id"], item["object_id"], actor)
        return item

    @staticmethod
    def _find_location_object(objects: Any, location: dict[str, Any]) -> dict[str, Any] | None:
        location_id = str(location.get("location_id", ""))
        code = str(location.get("code", ""))
        for item in objects.objects(code):
            fields = item.get("fields", {}) if isinstance(item.get("fields"), dict) else {}
            if str(fields.get("library_location_id", "")) == location_id:
                return item
        return None

    def _link_location_object(self, location_id: str, object_id: str, actor: str) -> None:
        with exclusive_file_lock(self.lock_path):
            state = self._read()
            row = next((value for value in state["locations"] if isinstance(value, dict) and str(value.get("location_id", "")) == str(location_id)), None)
            if row is None:
                raise ValueError("Unbekannter Bibliotheksstandort")
            if str(row.get("object_id", "")) == str(object_id):
                return
            row["object_id"] = str(object_id)
            row["updated_at"] = utc_now()
            row["updated_by"] = actor
            self._event(state, "location_object_linked", actor, {"location_id": location_id, "object_id": object_id})
            self._write(state)

    def sync_location_objects(self, actor: str) -> list[dict[str, Any]]:
        """Backfill ObjectStore records for locations created before unification."""
        linked: list[dict[str, Any]] = []
        for location in self.locations():
            linked.append(self.ensure_location_object(str(location["location_id"]), actor))
        return linked

    def export_placements(self) -> dict[str, dict[str, str]]:
        """Read the canonical placement index once for a streaming catalog export."""
        state = self._read()
        locations = {str(row.get("location_id", "")): row for row in state["locations"] if isinstance(row, dict)}
        paths = {identifier: self.location_path(identifier, locations=locations) for identifier in locations}
        result = {}
        for identifier, assignment in state["assignments"].items():
            if not isinstance(assignment, dict):
                continue
            location = str(assignment.get("location_id", ""))
            result[str(identifier)] = {"path": paths.get(location, ""),
                                       "code": str(locations.get(location, {}).get("code", ""))}
        return result

    def owned_assignment_paths(self, actor: str, object_ids: set[str]) -> dict[str, str]:
        """Only full paths through the actor's own canonical placement ancestors.

        A blank entry indicates an existing assignment whose path is not safe
        to project. Callers must not then fall back to the same denormalized path.
        """
        state = self._read()
        locations = {str(row.get("location_id", "")): row for row in state["locations"] if isinstance(row, dict)}
        paths = {}
        for object_id in object_ids.intersection(state["assignments"]):
            paths[object_id] = ""
            placement = state["assignments"][object_id]
            if not isinstance(placement, dict) or placement.get("assigned_by") != actor:
                continue
            start = current = str(placement.get("location_id", ""))
            ancestors: set[str] = set()
            while current and current not in ancestors and len(ancestors) < 12:
                location = locations.get(current)
                if not location or location.get("created_by") != actor:
                    break
                ancestors.add(current)
                current = str(location.get("parent_id", ""))
            if ancestors and not current:
                paths[object_id] = self.location_path(start, locations=locations)
        return paths

    def assignment(self, object_id: str) -> dict[str, Any] | None:
        value = self._read()["assignments"].get(str(object_id or ""))
        return dict(value) if isinstance(value, dict) else None

    def assign(self, object_id: str, location_id: str, actor: str, *, scanned: str = "", return_date: str = "") -> dict[str, Any]:
        clean_object = str(object_id or "").strip()
        if not clean_object:
            raise ValueError("Objekt-ID fehlt")
        location = self.location(location_id)
        clean_return = self._return_date(return_date)
        self.directory.mkdir(parents=True, exist_ok=True)
        with exclusive_file_lock(self.lock_path):
            state = self._read()
            now = utc_now()
            assignment = {
                "object_id": clean_object,
                "location_id": location["location_id"],
                "location_code": location["code"],
                "assigned_at": now,
                "assigned_by": actor,
                "scanned": str(scanned or "")[:160],
                "return_date": clean_return,
            }
            record_canonical_location_change(state, clean_object, state["assignments"].get(clean_object), assignment,
                                             actor=actor, timestamp=now)
            state["assignments"][clean_object] = assignment
            self._event(state, "object_assigned", actor, assignment)
            self._write(state)
            return dict(assignment)

    def pending_presence(self) -> list[dict]:
        records = self._read().get("presence", {})
        return [dict(row) for row in records.values() if isinstance(row, dict) and not row.get("returned_at")]

    def recent_presence(self) -> list[dict]:
        return recent_observations(self._read()["events"])

    def observe_presence(self, object_id: str, box_code: str, action: str, movement_id: str,
                         actor: str) -> dict:
        self.directory.mkdir(parents=True, exist_ok=True)
        with exclusive_file_lock(self.lock_path):
            state = self._read()
            result, changed = observe(state, object_id, box_code, action, movement_id, actor=actor,
                                      recorded_at=utc_now(), new_id=str(uuid.uuid4()))
            if changed:
                self._event(state, "physical_copy_" + result["status"], actor, result)
                self._write(state)
        return result

    def unassign(self, object_id: str, actor: str) -> dict[str, Any]:
        """Remove one object assignment (physical removal from the shelf)."""
        clean_object = str(object_id or "").strip()
        if not clean_object:
            raise ValueError("Objekt-ID fehlt")
        self.directory.mkdir(parents=True, exist_ok=True)
        with exclusive_file_lock(self.lock_path):
            state = self._read()
            assignment = state["assignments"].pop(clean_object, None)
            if not isinstance(assignment, dict):
                raise ValueError("Objekt ist keinem Standort zugeordnet")
            record_canonical_location_change(state, clean_object, assignment, None, actor=actor, timestamp=utc_now())
            self._event(state, "object_unassigned", actor, {
                "object_id": clean_object,
                "location_id": str(assignment.get("location_id", "")),
            })
            self._write(state)
            return dict(assignment)

    @staticmethod
    def _return_date(value: Any) -> str:
        text = str(value or "").strip()
        if not text:
            return ""
        try:
            parsed = date.fromisoformat(text)
        except ValueError as exc:
            raise ValueError("Rückgabedatum muss ein ISO-Datum sein") from exc
        if parsed < date.today():
            raise ValueError("Rückgabedatum liegt in der Vergangenheit")
        return parsed.isoformat()

    def temporary_holds(self, today: str = "") -> list[dict[str, Any]]:
        """Assignments at temporary locations or with a return date, soonest first."""
        try:
            current = date.fromisoformat(str(today or "").strip()) if str(today or "").strip() else date.today()
        except ValueError:
            current = date.today()
        locations = {str(row.get("location_id", "")): row for row in self.locations()}
        holds: list[dict[str, Any]] = []
        for object_id, value in self._read()["assignments"].items():
            if not isinstance(value, dict):
                continue
            location = locations.get(str(value.get("location_id", "")), {})
            return_date = str(value.get("return_date", "") or "").strip()
            if not return_date and not bool(location.get("temporary", False)):
                continue
            days_left: int | None = None
            if return_date:
                try:
                    days_left = (date.fromisoformat(return_date) - current).days
                except ValueError:
                    days_left = None
            holds.append({
                "object_id": str(object_id),
                "location_id": str(value.get("location_id", "")),
                "location_name": str(location.get("name", "")),
                "location_code": str(location.get("code", "")),
                "temporary": bool(location.get("temporary", False)),
                "return_date": return_date,
                "days_left": days_left,
                "overdue": days_left is not None and days_left < 0,
                "assigned_by": str(value.get("assigned_by", "")),
                "assigned_at": str(value.get("assigned_at", "")),
            })
        holds.sort(key=lambda row: (row["return_date"] or "9999", row["location_name"]))
        return holds

    def contents(self, location_id: str) -> list[str]:
        wanted = str(location_id or "").strip()
        return [
            object_id for object_id, value in self._read()["assignments"].items()
            if isinstance(value, dict) and str(value.get("location_id", "")) == wanted
        ]

    def record_inventory(self, location_id: str, actor: str, summary: dict[str, Any]) -> dict[str, Any]:
        """Append one stock-count result to the location event trail."""
        location = self.location(location_id)
        event = {
            "location_id": location["location_id"],
            "code": str(location.get("code", "")),
            "summary": {str(key): summary.get(key) for key in (
                "scanned", "present", "missing", "misplaced", "unknown")},
        }
        self.directory.mkdir(parents=True, exist_ok=True)
        with exclusive_file_lock(self.lock_path):
            state = self._read()
            self._event(state, "inventory_counted", actor, event)
            self._write(state)
        return event

    def children(self, location_id: str) -> list[dict[str, Any]]:
        wanted = str(location_id or "").strip()
        return [row for row in self.locations() if str(row.get("parent_id", "")) == wanted]

    def descendants(self, location_id: str) -> list[str]:
        wanted = str(location_id or "").strip()
        by_parent: dict[str, list[str]] = {}
        for row in self.locations():
            by_parent.setdefault(str(row.get("parent_id", "")), []).append(str(row.get("location_id", "")))
        found: list[str] = []
        stack = list(by_parent.get(wanted, []))
        while stack:
            current = stack.pop()
            if current == wanted or current in found:
                continue
            found.append(current)
            stack.extend(by_parent.get(current, []))
        return found

    def subtree_contents(self, location_id: str) -> dict[str, str]:
        """Map object_id to its location for everything stored in the subtree."""
        wanted = str(location_id or "").strip()
        scope = {wanted} | set(self.descendants(wanted))
        result: dict[str, str] = {}
        for object_id, value in self._read()["assignments"].items():
            if isinstance(value, dict) and str(value.get("location_id", "")) in scope:
                result[str(object_id)] = str(value.get("location_id", ""))
        return result

    def move_location(self, location_id: str, new_parent_id: str, actor: str) -> dict[str, Any]:
        """Reparent a location with its whole subtree; mirrored paths refresh afterwards."""
        wanted = str(location_id or "").strip()
        target = str(new_parent_id or "").strip()
        self.directory.mkdir(parents=True, exist_ok=True)
        with exclusive_file_lock(self.lock_path):
            state = self._read()
            rows = [row for row in state["locations"] if isinstance(row, dict)]
            row = next((value for value in rows if str(value.get("location_id", "")) == wanted), None)
            if row is None:
                raise ValueError("Unbekannter Bibliotheksstandort")
            if target:
                parent = next((value for value in rows if str(value.get("location_id", "")) == target), None)
                if parent is None:
                    raise ValueError("Übergeordneter Standort ist unbekannt")
                if target == wanted:
                    raise ValueError("Ein Standort kann nicht in sich selbst verschoben werden")
                if target in self._descendant_ids(rows, wanted):
                    raise ValueError("Ein Standort kann nicht in seinen eigenen Unterstandort verschoben werden")
            old_parent = str(row.get("parent_id", ""))
            if old_parent == target:
                return dict(row)
            row["parent_id"] = target
            now = utc_now()
            row["updated_at"] = now
            row["updated_by"] = actor
            self._event(state, "location_moved", actor, {
                "location_id": wanted, "code": str(row.get("code", "")),
                "from_parent_id": old_parent, "to_parent_id": target,
            })
            self._write(state)
        return self.location(wanted)

    @staticmethod
    def _descendant_ids(rows: list[dict[str, Any]], location_id: str) -> set[str]:
        by_parent: dict[str, list[str]] = {}
        for row in rows:
            by_parent.setdefault(str(row.get("parent_id", "")), []).append(str(row.get("location_id", "")))
        found: set[str] = set()
        stack = list(by_parent.get(location_id, []))
        while stack:
            current = stack.pop()
            if current == location_id or current in found:
                continue
            found.add(current)
            stack.extend(by_parent.get(current, []))
        return found

    def printer_settings(self) -> dict[str, Any]:
        return dict(self._read()["printer"])

    def update_printer_settings(self, values: dict[str, Any], actor: str) -> dict[str, Any]:
        current = self.printer_settings()
        uri = str(values.get("uri", current["uri"]) or "").strip()[:300]
        model = str(values.get("model", current["model"]) or "").strip().upper()[:40]
        label = str(values.get("label", current["label"]) or "").strip().lower()[:30]
        font_name = " ".join(str(values.get("font_name", current["font_name"]) or "").split()).strip()[:80]
        try:
            font_size = int(values.get("font_size", current["font_size"]))
        except (TypeError, ValueError) as exc:
            raise ValueError("Schriftgröße ist ungültig") from exc
        if not 8 <= font_size <= 300:
            raise ValueError("Schriftgröße muss zwischen 8 und 300 liegen")
        color = str(values.get("color", current["color"]) or "black").strip().lower()
        if color not in {"black", "red"}:
            raise ValueError("Druckfarbe muss schwarz oder rot sein")
        align = str(values.get("align", current["align"]) or "center").strip().lower()
        if align not in {"left", "center", "right"}:
            raise ValueError("Unbekannte Textausrichtung")
        if not model:
            raise ValueError("Druckermodell fehlt")
        if not label:
            raise ValueError("Etikettengröße fehlt")
        updated = {
            "uri": uri,
            "model": model,
            "label": label,
            "font_name": font_name or "DejaVuSans",
            "font_size": font_size,
            "color": color,
            "align": align,
            "bold": bool(values.get("bold", current["bold"])),
            "cut": bool(values.get("cut", current["cut"])),
        }
        self.directory.mkdir(parents=True, exist_ok=True)
        with exclusive_file_lock(self.lock_path):
            state = self._read()
            state["printer"] = updated
            self._event(state, "printer_settings_updated", actor, {key: value for key, value in updated.items() if key != "uri"} | {"uri": uri})
            self._write(state)
        return dict(updated)

    def record_print(self, actor: str, *, kind: str, status: str, summary: str, byte_count: int = 0, error: str = "") -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        with exclusive_file_lock(self.lock_path):
            state = self._read()
            self._event(state, "print_job", actor, {
                "kind": str(kind)[:40],
                "status": str(status)[:40],
                "summary": " ".join(str(summary or "").split())[:240],
                "bytes": max(0, int(byte_count or 0)),
                "error": " ".join(str(error or "").split())[:500],
            })
            self._write(state)

    def recent_events(self, limit: int = 40) -> list[dict[str, Any]]:
        events = [dict(row) for row in self._read()["events"] if isinstance(row, dict)]
        return list(reversed(events[-max(1, min(int(limit), 100)):]))
