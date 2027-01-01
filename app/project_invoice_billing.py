"""Invoice-facing work sources; expand grouped entries for duplicate detection."""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from .project_store import ProjectStore


def billed_sources(root: Path, rows, exclude_invoice_id: str = "") -> set[tuple[str, str, str]]:
    """Treat an issued group and its constituent entries as one billed service."""
    billed = {
        (str(line["project_id"]), str(line["project_source_type"]), str(line["project_source_id"]))
        for row in rows
        if row.get("invoice_id") != exclude_invoice_id and row.get("status") != "draft" and row.get("document_id")
        for line in row.get("lines", [])
        if all(line.get(key) for key in ("project_id", "project_source_type", "project_source_id"))
    }
    # Keep historical group IDs even if a project has since been deleted.
    for project in ProjectStore(root).projects() if billed else []:
        project_id = project["project_id"]
        for group in project.get("time_groups", []):
            ref = (project_id, "time_group", group["group_id"])
            entries = {(project_id, "time_entry", entry_id) for entry_id in group.get("entry_ids", [])}
            if ref in billed:
                billed.update(entries)
            if entries & billed:
                billed.add(ref)
    return billed


def invoice_candidates(root: Path, actor: str, billed: set, quantity_quantum: Decimal, project_id: str = "", *, contact_id: str | None = None) -> list[dict]:
    from .customer_time_work_sources import billing_entry_counts, invoice_claimed_work_ids
    billing_entry_counts(root)
    invoice_claimed_work_ids(root)
    items = []
    store = ProjectStore(root)
    for project in store.projects():
        if project.get("status") == "cancelled" or (project_id and project["project_id"] != project_id):
            continue
        projection = store.billing_projection(project["project_id"], actor, contact_id=contact_id)
        if projection.get("reservation_unavailable"):
            from .customer_time_account import TimeAccountError
            raise TimeAccountError("unavailable")
        for line in projection["lines"]:
            ref = (project["project_id"], str(line["source_type"]), str(line["source_id"]))
            if ref in billed:
                continue
            minutes = int(line["minutes"])
            quantity = (Decimal(minutes) / Decimal(60)).quantize(quantity_quantum).normalize()
            items.append({
                "project_id": project["project_id"], "project_title": project["title"],
                "source_type": line["source_type"], "source_id": line["source_id"],
                "description": line["description"], "minutes": minutes,
                "quantity": format(quantity, "f"), "unit": "HUR",
                "category": "", "net_price": "", "vat_rate": "19",
            })
    return items


def invoice_candidates_response(root: Path, actor: str, quantity_quantum: Decimal):
    from flask import abort, g, jsonify, request
    from .access_control import has_feature
    from .contact_store import ContactStore
    from .customer_time_account import TimeAccountError

    if not has_feature(g.user, "projects"):
        abort(403)
    contact_id = request.args.get("contact_id", "")
    if contact_id and not ContactStore(root).can_manage(contact_id, actor):
        abort(403)
    headers = {"Cache-Control": "private, no-store"}
    try:
        # Projection checks canonical draft/final invoice claims including groups.
        items = invoice_candidates(root, actor, set(), quantity_quantum,
                                   request.args.get("project_id", ""), contact_id=contact_id)
    except TimeAccountError:
        return jsonify({"error": "Abrechnungsquellen nicht verfügbar"}), 503, headers
    return jsonify({"items": items}), 200, headers
