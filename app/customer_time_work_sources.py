"""Resolve authoritative, completed VTODO time records for a customer time account.

This path never creates an invoice or mutates a task. Source allocation shares
project billing's lock with grouping and draft/final invoice publication.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections import Counter
from datetime import date
from pathlib import Path

from .contact_store import ContactStore
from .customer_time_account import CustomerTimeAccountStore, TimeAccountError
from .document_store import CONTROL_DIR
from .file_lock import exclusive_file_lock
from .project_store import ProjectStore
from .todo_store import TodoStore


def _read_object(path: Path, default: dict | None = None) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        if default is not None:
            return default
        raise TimeAccountError("unavailable") from exc
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise TimeAccountError("unavailable") from exc
    if not isinstance(data, dict):
        raise TimeAccountError("unavailable")
    return data


def _rows(data: dict, key: str) -> list[dict]:
    rows = data.get(key)
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise TimeAccountError("unavailable")
    return rows


def _project_and_invoice_claims(root: Path, *, include_active_groups: bool = True, exclude_invoice_id: str = "") -> tuple[dict, set[str]]:
    """Read reservations strictly; corrupt provenance is not an empty invoice list."""
    projects = _rows(_read_object(ProjectStore(root).path, {"projects": []}), "projects")
    project_by_id, groups, blocked = {}, {}, set()
    for project in projects:
        project_id = project.get("project_id")
        if not isinstance(project_id, str) or not project_id or project_id in project_by_id:
            raise TimeAccountError("unavailable")
        project_by_id[project_id] = project
        for group in _rows(project, "time_groups") if "time_groups" in project else []:
            ids = group.get("entry_ids")
            group_id = group.get("group_id")
            if not isinstance(group_id, str) or not isinstance(ids, list) or not all(isinstance(x, str) for x in ids):
                raise TimeAccountError("unavailable")
            if (project_id, group_id) in groups:
                raise TimeAccountError("unavailable")
            groups[(project_id, group_id)] = set(ids)
            if include_active_groups and group.get("status", "open") != "cancelled":
                blocked.update(ids)
    invoices = root / CONTROL_DIR / "invoices"
    # Drafts are reservations for this import too; final or corrected invoices
    # retain their original source references. Missing group evidence fails closed.
    try:
        paths = list(invoices.iterdir()) if invoices.exists() else []
    except OSError as exc:
        raise TimeAccountError("unavailable") from exc
    canonical = {path.name for path in paths if re.fullmatch(r"[A-Za-z0-9_-]{1,100}\.json", path.name)}
    from .invoice_draft_archive import archived_draft, has_publication_artifact
    for path in paths:
        artifact = re.fullmatch(r"([A-Za-z0-9_-]{1,100})\.(?:snapshot|einvoice-protocol)\.json", path.name)
        if artifact:
            # Snapshots omit Work references; the canonical invoice is required.
            if artifact[1] + ".json" not in canonical:
                raise TimeAccountError("unavailable")
            continue
        if path.name not in canonical:
            continue
        invoice = _read_object(path)
        try:
            discarded = archived_draft(invoice, path.stem)
            if discarded is not None:
                if has_publication_artifact(path):
                    raise ValueError("unexpected archive artifact")
                continue
        except (ValueError, TypeError, AttributeError) as exc:
            raise TimeAccountError("unavailable") from exc
        if invoice.get("invoice_id") != path.stem:
            raise TimeAccountError("unavailable")
        lines = _rows(invoice, "lines")
        if exclude_invoice_id and invoice["invoice_id"] == exclude_invoice_id:
            continue
        for line in lines:
            if line.get("project_source_type") == "time_entry":
                if not isinstance(line.get("project_source_id"), str) or not line["project_source_id"]:
                    raise TimeAccountError("unavailable")
                blocked.add(line["project_source_id"])
            elif line.get("project_source_type") == "time_group":
                key = (line.get("project_id"), line.get("project_source_id"))
                if key not in groups:
                    raise TimeAccountError("unavailable")
                blocked.update(groups[key])
    return project_by_id, blocked


def active_group_work_ids(root: Path) -> set[str]:
    """Active groups bind constituent IDs even if a task's project was changed."""
    projects, _ = _project_and_invoice_claims(root)
    return {entry_id for project in projects.values() for group in project.get("time_groups", [])
            if group.get("status", "open") != "cancelled" for entry_id in group["entry_ids"]}


def invoice_claimed_work_ids(root: Path, exclude_invoice_id: str = "") -> set[str]:
    """Opaque constituent UUIDs reserved by any other persisted invoice draft or issued invoice."""
    return _project_and_invoice_claims(root, include_active_groups=False, exclude_invoice_id=exclude_invoice_id)[1]


def _canonical_entry(entry: dict, month: str) -> bool:
    try:
        entry_id, day, minutes = entry["entry_id"], entry["date"], entry["minutes"]
        return (str(uuid.UUID(entry_id)) == entry_id and date.fromisoformat(day).isoformat() == day
                and day[:7] == month and type(minutes) is int and 1 <= minutes <= 1440)
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def billing_entry_counts(root: Path) -> Counter:
    """Strictly inspect opaque IDs; never treat damaged VTODO authority as legacy data."""
    data = _read_object(TodoStore(root).path, {"items": [], "lists": []})
    if "lists" in data:
        _rows(data, "lists")
    counts = Counter()
    for task in _rows(data, "items"):
        for entry in _rows(task, "time_entries") if "time_entries" in task else []:
            entry_id = entry.get("entry_id")
            if not isinstance(entry_id, str) or not entry_id:
                raise TimeAccountError("unavailable")
            counts[entry_id] += 1
    return counts


def work_candidates(root: Path, contact_id: str, month: str, actor: str) -> list[dict]:
    """Only source-visible tasks explicitly assigned to this contact, ungrouped."""
    projects, blocked = _project_and_invoice_claims(root)
    blocked.update(CustomerTimeAccountStore(root).reserved_work_ids())
    todos = TodoStore(root)
    # This unfiltered pass only counts opaque IDs server-side, never returns a
    # title, owner, or reference to a task the actor cannot read.
    counts = billing_entry_counts(root)
    visible_lists = {row["list_id"] for row in todos.lists(actor)}
    result = []
    for task in todos.items(actor, contact_id=contact_id):
        if task.get("list_id") not in visible_lists:
            continue
        project_id = task.get("project_id")
        project = projects.get(project_id)
        if task.get("status") != "completed" or not project or project.get("status") == "cancelled":
            continue
        for entry in task.get("time_entries", []):
            if not isinstance(entry, dict) or not _canonical_entry(entry, month):
                continue
            entry_id = entry["entry_id"]
            if entry_id in blocked or counts[entry_id] != 1:
                continue
            source = {"entry_id": entry_id, "task_id": task["id"], "project_id": project_id,
                      "contact_id": contact_id, "date": entry["date"], "minutes": entry["minutes"],
                      "task_title": task["title"], "project_title": project["title"]}
            # Detect changes between displaying and confirming. Not an auth token;
            # source permissions and current values are checked again on POST.
            fingerprint = hashlib.sha256(json.dumps(source, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            result.append({**source, "selection": f"{entry_id}:{fingerprint}"})
    return sorted(result, key=lambda row: (row["date"], row["project_title"], row["task_title"], row["entry_id"]))


def import_work_source(root: Path, contact_id: str, month: str, selection: str, description: str, actor: str) -> None:
    if len(selection) != 101:
        raise TimeAccountError("source")
    todos = TodoStore(root)
    # Shared lock order: project billing -> VTODO -> project records -> time ledger.
    # A draft/group/final invoice cannot claim the same source between check and booking.
    with (exclusive_file_lock(root / CONTROL_DIR / ".project-billing.lock"), exclusive_file_lock(todos.lock),
          exclusive_file_lock(root / CONTROL_DIR / ".projects-write.lock")):
        source = next((row for row in work_candidates(root, contact_id, month, actor)
                       if row["selection"] == selection), None)
        if source is None:
            raise TimeAccountError("source")
        CustomerTimeAccountStore(root).book_work_entry(contact_id, month=month, source=source,
                                                       description=description, actor=actor)


def assert_work_unclaimed(root: Path, invoice_row: dict) -> None:
    """Reject explicit Work references to claimed entries before writing a draft."""
    lines = [line for line in invoice_row.get("lines", []) if line.get("project_id")]
    if not lines:
        return
    reserved = CustomerTimeAccountStore(root).reserved_work_ids()
    if not reserved:
        return
    store = ProjectStore(root)
    for line in lines:
        source_id = line.get("project_source_id")
        if line.get("project_source_type") == "time_entry" and source_id in reserved:
            raise ValueError("Work-Zeit wurde bereits einem Vertragszeitkonto zugeordnet.")
        if line.get("project_source_type") == "time_group":
            project = store.project(line["project_id"])
            group = next((g for g in project.get("time_groups", []) if g.get("group_id") == source_id), None)
            if group is None or reserved.intersection(group.get("entry_ids", [])):
                raise ValueError("Work-Gruppe nicht verfügbar oder bereits einem Vertragszeitkonto zugeordnet.")


def task_edit_contact_values(root: Path, values: dict, actor: str, current_contact_id: str = "") -> dict:
    """Normalize custom and raw task customer fields under the same authorization."""
    values = dict(values)
    raw = values.pop("contact_id", None)
    selected = values.pop("account_contact_id", None)
    if selected == "__unchanged__":
        if raw is not None:
            raise ValueError("Widersprüchliche Kontaktzuordnung.")
        return values
    if selected is not None and raw is not None and selected != raw:
        raise ValueError("Widersprüchliche Kontaktzuordnung.")
    target = raw if selected is None else selected
    if target is None or target == current_contact_id:
        return values
    from flask import g
    from .access_control import has_feature
    contacts = ContactStore(root)
    if (not has_feature(g.user, "contacts")
            or (current_contact_id and not contacts.can_manage(current_contact_id, actor))
            or (target and not contacts.can_manage(target, actor))):
        raise ValueError("Kontaktzuordnung nicht verfügbar oder nicht berechtigt.")
    return {**values, "contact_id": target}


def update_task_with_contact_guard(root: Path, item_id: str, values: dict, actor: str) -> dict:
    return TodoStore(root).update(item_id, values, actor, contact_guard=lambda current, proposed: task_edit_contact_values(
        root, proposed, actor, str(current.get("contact_id") or "")))
