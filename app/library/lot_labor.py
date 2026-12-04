"""Private attribution of existing project work; not an invoice or time writer."""

from datetime import datetime, timezone
import json
from uuid import UUID

from ..document_store import atomic_json_write
from ..file_lock import exclusive_file_lock
from ..lot_economics import BookedWork, Booking, Component, Eur


def _uuid(value):
    if not isinstance(value, str) or len(value) != 36 or str(UUID(value)) != value:
        raise ValueError("A canonical local identifier is required")
    return value


class LotLabor:
    """All commits take the TodoStore lock before the library lock.

    Callers must also enforce the admin gate. The source lookup separately
    applies existing task-list permissions under the actual user's identity.
    """

    def __init__(self, library, todo, objects):
        self.library, self.todo, self.objects = library, todo, objects
        self.path = library.directory / "labor-attribution.json"

    def _read(self):
        try:
            state = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        if not isinstance(state, dict):
            raise ValueError("Invalid labor attribution data")
        return state

    def _task_entries(self, project_id, task_id, actor):
        if not actor:
            raise ValueError("A signed-in source reader is required")
        tasks = [task for task in self.todo.project_tasks(project_id, actor) if task["task_id"] == task_id]
        if len(tasks) != 1:
            return []
        return tasks[0].get("time_entries", [])

    def time_page(self, project_id, task_id, page, *, actor):
        project_id, task_id = map(_uuid, (project_id, task_id))
        if type(page) is not int or not 1 <= page <= 400:
            raise ValueError("Invalid project time page")
        entries = self._task_entries(project_id, task_id, actor)
        offset = (page - 1) * 25
        choices = []
        for row in reversed(entries):
            if not isinstance(row, dict) or type(row.get("minutes")) is not int or not 1 <= row["minutes"] <= 1440:
                continue
            try:
                entry_id = _uuid(row.get("entry_id"))
            except ValueError:
                continue
            if offset:
                offset -= 1
                continue
            choices.append({"id": entry_id, "date": row.get("date"), "minutes": row["minutes"]})
            if len(choices) > 25:
                break
        return choices[:25], len(choices) > 25

    def _source(self, project_id, task_id, entry_id, actor):
        matching = [entry for entry in self._task_entries(project_id, task_id, actor)
                    if isinstance(entry, dict) and entry.get("entry_id") == entry_id]
        if len(matching) != 1:
            return None
        row = matching[0]
        if type(row.get("minutes")) is not int or not 1 <= row["minutes"] <= 1440:
            return None
        return {key: row.get(key) for key in ("minutes", "date", "created_at", "created_by")}

    def review(self, project_id, task_id, entry_id, *, actor):
        source = self._source(_uuid(project_id), _uuid(task_id), _uuid(entry_id), actor)
        if source is None:
            raise ValueError("Project time entry is unavailable")
        return source

    def handoff(self, lot_id, handoff_id):
        if not handoff_id:
            return None
        from .lot_movements import LotMovementLog
        handoff_id = _uuid(handoff_id)
        for departure in LotMovementLog(self.library).recycling_handoffs(lot_id):
            if departure["event_id"] == handoff_id:
                return departure
        raise ValueError("Departure is not recorded for this exact lot")

    def confirm(self, lot_id, project_id, task_id, entry_id, *, actor, reviewed, hourly_cents, handoff_id=""):
        lot_id, project_id, task_id, entry_id = map(_uuid, (lot_id, project_id, task_id, entry_id))
        if self.objects.object(lot_id)["object_id"] != lot_id:
            raise ValueError("Unknown inventory object")
        if type(hourly_cents) is not int or not 0 <= hourly_cents <= 10_000_000:
            raise ValueError("Invalid reviewed hourly rate")
        with exclusive_file_lock(self.todo.lock):
            current = self.review(project_id, task_id, entry_id, actor=actor)
            if current != reviewed:
                raise ValueError("Project time entry changed since review")
            with exclusive_file_lock(self.library.lock_path):
                state = self._read()
                old = state.get(entry_id)
                departure = self.handoff(lot_id, handoff_id)
                agreed = {
                    "lot_id": lot_id, "project_id": project_id, "task_id": task_id, "entry_id": entry_id,
                    "source": current, "confirmed_by": actor, "hourly_cents": hourly_cents,
                    "rate_basis": "entered-at-attribution",
                }
                if departure:
                    agreed["handoff_id"] = departure["event_id"]
                if old is not None:
                    if (old.get("handoff_id", "") != agreed.get("handoff_id", "")
                            or any(old.get(key) != value for key, value in agreed.items())):
                        raise ValueError("Project entry is already attributed")
                    return old
                agreed["confirmed_at"] = datetime.now(timezone.utc).isoformat()
                state[entry_id] = agreed
                atomic_json_write(self.path, state)
                return agreed

    def confirm_correction(self, lot_id, entry_id, correction_id, *, actor, reviewed, expected_revision):
        lot_id, entry_id, correction_id = map(_uuid, (lot_id, entry_id, correction_id))
        if self.objects.object(lot_id)["object_id"] != lot_id:
            raise ValueError("Unknown inventory object")
        with exclusive_file_lock(self.todo.lock), exclusive_file_lock(self.library.lock_path):
            state = self._read()
            record = state.get(entry_id)
            if record is None or record["lot_id"] != lot_id:
                raise ValueError("Unknown lot attribution")
            source = self.review(record["project_id"], record["task_id"], entry_id, actor=actor)
            if source != reviewed:
                raise ValueError("Project time entry changed since review")
            revisions = record.setdefault("revisions", [])
            for previous in revisions:
                if previous["id"] == correction_id:
                    if (previous["actor"], previous["source"], previous["base"]) == (
                        actor, reviewed, expected_revision,
                    ):
                        return previous
                    raise ValueError("Correction ID is already in use")
            latest = revisions[-1]["source"] if revisions else record["source"]
            if type(expected_revision) is not int or len(revisions) != expected_revision:
                raise ValueError("Lot attribution changed since review")
            if source == latest or any(source[key] != latest[key] for key in ("date", "created_at", "created_by")):
                raise ValueError("Only a reviewed duration correction is supported")
            rate = Eur(record["hourly_cents"])
            correction = {"id": correction_id, "actor": actor, "source": source, "base": expected_revision,
                          "at": datetime.now(timezone.utc).isoformat(),
                          "delta_cents": (BookedWork(source["minutes"], rate).cost() -
                                          BookedWork(latest["minutes"], rate).cost()).cents}
            revisions.append(correction)
            atomic_json_write(self.path, state)
            return correction

    def for_lot(self, lot_id, *, actor):
        """Show unresolved sources separately; never turn a missing source into zero."""
        if not actor:
            raise ValueError("A signed-in source reader is required")
        lot_id = _uuid(lot_id)
        rows = []
        for record in self._read().values():
            if record["lot_id"] != lot_id:
                continue
            visible_handoff = {"handoff_id": record["handoff_id"]} if record.get("handoff_id") else {}
            current = self._source(record["project_id"], record["task_id"], record["entry_id"], actor)
            if current is None:
                rows.append({"status": "source-unavailable", **visible_handoff})
                continue
            revisions = record.get("revisions", [])
            latest = revisions[-1]["source"] if revisions else record["source"]
            booking = Booking(booking_id=record["entry_id"], component=Component.LABOR,
                              work=BookedWork(latest["minutes"], Eur(record["hourly_cents"])))
            rows.append({"status": "confirmed" if current == latest else "source-changed",
                         "record": record, "booking": booking,
                         "current_minutes": current["minutes"], **visible_handoff})
        return rows
