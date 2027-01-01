"""Project files with tasks, dependencies and evidence links."""
from __future__ import annotations

import json
import re
import uuid
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any

from .customer_time_account import CustomerTimeAccountStore, TimeAccountError
from .document_store import CONTROL_DIR, atomic_json_write, utc_now
from .file_lock import exclusive_file_lock
from .revision_history import RevisionHistory
from .v3_activity import emit_activity_best_effort


PROJECT_STATES = {"open", "active", "waiting", "completed", "cancelled"}
TASK_STATES = {"open", "in_progress", "waiting", "completed", "cancelled"}


class ProjectStore:
    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser().resolve()
        self.control = self.root / CONTROL_DIR
        self.path = self.control / "projects.json"
        self.history = RevisionHistory(self.root)

    def initialize(self) -> None:
        self.control.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            atomic_json_write(self.path, {"projects": []})

    def projects(self) -> list[dict[str, Any]]:
        self.initialize()
        return sorted(self._read()["projects"], key=lambda item: item.get("updated_at", ""), reverse=True)

    def project(self, project_id: str) -> dict[str, Any]:
        project = next((item for item in self.projects() if item.get("project_id") == project_id), None)
        if project is None:
            raise ValueError("unknown project")
        return project

    def create_project(self, values: dict[str, Any], actor: str) -> dict[str, Any]:
        self._require(actor, values.get("title", ""), "project title")
        now = utc_now()
        project = {
            "project_id": str(uuid.uuid4()), "title": str(values["title"]).strip(),
            "description": str(values.get("description", "")).strip(), "location": str(values.get("location", "")).strip(),
            "status": self._state(values.get("status"), PROJECT_STATES, "open"),
            "planned_start": str(values.get("planned_start", "")).strip(), "planned_end": str(values.get("planned_end", "")).strip(),
            "resources": self._values(values.get("resources")),
            "repository_path": self._repository_path(values.get("repository_path", "")),
            "notes": [], "links": [], "document_ids": [], "tasks": [],
            "time_groups": [],
            "created_at": now, "created_by": actor, "updated_at": now, "updated_by": actor,
        }
        self._write_change(project, actor, "project_created")
        emit_activity_best_effort(self.root, "project.created", actor, entity_type="project", entity_id=project["project_id"], source="project_store")
        return project

    def update_project(self, project_id: str, values: dict[str, Any], actor: str) -> dict[str, Any]:
        project = self.project(project_id)
        self._require(actor, values.get("title", ""), "project title")
        project.update({"title": str(values["title"]).strip(), "description": str(values.get("description", "")).strip(),
                        "location": str(values.get("location", "")).strip(), "status": self._state(values.get("status"), PROJECT_STATES, "open"),
                        "planned_start": str(values.get("planned_start", "")).strip(), "planned_end": str(values.get("planned_end", "")).strip(),
                        "resources": self._values(values.get("resources")),
                        "repository_path": self._repository_path(values.get("repository_path", project.get("repository_path", ""))),
                        "updated_at": utc_now(), "updated_by": actor})
        self._write_change(project, actor, "project_updated")
        return project

    def add_task(self, project_id: str, values: dict[str, Any], actor: str) -> dict[str, Any]:
        project = self.project(project_id)
        self._require(actor, values.get("title", ""), "task title")
        predecessors = self._values(values.get("predecessors"))
        existing = {task["task_id"] for task in project["tasks"]}
        if not set(predecessors) <= existing:
            raise ValueError("unknown task dependency")
        task = {"task_id": str(uuid.uuid4()), "title": str(values["title"]).strip(), "description": str(values.get("description", "")).strip(),
                "status": self._state(values.get("status"), TASK_STATES, "open"), "planned_start": str(values.get("planned_start", "")).strip(),
                "planned_end": str(values.get("planned_end", "")).strip(), "resources": self._values(values.get("resources")),
                "predecessors": predecessors, "result": str(values.get("result", "")).strip(), "document_ids": [], "links": [], "notes": [], "time_entries": [],
                "created_at": utc_now(), "created_by": actor, "updated_at": utc_now(), "updated_by": actor}
        project["tasks"].append(task)
        self._touch(project, actor); self._write_change(project, actor, "project_task_created")
        return task

    def book_time(self, project_id: str, task_id: str, entry_date: str, hours: Any, note: str, actor: str, minute_part: Any = None) -> dict[str, Any]:
        project = self.project(project_id); task = self._task(project, task_id)
        self._require(actor, entry_date, "entry date")
        try:
            booked_date = date.fromisoformat(str(entry_date)).isoformat()
            minutes = self._duration_minutes(hours, minute_part)
        except (TypeError, ValueError):
            raise ValueError("date and duration are invalid")
        if not 1 <= minutes <= 24 * 60:
            raise ValueError("duration must be between one minute and 24 hours")
        entry = {"entry_id": str(uuid.uuid4()), "date": booked_date, "minutes": minutes, "note": str(note).strip(), "created_at": utc_now(), "created_by": actor}
        task.setdefault("time_entries", []).append(entry)
        task["updated_at"] = utc_now(); task["updated_by"] = actor
        self._touch(project, actor); self._write_change(project, actor, "project_task_time_booked")
        return entry

    def create_time_group(self, project_id: str, values: dict[str, Any], actor: str, tasks: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """Combine time entries into one billable line without losing evidence."""
        with exclusive_file_lock(self.control / ".project-billing.lock"):
            if set(self._values(values.get("entry_ids"))) & CustomerTimeAccountStore(self.root).reserved_work_ids():
                raise ValueError("a selected time entry is assigned to a service-time account")
            return self._create_time_group(project_id, values, actor, tasks)

    def _create_time_group(self, project_id: str, values: dict[str, Any], actor: str, tasks: list[dict[str, Any]] | None) -> dict[str, Any]:
        from .customer_time_work_sources import active_group_work_ids, billing_entry_counts, invoice_claimed_work_ids

        counts = billing_entry_counts(self.root)
        project = self.project(project_id)
        self._require(actor, values.get("title", ""), "group title")
        self._require(actor, values.get("invoice_text", ""), "invoice text")
        entry_ids = self._values(values.get("entry_ids"))
        if tasks is None:
            from .todo_store import TodoStore
            tasks = TodoStore(self.root).project_billing_tasks(project, actor)
        local_counts = Counter(entry["entry_id"] for task in tasks for entry in task.get("time_entries", []))
        entries = {
            entry["entry_id"]: (task, entry)
            for task in tasks
            for entry in task.get("time_entries", [])
            if local_counts[entry["entry_id"]] == 1 and counts[entry["entry_id"]] <= 1
        }
        if not entry_ids or not set(entry_ids) <= set(entries):
            raise ValueError("choose at least one valid time entry")
        if any(entries[entry_id][0].get("status") != "completed" for entry_id in entry_ids):
            raise ValueError("time entries can only be grouped after their task is completed")
        customer_ids = {entries[entry_id][0].get("contact_id") for entry_id in entry_ids
                        if entries[entry_id][0].get("contact_id")}
        if len(customer_ids) > 1:
            raise ValueError("Work-Zeiten verschiedener Kunden dürfen nicht in dieselbe Abrechnungsgruppe.")
        already_grouped = {
            entry_id
            for group in project.get("time_groups", [])
            if group.get("status", "open") != "cancelled"
            for entry_id in group.get("entry_ids", [])
        }
        if set(entry_ids) & (already_grouped | active_group_work_ids(self.root)):
            raise ValueError("a time entry can only belong to one active billing group")
        if set(entry_ids) & invoice_claimed_work_ids(self.root):
            raise ValueError("an already invoiced or reserved time entry cannot be grouped")
        minutes = self._duration_minutes(values.get("hours", ""), values.get("minutes"))
        if not 1 <= minutes <= 24 * 60:
            raise ValueError("billable duration must be between one minute and 24 hours")
        now = utc_now()
        group = {
            "group_id": str(uuid.uuid4()),
            "title": str(values["title"]).strip(),
            "invoice_text": str(values["invoice_text"]).strip(),
            "billable_minutes": minutes,
            "entry_ids": entry_ids,
            "status": "open",
            "created_at": now,
            "created_by": actor,
            "updated_at": now,
            "updated_by": actor,
        }
        project.setdefault("time_groups", []).append(group)
        self._touch(project, actor)
        self._write_change(project, actor, "project_time_group_created")
        return group

    def available_time_group_entries(self, project_id: str, tasks: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        """Return completed, not-yet-grouped entries for the group form."""
        project = self.project(project_id)
        grouped = {
            entry_id
            for group in project.get("time_groups", [])
            if group.get("status", "open") != "cancelled"
            for entry_id in group.get("entry_ids", [])
        }
        try:
            from .customer_time_work_sources import active_group_work_ids, billing_entry_counts, invoice_claimed_work_ids
            counts = billing_entry_counts(self.root)
            grouped.update(active_group_work_ids(self.root))
            grouped.update(CustomerTimeAccountStore(self.root).reserved_work_ids())
            grouped.update(invoice_claimed_work_ids(self.root))
        except TimeAccountError:
            return []
        tasks = tasks if tasks is not None else project.get("tasks", [])
        local_counts = Counter(entry["entry_id"] for task in tasks for entry in task.get("time_entries", []))
        return [
            {**entry, "task_id": task["task_id"], "task_title": task["title"]}
            for task in tasks
            if task.get("status") == "completed"
            for entry in task.get("time_entries", [])
            if entry.get("entry_id") not in grouped and local_counts[entry["entry_id"]] == 1
            and counts[entry["entry_id"]] <= 1
        ]

    def billing_projection(self, project_id: str, actor: str, tasks: list[dict[str, Any]] | None = None, *,
                           contact_id: str | None = None, exclude_invoice_id: str = "") -> dict[str, Any]:
        """Return invoice-safe lines and creator-only group evidence separately."""
        self._require(actor, project_id, "project")
        project = self.project(project_id)
        from .customer_time_work_sources import billing_entry_counts
        try:
            all_counts = billing_entry_counts(self.root)
        except TimeAccountError:
            return {"project_id": project_id, "project_title": project["title"], "lines": [],
                    "private_groups": [], "reservation_unavailable": True}
        if tasks is None:
            from .todo_store import TodoStore
            tasks = TodoStore(self.root).project_billing_tasks(project, actor)
        # Count opaque IDs across current and deleted VTODOs without exposing
        # anyone else's task contents. Duplicate IDs are ambiguous billing sources.
        from .todo_store import TodoStore
        todos = TodoStore(self.root)
        visible_lists = {row["list_id"] for row in todos.lists(actor)}
        tasks = [task for task in tasks if not task.get("list_id") or task["list_id"] in visible_lists]
        local_counts = Counter(entry["entry_id"] for task in tasks for entry in task.get("time_entries", []))
        entries = {
            entry["entry_id"]: {**entry, "task_id": task["task_id"], "task_title": task["title"],
                                "task_status": task.get("status"), "contact_id": task.get("contact_id") or ""}
            for task in tasks
            for entry in task.get("time_entries", [])
            if local_counts[entry["entry_id"]] == 1 and all_counts[entry["entry_id"]] <= 1
        }
        try:
            from .customer_time_work_sources import active_group_work_ids, invoice_claimed_work_ids
            global_grouped = active_group_work_ids(self.root)
            reserved = CustomerTimeAccountStore(self.root).reserved_work_ids()
            reserved.update(invoice_claimed_work_ids(self.root, exclude_invoice_id))
        except TimeAccountError:
            return {"project_id": project_id, "project_title": project["title"], "lines": [],
                    "private_groups": [], "reservation_unavailable": True}
        def eligible(entry: dict) -> bool:
            return (entry["task_status"] == "completed" and
                    (contact_id is None or not entry["contact_id"] or entry["contact_id"] == contact_id))

        grouped: set[str] = set()
        lines = []
        private_groups = []
        incompatible_groups = 0
        for group in project.get("time_groups", []):
            if group.get("status", "open") == "cancelled":
                continue
            group_entries = set(group.get("entry_ids", []))
            grouped.update(group_entries)
            # Do not publish a group when the actor cannot read every constituent.
            if not group_entries or not group_entries <= entries.keys():
                continue
            group_contacts = {entries[entry_id]["contact_id"] for entry_id in group_entries
                              if entries[entry_id]["contact_id"]}
            incompatible = len(group_contacts) > 1
            if incompatible:
                incompatible_groups += 1
            if (not incompatible and not reserved.intersection(group_entries)
                    and all(eligible(entries[entry_id]) for entry_id in group_entries)):
                lines.append({
                    "source_type": "time_group", "source_id": group["group_id"],
                    "description": group["invoice_text"], "minutes": int(group["billable_minutes"]),
                })
            if group.get("created_by") == actor:
                private_groups.append({**group, "entries": [{key: value for key, value in entries[item].items() if key != "contact_id"}
                                                            for item in group.get("entry_ids", []) if item in entries]})
        for entry_id, entry in entries.items():
            if entry_id not in global_grouped and entry_id not in grouped and entry_id not in reserved and eligible(entry):
                description = f'{entry["task_title"]} ({entry["date"]})'
                lines.append({
                    "source_type": "time_entry", "source_id": entry_id,
                    "description": description, "minutes": int(entry["minutes"]),
                })
        return {"project_id": project_id, "project_title": project["title"],
                "lines": [] if project.get("status") == "cancelled" else lines, "private_groups": private_groups,
                "incompatible_groups": incompatible_groups}

    @staticmethod
    def _duration_minutes(hours: Any, minute_part: Any = None) -> int:
        """Parse separate hours/minutes, HH:MM, or legacy decimal hours exactly."""
        if minute_part is not None:
            hour_text, minute_text = str(hours).strip(), str(minute_part).strip()
            if not re.fullmatch(r"\d{1,2}", hour_text or "0") or not re.fullmatch(r"\d{1,2}", minute_text or "0"):
                raise ValueError("invalid duration")
            hour_value, minute_value = int(hour_text or 0), int(minute_text or 0)
            if minute_value > 59:
                raise ValueError("minutes must be between 0 and 59")
            return hour_value * 60 + minute_value
        text = str(hours).strip()
        match = re.fullmatch(r"(\d{1,2}):([0-5]\d)", text)
        if match:
            return int(match.group(1)) * 60 + int(match.group(2))
        return round(float(text.replace(",", ".")) * 60)

    def update_task(self, project_id: str, task_id: str, values: dict[str, Any], actor: str) -> dict[str, Any]:
        project = self.project(project_id); task = self._task(project, task_id)
        self._require(actor, values.get("title", ""), "task title")
        predecessors = self._values(values.get("predecessors")); existing = {item["task_id"] for item in project["tasks"]} - {task_id}
        if task_id in predecessors or not set(predecessors) <= existing: raise ValueError("invalid task dependency")
        task.update({"title": str(values["title"]).strip(), "description": str(values.get("description", "")).strip(),
                     "status": self._state(values.get("status"), TASK_STATES, "open"), "planned_start": str(values.get("planned_start", "")).strip(),
                     "planned_end": str(values.get("planned_end", "")).strip(), "resources": self._values(values.get("resources")),
                     "predecessors": predecessors, "result": str(values.get("result", "")).strip(), "updated_at": utc_now(), "updated_by": actor})
        self._touch(project, actor); self._write_change(project, actor, "project_task_updated")
        return task

    def add_note(self, project_id: str, text: str, actor: str, task_id: str = "") -> None:
        self._require(actor, text, "note")
        project = self.project(project_id); target = self._task(project, task_id) if task_id else project
        target["notes"].append({"text": text.strip(), "created_at": utc_now(), "created_by": actor})
        self._touch(project, actor); self._write_change(project, actor, "project_note_added")

    def add_link(self, project_id: str, url: str, label: str, actor: str, task_id: str = "") -> None:
        self._require(actor, url, "link")
        if not str(url).strip().startswith(("https://", "http://", "mailto:")): raise ValueError("link must start with https://, http:// or mailto:")
        project = self.project(project_id); target = self._task(project, task_id) if task_id else project
        target["links"].append({"url": str(url).strip(), "label": str(label).strip() or str(url).strip(), "created_at": utc_now(), "created_by": actor})
        self._touch(project, actor); self._write_change(project, actor, "project_link_added")

    def attach_document(self, project_id: str, document_id: str, actor: str, task_id: str = "") -> None:
        self._require(actor, document_id, "document")
        project = self.project(project_id); target = self._task(project, task_id) if task_id else project
        if document_id not in target["document_ids"]: target["document_ids"].append(document_id)
        self._touch(project, actor); self._write_change(project, actor, "project_document_attached")

    @staticmethod
    def _repository_path(value: Any) -> str:
        text = str(value or "").strip()
        if "\x00" in text or len(text) > 2048:
            raise ValueError("repository path is invalid")
        return text

    @staticmethod
    def _values(raw: Any) -> list[str]:
        if isinstance(raw, str): raw = raw.split(",")
        return list(dict.fromkeys(str(value).strip() for value in (raw or []) if str(value).strip()))

    @staticmethod
    def _state(value: Any, allowed: set[str], default: str) -> str:
        value = str(value or default).strip()
        if value not in allowed: raise ValueError("invalid status")
        return value

    @staticmethod
    def _require(actor: str, value: Any, label: str) -> None:
        if not str(actor).strip() or not str(value).strip(): raise ValueError(f"{label} is required")

    @staticmethod
    def _task(project: dict[str, Any], task_id: str) -> dict[str, Any]:
        task = next((item for item in project["tasks"] if item.get("task_id") == task_id), None)
        if task is None: raise ValueError("unknown project task")
        return task

    @staticmethod
    def _touch(project: dict[str, Any], actor: str) -> None:
        project["updated_at"] = utc_now(); project["updated_by"] = actor

    def _write_change(self, project: dict[str, Any], actor: str, action: str) -> None:
        with exclusive_file_lock(self.control / ".projects-write.lock"):
            data = self._read(); data["projects"] = [item for item in data["projects"] if item.get("project_id") != project["project_id"]] + [project]
            atomic_json_write(self.path, data); self.history.record(action, actor, "projects", project["project_id"], project)

    def _read(self) -> dict[str, Any]:
        self.initialize()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8")); return data if isinstance(data, dict) and isinstance(data.get("projects"), list) else {"projects": []}
        except (OSError, json.JSONDecodeError): return {"projects": []}
