"""Append-only lot provenance overlay in the shared LibraryStore transaction.

Only internal confirmed, authorized workflows may call this adapter. It stores
lot evidence, not a second physical inventory, and exposes no web endpoints.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
from heapq import nlargest
import json
import re
from uuid import uuid4

from ..file_lock import exclusive_file_lock
from .lot_mass_balance import (
    DEFAULT_TOLERANCE_BASIS_POINTS, Mass, _lot_ref, handling_variance, receipt_variance, reconcile_split, related_lots,
)


TIMELINE_KINDS = {
    "receipt": "Wareneingang",
    "split": "Teilung",
    "measurement": "Nachwiegung",
    "location-assignment": "Lagerbewegung",
    "recycling-receipt": "Verwertungsnachweis",
    "recycling-handoff": "Übergabe an Verwerter",
    "recycling-return": "Rücknahme",
    "handling": "Umpacken",
    "incident": "Prüfhinweis",
    "incident-review": "Prüfergebnis",
}
TIMELINE_PAGE_SIZE = 20

INCIDENT_REASONS = {
    "customer_report": "Kundenreklamation",
    "missing_item": "Teil fehlt",
    "damage": "Beschädigung festgestellt",
}
INCIDENT_OUTCOMES = {
    "confirmed": "Abweichung festgestellt",
    "not_confirmed": "Abweichung nicht bestätigt",
    "undetermined": "Nicht feststellbar",
}
_CASE_REFERENCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,47}")


def validate_incident(reason, reference):
    if reason not in INCIDENT_REASONS:
        raise ValueError("Bitte einen Grund für den Prüfhinweis auswählen.")
    if reference and not _CASE_REFERENCE.fullmatch(reference):
        raise ValueError("Das interne Aktenzeichen darf höchstens 48 Zeichen haben und nur Buchstaben, Ziffern, Punkt, Unterstrich oder Bindestrich enthalten.")

RETURN_REASONS = {
    "rejected": "Abnahme verweigert",
    "returned_for_processing": "Zur Nachbearbeitung zurück",
    "whole_lot_returned": "Los vollständig zurückgegeben",
}


def _digest(value):
    canonical = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _utc(at):
    if not isinstance(at, datetime) or at.utcoffset() is None:
        raise ValueError("A timezone-aware timestamp is required")
    return at.astimezone(timezone.utc).isoformat()


def _actor(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 160:
        raise ValueError("An accountable actor is required")
    return value


def _ledger(state):
    ledger = state.get("lot_provenance", {"events": {}, "lots": {}, "edges": []})
    if not isinstance(ledger, dict) or not all(isinstance(ledger.get(k), t)
                                             for k, t in (("events", dict), ("lots", dict), ("edges", list))):
        raise ValueError("Invalid lot provenance ledger")
    if not isinstance(ledger.get("incident_review_heads", {}), dict):
        raise ValueError("Invalid incident review index")
    return ledger


def _incident_and_review(ledger, lot_id, incident_id):
    report = ledger["events"].get(incident_id)
    if (lot_id not in ledger["lots"] or not report or report.get("kind") != "incident"
            or report.get("lot_id") != lot_id):
        raise ValueError("Dieser Prüfhinweis gehört nicht zum ausgewählten Los.")
    review_id = ledger.get("incident_review_heads", {}).get(incident_id)
    review = ledger["events"].get(review_id)
    if review_id is not None and (not review or review.get("kind") != "incident-review"
                                 or review.get("lot_id") != lot_id or review.get("incident_id") != incident_id):
        raise ValueError("Das letzte Prüfergebnis konnte nicht gelesen werden.")
    return report, review


def _existing(ledger, event_id, digest):
    existing = ledger["events"].get(event_id)
    if existing is not None and existing.get("fingerprint") != digest:
        raise ValueError("Event ID was already used for a different booking")
    return existing


def _make_mass(value):
    return Mass(value["grams"], value["provenance"], value["reference"],
                tuple(value.get("inputs", ())), value.get("formula", ""))


def _mass_record(mass):
    result = asdict(mass)
    result["inputs"] = list(result["inputs"])
    return result


def _assignment_location(state, assignment):
    if not isinstance(assignment, dict) or not assignment.get("location_id"):
        return None
    location_id = assignment["location_id"]
    row = next((loc for loc in state["locations"] if isinstance(loc, dict)
                and loc.get("location_id") == location_id), {})
    return {"id": location_id, "name": row.get("name", ""), "code": assignment.get("location_code", "")}


def record_canonical_location_change(state, lot_id, before, after, *, actor, timestamp):
    """Call inside LibraryStore's own transaction; never move or split a lot."""
    if "lot_provenance" not in state:
        return
    ledger = _ledger(state)
    lot = ledger["lots"].get(lot_id)
    if not lot:
        return
    if lot.get("handoff_id") and after is not None:
        raise ValueError("Übergebenes Los kann nicht erneut eingelagert werden.")
    if lot["spent_by"]:
        return
    source = _assignment_location(state, before)
    target = _assignment_location(state, after)
    if (source or {}).get("id") == (target or {}).get("id"):
        return
    event_id = str(uuid4())
    ledger["events"][event_id] = {"event_id": event_id, "kind": "location-assignment",
                                  "lot_id": lot_id, "at": timestamp, "actor": _actor(actor),
                                  "from": source, "to": target}
    lot.setdefault("location_event_ids", []).append(event_id)


class ReceiptFamilyLimit(ValueError):
    """The report cannot represent this entire receipt within its load bound."""


class LotMovementLog:
    """Records receipt and whole-lot split evidence under the existing lock."""

    def __init__(self, library_store):
        self.store = library_store

    def _transaction(self, operation):
        self.store.directory.mkdir(parents=True, exist_ok=True)
        with exclusive_file_lock(self.store.lock_path):
            state = self.store._read()
            ledger = _ledger(state)
            record, changed = operation(ledger, state)
            if changed:
                state["lot_provenance"] = ledger
                self.store._write(state)
            return record

    def confirm_receipt(self, event_id, lot_id, ordered, delivered, *, actor, at, tolerance_basis_points=DEFAULT_TOLERANCE_BASIS_POINTS):
        timestamp = _utc(at)
        event_id, lot_id = _lot_ref(event_id), _lot_ref(lot_id)
        actor = _actor(actor)
        if delivered.grams <= 0 or delivered.provenance == "calculated":
            raise ValueError("A positive receipt needs independently recorded evidence")
        variance = receipt_variance(ordered, delivered, tolerance_basis_points=tolerance_basis_points)
        signature = _digest(["receipt", lot_id, actor, _mass_record(ordered), _mass_record(delivered), tolerance_basis_points])

        def operation(ledger, _state):
            prior = _existing(ledger, event_id, signature)
            if prior is not None:
                return prior, False
            if lot_id in ledger["lots"]:
                raise ValueError("Lot already exists")
            entry = {"event_id": event_id, "kind": "receipt", "actor": actor, "at": timestamp,
                     "fingerprint": signature, "lot_id": lot_id, "mass": _mass_record(delivered),
                     "order": _mass_record(ordered), "variance": asdict(variance)}
            ledger["events"][event_id] = entry
            ledger["lots"][lot_id] = {"created_by_event": event_id, "mass": _mass_record(delivered), "spent_by": None}
            return entry, True

        return self._transaction(operation)

    def preview_split(self, source, outputs, *, actor, at, tolerance_basis_points=DEFAULT_TOLERANCE_BASIS_POINTS):
        ledger = _ledger(self.store._read())
        return self._split(ledger, source, tuple(outputs), actor=actor, at=at, tolerance_basis_points=tolerance_basis_points)

    @staticmethod
    def _split(ledger, source, outputs, *, actor, at, tolerance_basis_points):
        lot = ledger["lots"].get(_lot_ref(source))
        if not lot or lot["spent_by"] or lot.get("handoff_id"):
            raise ValueError("Source lot is unavailable for split")
        if any(out_id in ledger["lots"] for out_id, _ in outputs):
            raise ValueError("An output lot already exists")
        try:
            received = _make_mass(lot["mass"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("Source lot mass is not readable") from exc
        preview = reconcile_split(source, received, outputs, actor=actor, at=at,
                                  tolerance_basis_points=tolerance_basis_points)
        # Bind the reviewed source state and exact inputs, independent of display time.
        revision = _digest([source, lot, [[key, _mass_record(item) if item else None] for key, item in outputs],
                            actor, tolerance_basis_points])
        return preview, revision

    def confirm_split(self, event_id, source, outputs, *, actor, at, expected, tolerance_basis_points=DEFAULT_TOLERANCE_BASIS_POINTS):
        timestamp = _utc(at)
        event_id, source, actor = _lot_ref(event_id), _lot_ref(source), _actor(actor)
        pairs = tuple(outputs)
        signature = _digest(["split", source, [[key, _mass_record(item) if item else None] for key, item in pairs],
                             actor, expected, tolerance_basis_points])

        def operation(ledger, _state):
            prior = _existing(ledger, event_id, signature)
            if prior is not None:
                return prior, False
            preview, revision = self._split(ledger, source, pairs, actor=actor, at=at,
                                            tolerance_basis_points=tolerance_basis_points)
            if revision != expected:
                raise ValueError("Reviewed lot inputs changed; preview the split again")
            if preview.status not in {"within_tolerance", "calculated_pending_measurement"}:
                raise ValueError("Incomplete or out-of-tolerance split requires separate review")
            created = {key: _mass_record(value) for key, value in preview.outputs}
            entry = {"event_id": event_id, "kind": "split", "actor": actor, "at": timestamp,
                     "fingerprint": signature, "source": source, "outputs": created,
                     "status": preview.status, "difference_grams": preview.difference_grams,
                     "within_tolerance": preview.within_tolerance}
            ledger["events"][event_id] = entry
            ledger["lots"][source]["spent_by"] = event_id
            for key, value in created.items():
                ledger["lots"][key] = {"created_by_event": event_id, "mass": value, "spent_by": None}
                ledger["edges"].append([source, key])
            return entry, True

        return self._transaction(operation)

    def confirm_measurement(self, event_id, lot_id, measured, *, actor, at, expected_reference):
        """Post a new measurement, preserving the original calculation event."""
        timestamp = _utc(at)
        event_id, lot_id, actor = _lot_ref(event_id), _lot_ref(lot_id), _actor(actor)
        if measured.provenance != "weighed" or measured.reference == expected_reference:
            raise ValueError("A separate weighing observation is required")
        signature = _digest(["measurement", lot_id, actor, _mass_record(measured), expected_reference])

        def operation(ledger, _state):
            prior = _existing(ledger, event_id, signature)
            if prior is not None:
                return prior, False
            lot = ledger["lots"].get(lot_id)
            if not lot or lot["spent_by"] or lot.get("handoff_id"):
                raise ValueError("Source lot is unavailable for reweighing")
            before = lot["mass"]
            if before["reference"] != expected_reference:
                raise ValueError("Lot mass changed before the measurement was confirmed")
            entry = {"event_id": event_id, "kind": "measurement", "actor": actor,
                     "at": timestamp, "fingerprint": signature, "lot_id": lot_id,
                     "previous": before, "mass": _mass_record(measured),
                     "difference_grams": measured.grams - before["grams"]}
            ledger["events"][event_id] = entry
            lot["mass"] = entry["mass"]
            return entry, True

        return self._transaction(operation)

    def record_recycling_receipt(self, event_id, lot_id, contact_id, document_id, digest, *,
                                 actor, at, expected_reference):
        """Attach evidence of transfer; do not book disposal, cash or an invoice."""
        timestamp = _utc(at)
        event_id, lot_id, contact_id, document_id = map(_lot_ref, (event_id, lot_id, contact_id, document_id))
        actor = _actor(actor)
        signature = _digest([lot_id, contact_id, document_id, digest, actor, expected_reference])

        def operation(ledger, _state):
            prior = _existing(ledger, event_id, signature)
            if prior is not None:
                return prior, False
            lot = ledger["lots"].get(lot_id)
            if not lot or lot["spent_by"] or lot["mass"]["reference"] != expected_reference:
                raise ValueError("Lot changed since review")
            handoff = ledger["events"].get(lot.get("handoff_id"))
            if handoff and handoff["contact_id"] != contact_id:
                raise ValueError("Evidence and handoff need the same recipient")
            if lot.get("recycling_receipt_id"):
                raise ValueError("Recycling receipt already recorded")
            record = {"event_id": event_id, "kind": "recycling-receipt", "fingerprint": signature,
                      "actor": actor, "at": timestamp, "lot_id": lot_id, "contact_id": contact_id,
                      "document_id": document_id, "document_sha256": digest, "mass": lot["mass"]}
            ledger["events"][event_id] = record
            lot["recycling_receipt_id"] = event_id
            return record, True

        return self._transaction(operation)

    @staticmethod
    def _handoff_revision(ledger, state, lot_id, contact_id):
        lot = ledger["lots"].get(lot_id)
        if not lot or lot["spent_by"] or lot.get("handoff_id"):
            raise ValueError("Lot is no longer on hand")
        if state["assignments"].get(lot_id):
            raise ValueError("Remove the lot from its shelf via the scanner first")
        receipt = ledger["events"].get(lot.get("recycling_receipt_id"))
        if receipt and receipt["contact_id"] != contact_id:
            raise ValueError("Evidence and handoff need the same recipient")
        return _digest([lot_id, contact_id, lot])

    def preview_handoff(self, lot_id, contact_id):
        state = self.store._read()
        return self._handoff_revision(_ledger(state), state, _lot_ref(lot_id), _lot_ref(contact_id))

    def confirm_handoff(self, event_id, lot_id, contact_id, *, actor, at, expected):
        """Record custody after physical removal, independently of documentary proof."""
        event_id, lot_id, contact_id = map(_lot_ref, (event_id, lot_id, contact_id))
        timestamp, actor = _utc(at), _actor(actor)
        signature = _digest(["recycling-handoff", lot_id, contact_id, actor, expected])

        def operation(ledger, state):
            prior = _existing(ledger, event_id, signature)
            if prior is not None:
                return prior, False
            if self._handoff_revision(ledger, state, lot_id, contact_id) != expected:
                raise ValueError("Lot changed since review")
            lot = ledger["lots"][lot_id]
            entry = {"event_id": event_id, "kind": "recycling-handoff", "fingerprint": signature,
                     "lot_id": lot_id, "contact_id": contact_id, "mass": lot["mass"], "at": timestamp,
                     "actor": actor}
            ledger["events"][event_id] = entry
            lot["handoff_id"] = event_id
            return entry, True

        return self._transaction(operation)

    def confirm_return(self, event_id, lot_id, *, actor, at, expected_handoff, reason):
        """Restore custody without changing the historical handoff or the original mass."""
        event_id, lot_id, expected_handoff = map(_lot_ref, (event_id, lot_id, expected_handoff))
        timestamp, actor = _utc(at), _actor(actor)
        if reason not in RETURN_REASONS:
            raise ValueError("A return reason is required")
        signature = _digest(["recycling-return", lot_id, actor, expected_handoff, reason])

        def operation(ledger, state):
            prior = _existing(ledger, event_id, signature)
            if prior is not None:
                return prior, False
            lot = ledger["lots"].get(lot_id)
            if (not lot or lot["spent_by"] or lot.get("handoff_id") != expected_handoff
                    or state["assignments"].get(lot_id)):
                raise ValueError("The reviewed handoff is no longer current")
            departure = ledger["events"][expected_handoff]
            entry = {"event_id": event_id, "kind": "recycling-return", "fingerprint": signature,
                     "lot_id": lot_id, "at": timestamp, "actor": actor, "reason": reason,
                     "departure": expected_handoff, "mass": departure["mass"]}
            ledger["events"][event_id] = entry
            lot.setdefault("return_ids", []).append(event_id)
            del lot["handoff_id"]
            return entry, True

        return self._transaction(operation)

    def confirm_incident(self, event_id, lot_id, reason, reference, *, actor, at):
        """Keep a reported discrepancy separate from a confirmed stock movement."""
        event_id, lot_id = _lot_ref(event_id), _lot_ref(lot_id)
        timestamp, actor = _utc(at), _actor(actor)
        validate_incident(reason, reference)
        signature = _digest(["incident", lot_id, actor, reason, reference])

        def operation(ledger, _state):
            existing = _existing(ledger, event_id, signature)
            if existing is not None:
                return existing, False
            if lot_id not in ledger["lots"]:
                raise ValueError("Zu diesem Objekt sind keine Chargenvorgänge erfasst.")
            entry = {"event_id": event_id, "kind": "incident", "lot_id": lot_id,
                     "fingerprint": signature, "actor": actor, "at": timestamp,
                     "reason": reason, "case_reference": reference}
            ledger["events"][event_id] = entry
            return entry, True

        return self._transaction(operation)

    def find_incidents(self, reference=None, *, after=None):
        """Return at most 25 reports; continue from one immutable case event."""
        ledger = _ledger(self.store._read())

        def order(event):
            return event["at"], event["event_id"]

        before = None
        if after is not None:
            marker_id = _lot_ref(after)
            marker = ledger["events"].get(marker_id)
            if (reference is not None or not isinstance(marker, dict) or marker.get("kind") != "incident"
                    or marker.get("lot_id") not in ledger["lots"] or not marker.get("case_reference")):
                raise ValueError("Die nächste Seite konnte nicht geöffnet werden. Bitte erneut suchen.")
            reference, before = marker["case_reference"], order(marker)
        if not isinstance(reference, str) or not _CASE_REFERENCE.fullmatch(reference):
            raise ValueError("Gib ein vollständiges internes Aktenzeichen ein (maximal 48 Zeichen).")
        folded = reference.casefold()
        matches = (
            event for event in ledger["events"].values()
            if isinstance(event, dict) and event.get("kind") == "incident"
            and event.get("lot_id") in ledger["lots"]
            and str(event.get("case_reference", "")).casefold() == folded
            and (before is None or order(event) < before)
        )
        newest = nlargest(26, matches, key=order)
        rows = []
        for event in newest[:25]:
            _, review = _incident_and_review(ledger, event["lot_id"], event["event_id"])
            rows.append({
                "lot_id": event["lot_id"], "event_id": event["event_id"], "at": event["at"],
                "reason": INCIDENT_REASONS.get(event["reason"], "Prüfhinweis"),
                "review_outcome": INCIDENT_OUTCOMES[review["outcome"]] if review else None,
            })
        return rows, len(newest) > 25

    def incident_for_review(self, lot_id, incident_id):
        return _incident_and_review(_ledger(self.store._read()), _lot_ref(lot_id), _lot_ref(incident_id))

    def confirm_incident_review(self, event_id, lot_id, incident_id, outcome, *, actor, at, expected):
        """Add a reviewed finding without editing the report or confirming stock loss."""
        event_id, lot_id, incident_id = map(_lot_ref, (event_id, lot_id, incident_id))
        timestamp, actor = _utc(at), _actor(actor)
        if outcome not in INCIDENT_OUTCOMES:
            raise ValueError("Bitte ein Prüfergebnis auswählen.")
        signature = _digest(["incident-review", lot_id, incident_id, actor, outcome, expected])

        def operation(ledger, _state):
            existing = _existing(ledger, event_id, signature)
            if existing is not None:
                return existing, False
            _, current = _incident_and_review(ledger, lot_id, incident_id)
            if (current or {}).get("event_id") != expected:
                raise ValueError("Der Prüfstand hat sich geändert. Bitte versuche es erneut.")
            if current and current["outcome"] == outcome:
                raise ValueError("Dieses Ergebnis wurde bereits festgehalten.")
            entry = {"event_id": event_id, "kind": "incident-review", "fingerprint": signature,
                     "lot_id": lot_id, "incident_id": incident_id, "outcome": outcome,
                     "supersedes": expected, "at": timestamp, "actor": actor}
            ledger["events"][event_id] = entry
            ledger.setdefault("incident_review_heads", {})[incident_id] = event_id
            return entry, True

        return self._transaction(operation)

    def confirm_handling(self, event_id, lot_id, target_location, *, actor, at, expected_location):
        """Repack or unpack an existing lot without changing its origin or mass."""
        timestamp = _utc(at)
        event_id, lot_id, actor = _lot_ref(event_id), _lot_ref(lot_id), _actor(actor)
        if target_location is not None:
            _lot_ref(target_location)
        if expected_location is not None:
            _lot_ref(expected_location)
        if expected_location == target_location:
            raise ValueError("Handling requires a different target location")
        signature = _digest(["handling", lot_id, actor, expected_location, target_location])

        def operation(ledger, state):
            prior = _existing(ledger, event_id, signature)
            if prior is not None:
                return prior, False
            lot = ledger["lots"].get(lot_id)
            if not lot or lot["spent_by"] or lot.get("handoff_id"):
                raise ValueError("Only an active on-hand lot can be repacked")
            if lot.get("handling_location_id") != expected_location:
                raise ValueError("The lot was moved in the meantime")
            if target_location is not None and not any(
                isinstance(row, dict) and row.get("location_id") == target_location
                for row in state.get("locations", ())
            ):
                raise ValueError("Unknown carrier or storage location")
            entry = {"event_id": event_id, "kind": "handling", "actor": actor,
                     "at": timestamp, "fingerprint": signature, "lot_id": lot_id,
                     "from_location": expected_location, "to_location": target_location}
            ledger["events"][event_id] = entry
            lot["handling_location_id"] = target_location
            return entry, True

        return self._transaction(operation)

    def handling_events(self, lot_id):
        """Return handling only; it is not part of ancestry traversal."""
        lot_id = _lot_ref(lot_id)
        ledger = _ledger(self.store._read())
        if lot_id not in ledger["lots"]:
            raise ValueError("Unknown lot")
        return tuple(sorted(
            (event for event in ledger["events"].values()
             if event.get("kind") == "handling" and event.get("lot_id") == lot_id),
            key=lambda row: (row["at"], row["event_id"]),
        ))

    @staticmethod
    def _timeline(ledger, selected, upstream, creation, page, *, incidents_only, unreviewed_only, focus):
        # A confirmed split creates previously unused lots, so a lot has one receipt root.
        root = next((key for key in upstream
                     if ledger["events"][ledger["lots"][key]["created_by_event"]]["kind"] == "receipt"),
                    selected)
        family = (root, *related_lots(ledger["edges"], root))
        scope = set(family)
        rows = []
        for event in ledger["events"].values():
            kind = event.get("kind")
            if incidents_only and kind != "incident":
                continue
            origin = event.get("source") if kind == "split" else event.get("lot_id")
            if kind not in TIMELINE_KINDS or (origin not in scope and event["event_id"] != creation["event_id"]):
                continue
            if unreviewed_only and _incident_and_review(ledger, origin, event["event_id"])[1]:
                continue
            rows.append((event["at"], event["event_id"], origin, kind, event))
        rows.sort(key=lambda row: row[:2], reverse=True)
        last_page = max(1, (len(rows) + TIMELINE_PAGE_SIZE - 1) // TIMELINE_PAGE_SIZE)
        if focus:
            index = next((i for i, row in enumerate(rows)
                          if row[1] == focus and row[2] == selected and row[3] == "incident"), None)
            if index is None:
                raise ValueError("Unknown incident in the selected lot")
            page = index // TIMELINE_PAGE_SIZE + 1
        page = min(max(1, page), last_page)
        start = (page - 1) * TIMELINE_PAGE_SIZE
        visible = []
        for at, event_id, origin, kind, event in rows[start:start + TIMELINE_PAGE_SIZE]:
            item = {"at": at, "id": event_id, "lot_id": origin, "label": TIMELINE_KINDS[kind],
                    "actor": event["actor"], "mass": event.get("mass")}
            if kind == "location-assignment":
                item["location"] = {"from": event.get("from"), "to": event.get("to")}
            if kind == "incident":
                item["incident"] = {"reason": INCIDENT_REASONS[event["reason"]],
                                    "reference": event["case_reference"]}
                _, review = _incident_and_review(ledger, origin, event_id)
                if review:
                    item["incident"]["current"] = {"outcome": INCIDENT_OUTCOMES[review["outcome"]],
                                                   "at": review["at"], "actor": review["actor"]}
            if kind == "incident-review":
                report = ledger["events"].get(event["incident_id"], {})
                item["resolution"] = {"outcome": INCIDENT_OUTCOMES[event["outcome"]],
                                      "reference": report.get("case_reference", ""),
                                      "reason": INCIDENT_REASONS.get(report.get("reason", ""), "")}
            visible.append(item)
        return {"rows": visible, "page": page, "last_page": last_page, "count": len(rows), "root_id": root,
                "incidents_only": incidents_only, "unreviewed_only": unreviewed_only, "focus": focus}

    def describe(self, lot_id, *, timeline_page=None, incidents_only=False, unreviewed_only=False, focus=None):
        """One lot and its immutable creation evidence, without inventory fields."""
        lot_id = _lot_ref(lot_id)
        if focus is not None:
            focus = _lot_ref(focus)
            timeline_page, incidents_only, unreviewed_only = 1, True, False
        state = self.store._read()
        ledger = _ledger(state)
        row = ledger["lots"].get(lot_id)
        if not row:
            raise ValueError("Unknown lot")
        measurements = sorted(
            (event for event in ledger["events"].values()
             if event.get("kind") == "measurement" and event.get("lot_id") == lot_id),
            key=lambda event: (event["at"], event["event_id"]),
        )
        family = (lot_id, *related_lots(ledger["edges"], lot_id))
        leaves = [ledger["lots"][key] for key in family if not ledger["lots"][key]["spent_by"]]
        on_hand = [leaf["mass"] for leaf in leaves if not leaf.get("handoff_id")]
        transferred = [ledger["events"][leaf["handoff_id"]]["mass"] for leaf in leaves if leaf.get("handoff_id")]
        creation = ledger["events"][row["created_by_event"]]
        upstream = related_lots(ledger["edges"], lot_id, upstream=True)
        reconciliation = None
        if creation["kind"] == "receipt":
            reconciliation = asdict(handling_variance(_make_mass(creation["mass"]),
                                                      map(_make_mass, (*on_hand, *transferred))))
            reconciliation["tolerance_percent"] = DEFAULT_TOLERANCE_BASIS_POINTS // 100
        return {
            "reconciliation": reconciliation,
            "timeline": self._timeline(ledger, lot_id, upstream, creation, timeline_page,
                                       incidents_only=incidents_only or unreviewed_only,
                                       unreviewed_only=unreviewed_only, focus=focus) if timeline_page else None,
            "handoff": ledger["events"].get(row.get("handoff_id")),
            "returns": [
                {"record": ledger["events"][ref],
                 "departure": ledger["events"][ledger["events"][ref]["departure"]]}
                for ref in row.get("return_ids", [])
            ],
            "balance": {"on_hand": sum(value["grams"] for value in on_hand),
                        "transferred": sum(value["grams"] for value in transferred),
                        "provisional": any(value["provenance"] in {"estimated", "calculated"} for value in on_hand)},
            "lot_id": lot_id, "mass": row["mass"], "spent": bool(row["spent_by"]),
            "creation": creation,
            "measurements": measurements,
            "assigned_location": _assignment_location(state, state.get("assignments", {}).get(lot_id)),
            "recycling_receipt": ledger["events"].get(row.get("recycling_receipt_id")),
            "location_events": [ledger["events"][ref] for ref in row.get("location_event_ids", [])],
            "upstream": upstream,
            "downstream": related_lots(ledger["edges"], lot_id),
        }

    def recycling_handoffs(self, lot_id):
        """Return historical departures plus the current one for this exact lot."""
        lot_id = _lot_ref(lot_id)
        ledger = _ledger(self.store._read())
        lot = ledger["lots"].get(lot_id)
        if lot is None:
            return []
        rows = []
        for reference in lot.get("return_ids", []):
            returned = ledger["events"][reference]
            departure = ledger["events"][returned["departure"]]
            rows.append({**departure, "returned": True})
        if lot.get("handoff_id"):
            rows.append({**ledger["events"][lot["handoff_id"]], "returned": False})
        return rows

    def recycler_visits_between(self, first_day, last_day):
        """Read actual departures for an inclusive UTC date range."""
        ledger = _ledger(self.store._read())
        returned = {row["departure"] for row in ledger["events"].values()
                    if row["kind"] == "recycling-return"}
        for row in ledger["events"].values():
            if row["kind"] != "recycling-handoff":
                continue
            if first_day <= row["at"][:10] <= last_day:
                yield {**row, "returned": row["event_id"] in returned}

    def has_lot(self, lot_id):
        """Check exact inventory identity without materializing the timeline."""
        return bool(self.registered_lots((lot_id,)))

    def registered_lots(self, lot_ids):
        candidates = {_lot_ref(lot_id) for lot_id in lot_ids}
        return candidates.intersection(_ledger(self.store._read())["lots"]) if candidates else set()

    def receipt_family(self, lot_id, *, limit=128):
        """Read a bounded, single-receipt family from the canonical split events.

        A contradictory or oversized family is not safe for a partial
        financial reconciliation. Don't fall back to labels or to a subset.
        This is an internal read; callers must apply their own permissions.
        """
        lot_id = _lot_ref(lot_id)
        if type(limit) is not int or not 1 <= limit <= 1024:
            raise ValueError("Invalid receipt family limit")
        ledger = _ledger(self.store._read())
        lots, events = ledger["lots"], ledger["events"]
        root = lots.get(lot_id)
        receipt_id = root.get("created_by_event") if isinstance(root, dict) else None
        receipt = events.get(receipt_id) if isinstance(receipt_id, str) else None
        if not isinstance(receipt, dict) or receipt.get("kind") != "receipt" or receipt.get("lot_id") != lot_id:
            raise ValueError("A confirmed receipt is required")

        family, pending = {lot_id}, [lot_id]
        while pending:
            parent = pending.pop()
            if "spent_by" not in lots[parent]:
                raise ValueError("Invalid receipt lot state")
            split_id = lots[parent]["spent_by"]
            if split_id is None:
                continue
            split = events.get(split_id) if isinstance(split_id, str) else None
            if not isinstance(split, dict) or split.get("kind") != "split" or split.get("source") != parent:
                raise ValueError("Invalid receipt split history")
            outputs = split.get("outputs")
            if not isinstance(outputs, dict) or not outputs:
                raise ValueError("Invalid receipt split outputs")
            if len(family) + len(outputs) > limit:
                raise ReceiptFamilyLimit("Receipt family exceeds the reconciliation limit")
            for child in outputs:
                row = lots.get(_lot_ref(child))
                if child in family or not isinstance(row, dict) or row.get("created_by_event") != split_id:
                    raise ValueError("Contradictory receipt split history")
                family.add(child)
                pending.append(child)
        return (lot_id, *sorted(family - {lot_id}))

    def lineage(self, lot_id, *, upstream=False):
        ledger = _ledger(self.store._read())
        if _lot_ref(lot_id) not in ledger["lots"]:
            raise ValueError("Unknown lot")
        return related_lots(ledger["edges"], lot_id, upstream=upstream)
