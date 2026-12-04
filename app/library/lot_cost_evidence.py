"""One reviewed whole-document amount per linked document, in either direction."""

from datetime import datetime, timezone
import json
import re

from ..document_store import atomic_json_write
from ..document_transfer_access import transferable
from ..file_lock import exclusive_file_lock
from ..lot_economics import Booking, Component, Eur
from .lot_labor import _uuid
from .lot_movements import LotMovementLog


COST_KINDS = {"procurement": Component.PROCUREMENT, "processing": Component.DIRECT}
RECYCLER_PROCEEDS = "recycler_proceeds"
DOCUMENT_KINDS = {**COST_KINDS, RECYCLER_PROCEEDS: Component.REVENUE}
SHA256 = re.compile(r"[a-f0-9]{64}")


class LotCostEvidence:
    """Retains reviewed internal amounts; never creates invoices or payments."""

    def __init__(self, library, objects, documents):
        self.library = library
        self.objects = objects
        self.documents = documents
        self.path = library.directory / "cost-attribution.json"

    def _read(self):
        try:
            records = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        if not isinstance(records, dict):
            raise ValueError("Cost evidence is unreadable")
        return records

    def source(self, lot_id, document_id):
        """Use the signed-in document catalogue lookup; never resolve a raw path."""
        lot_id = _uuid(lot_id)
        if not isinstance(document_id, str) or not 1 <= len(document_id) <= 96:
            raise ValueError("Evidence unavailable")
        item = self.objects.object(lot_id)
        if document_id not in item.get("document_ids", ()):
            raise ValueError("Evidence unavailable")
        document = self.documents.get_document(document_id)
        if (document.get("document_id") != document_id or not transferable(document)
                or not SHA256.fullmatch(document.get("sha256") or "")):
            raise ValueError("Evidence unavailable")
        return document

    def handoff(self, lot_id, handoff_id, category):
        if not handoff_id:
            return None
        handoff_id = _uuid(handoff_id)
        if category not in {"processing", RECYCLER_PROCEEDS}:
            raise ValueError("This evidence type does not belong to a recycler visit")
        for departure in LotMovementLog(self.library).recycling_handoffs(lot_id):
            if departure["event_id"] == handoff_id:
                return departure
        raise ValueError("Departure is not recorded for this exact lot")

    def confirm(self, lot_id, document_id, *, category, cents, actor, digest, handoff_id=""):
        self._validate_amount(actor, category, cents)
        self.library.directory.mkdir(parents=True, exist_ok=True)
        with exclusive_file_lock(self.library.lock_path):
            source = self.source(lot_id, document_id)
            if source["sha256"] != digest:
                raise ValueError("Evidence changed")
            handoff = self.handoff(lot_id, handoff_id, category)
            records = self._read()
            snapshot = {"lot_id": lot_id, "document_id": document_id, "digest": digest,
                        "category": category, "net_cents": cents, "actor": actor}
            if handoff:
                snapshot["handoff_id"] = handoff["event_id"]
            if document_id in records:
                old = records[document_id]
                if (old.get("handoff_id", "") != snapshot.get("handoff_id", "")
                        or not all(old.get(key) == value for key, value in snapshot.items())):
                    raise ValueError("Document already attributed to a lot")
                return old
            snapshot["at"] = datetime.now(timezone.utc).isoformat()
            records[document_id] = snapshot
            atomic_json_write(self.path, records)
            return snapshot

    @staticmethod
    def _validate_amount(actor, category, cents):
        if not actor or category not in DOCUMENT_KINDS or type(cents) is not int or not 0 <= cents < 10**12:
            raise ValueError("Invalid reviewed document amount")

    @staticmethod
    def same_direction(previous, requested):
        return (previous == RECYCLER_PROCEEDS) == (requested == RECYCLER_PROCEEDS)

    def _checked_record(self, lot_id, document_id, digest, records):
        source = self.source(lot_id, document_id)
        record = records.get(document_id)
        if not record or record["lot_id"] != lot_id or source["sha256"] != digest or record["digest"] != digest:
            raise ValueError("Previously confirmed evidence unavailable")
        return record

    @staticmethod
    def _effective(record):
        return record.get("corrections", [])[-1] if record.get("corrections") else record

    def correction_preview(self, lot_id, document_id, digest):
        record = self._checked_record(lot_id, document_id, digest, self._read())
        effective = self._effective(record)
        return len(record.get("corrections", [])), effective["category"], effective["net_cents"]

    def confirm_correction(self, lot_id, document_id, *, category, cents, actor, digest, revision, revision_id):
        _uuid(revision_id)
        self._validate_amount(actor, category, cents)
        self.library.directory.mkdir(parents=True, exist_ok=True)
        with exclusive_file_lock(self.library.lock_path):
            records = self._read()
            record = self._checked_record(lot_id, document_id, digest, records)
            history = record.setdefault("corrections", [])
            item = {"id": revision_id, "category": category, "net_cents": cents, "actor": actor}
            for previous in history:
                if previous["id"] == revision_id:
                    if any(previous[key] != value for key, value in item.items()):
                        raise ValueError("Conflicting revision")
                    return
            current = self._effective(record)
            self.handoff(lot_id, record.get("handoff_id", ""), category)
            if not self.same_direction(current["category"], category):
                raise ValueError("A correction must keep the original direction")
            if revision != len(history) or (category, cents) == (current["category"], current["net_cents"]):
                raise ValueError("Cost evidence revision changed or no correction")
            item["at"] = datetime.now(timezone.utc).isoformat()
            history.append(item)
            atomic_json_write(self.path, records)

    def for_lot(self, lot_id):
        lot_id = _uuid(lot_id)
        for record in self._read().values():
            if record["lot_id"] != lot_id:
                continue
            effective = self._effective(record)
            unavailable = {"status": "unavailable", "proceeds": effective["category"] == RECYCLER_PROCEEDS,
                           "handoff_id": record.get("handoff_id", ""), "bucket": effective["category"]}
            try:
                source = self.source(lot_id, record["document_id"])
            except ValueError:
                yield unavailable
                continue
            if source["sha256"] != record["digest"]:
                yield unavailable
                continue
            yield {"status": "confirmed", "record": record, "effective": effective, "source": source,
                   "booking": Booking(booking_id=f"cost:{record['document_id']}",
                                      component=DOCUMENT_KINDS[effective["category"]],
                                      amount=Eur(effective["net_cents"]))}
