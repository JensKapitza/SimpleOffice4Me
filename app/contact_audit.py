"""Permission-scoped contact audit and management views."""

from __future__ import annotations

from typing import Any

from flask import Blueprint, Response, abort, current_app, flash, g, redirect, render_template, request, url_for

from .auth import login_required
from .contact_management import ContactManagement
from .contact_store import ContactStore
from .contact_tools import ContactTools
from .db import get_db
from .settings_store import translate


bp = Blueprint("contact_audit", __name__)
PAGE_SIZE = 50
LABELS = {
    "de": {"title": "Änderungshistorie", "description": "Sichtbare Kontaktänderungen nach Benutzer und Feld durchsuchen.", "search": "Suchen", "search_hint": "Kontakt, Wert oder Benutzer", "editor": "Bearbeitet von", "all_editors": "Alle Bearbeiter", "changed_field": "Geändertes Feld", "all_fields": "Alle Felder", "filter": "Filtern", "changes": "Änderungen", "page": "Seite", "reset": "Zurücksetzen", "no_entries": "Keine passenden Kontaktänderungen.", "pagination": "Seitennavigation", "previous": "Zurück", "next": "Weiter"},
    "en": {"title": "Change history", "description": "Search visible contact changes by user and field.", "search": "Search", "search_hint": "Contact, value, or user", "editor": "Edited by", "all_editors": "All editors", "changed_field": "Changed field", "all_fields": "All fields", "filter": "Filter", "changes": "changes", "page": "Page", "reset": "Reset", "no_entries": "No matching contact changes.", "pagination": "Pagination", "previous": "Previous", "next": "Next"},
}


def change_history(store: ContactStore, actor: str, query: str = "", editor: str = "", field: str = "", offset: int = 0, limit: int = PAGE_SIZE) -> dict[str, Any]:
    """Return audit history only for contacts the actor may edit.

    Read-only sharing exposes the current contact, not historical field values
    that may contain data removed before the share was granted.
    """
    if not actor.strip():
        raise ValueError("a named user is required for contact history")
    needle = query.strip().casefold()
    selected_editor = editor.strip()
    selected_field = field.strip()
    entries: list[dict[str, Any]] = []
    editors: set[str] = set()
    fields: set[str] = set()
    for contact in store.contacts(actor):
        contact_id = str(contact.get("contact_id", ""))
        if not store.can_manage_contact(contact, actor):
            continue
        display_name = str(contact.get("fields", {}).get("display_name", ""))
        for change in contact.get("changes", []):
            if not isinstance(change, dict):
                continue
            changed_by = str(change.get("actor", "")).strip()
            changed_field = str(change.get("field", "")).strip()
            if changed_by:
                editors.add(changed_by)
            if changed_field:
                fields.add(changed_field)
            entry = {"contact_id": contact_id, "display_name": display_name, "field": changed_field, "old": change.get("old", ""), "new": change.get("new", ""), "at": str(change.get("at", "")), "actor": changed_by}
            if selected_editor and changed_by != selected_editor:
                continue
            if selected_field and changed_field != selected_field:
                continue
            if needle and needle not in " ".join(str(value) for value in entry.values()).casefold():
                continue
            entries.append(entry)
    entries.sort(key=lambda item: (item["at"], item["contact_id"], item["field"]), reverse=True)
    total = len(entries)
    start = max(0, int(offset))
    page_size = max(1, min(int(limit), 100))
    return {"entries": entries[start:start + page_size], "total": total, "editors": sorted(editors, key=str.casefold), "fields": sorted(fields, key=str.casefold)}


@bp.get("/documents/contacts/history")
@login_required
def history():
    actor = str(g.user["username"])
    query = request.args.get("q", "").strip()
    editor = request.args.get("editor", "").strip()
    field = request.args.get("field", "").strip()
    try:
        page = max(1, int(request.args.get("page", "1")))
    except ValueError:
        page = 1
    store = ContactStore(current_app.config["DOCUMENT_ROOT"])
    result = change_history(store, actor, query, editor, field, (page - 1) * PAGE_SIZE, PAGE_SIZE)
    pages = max(1, (result["total"] + PAGE_SIZE - 1) // PAGE_SIZE)
    if page > pages:
        page = pages
        result = change_history(store, actor, query, editor, field, (page - 1) * PAGE_SIZE, PAGE_SIZE)
    language = g.language if g.language in LABELS else "de"
    return render_template("documents/contact_history.html", history=result, query=query, editor=editor, field=field, page=page, pages=pages, labels=LABELS[language])


def _management() -> ContactManagement:
    return ContactManagement(current_app.config["DOCUMENT_ROOT"])


def _tools() -> ContactTools:
    return ContactTools(current_app.config["DOCUMENT_ROOT"])


def _actor() -> str:
    return str(g.user["username"])


@bp.get("/documents/contacts/manage")
@login_required
def manage():
    manager = _management()
    visible_contacts = manager.store.contacts(_actor())
    query = request.args.get("q", "").strip()
    tag = request.args.get("tag", "").strip()
    group = request.args.get("group", "").strip()
    company = request.args.get("company", "").strip()
    incomplete = request.args.get("incomplete", "").strip()
    contacts = manager.advanced_search(_actor(), query, tag, group, company, incomplete, contacts=visible_contacts)
    return render_template(
        "documents/contact_management.html",
        dashboard=manager.dashboard(_actor(), visible_contacts),
        contacts=contacts,
        query=query,
        selected_tag=tag,
        selected_group=group,
        company=company,
        incomplete=incomplete,
    )


@bp.get("/documents/contacts/manage/deleted")
@login_required
def deleted_contacts():
    store = ContactStore(current_app.config["DOCUMENT_ROOT"])
    content = render_template("documents/contact_deleted.html", deleted_contacts=store.deleted_contacts(_actor()))
    return content, 200, {"Cache-Control": "private, no-store"}


@bp.post("/documents/contacts/manage/deleted/<archive_id>/restore")
@login_required
def restore_deleted_contact(archive_id: str):
    try:
        restored = ContactStore(current_app.config["DOCUMENT_ROOT"]).restore_deleted(archive_id, _actor())
        flash("Kontakt wurde wiederhergestellt und kann erneut geprüft oder zusammengeführt werden.")
        return redirect(url_for("documents.contact_detail", contact_id=restored["contact_id"]))
    except ValueError as exc:
        flash(str(exc))
        return redirect(url_for("contact_audit.deleted_contacts"))


@bp.get("/documents/contacts/manage/duplicates")
@login_required
def duplicates():
    from .contact_quality import suggest_contact_quality

    candidates = _management().duplicate_candidates(_actor())
    quality_suggestions = suggest_contact_quality(_management().store.contacts(_actor()))
    reason_keys = {
        "gleiche E-Mail": "duplicates.reason.email",
        "gleiche Telefonnummer": "duplicates.reason.phone",
        "gleicher Anzeigename": "duplicates.reason.display_name",
        "Name nur durch Leerzeichen/Zeichen verschieden": "duplicates.reason.loose_name",
        "gleiche Firma": "duplicates.reason.company",
        "gleicher Vor-/Nachname": "duplicates.reason.person_name",
        "gleiche Adresse normalisiert": "duplicates.reason.address",
    }
    localized_reasons: dict[str, str] = {}
    for candidate in candidates:
        for reason in candidate.reasons:
            if reason.endswith(" abweichende Kernfelder"):
                count = reason.split(" ", 1)[0]
                localized_reasons[reason] = translate(g.language, "duplicates.reason.core_conflicts").format(count=count)
            else:
                localized_reasons[reason] = translate(g.language, reason_keys.get(reason, reason))
    return render_template(
        "documents/contact_duplicates.html",
        duplicates=candidates,
        localized_reasons=localized_reasons,
        quality_suggestions=quality_suggestions,
    )


@bp.get("/documents/contacts/manage/duplicates/combine")
@login_required
def combine_contacts():
    query = request.args.get("q", "").strip()
    match = request.args.get("match", "any").strip()
    rows = _management().merge_search(_actor(), query=query, match=match)
    return render_template(
        "documents/contact_combine.html",
        rows=rows,
        query=query,
        selected_match=match if match in {"any", "name", "email", "phone", "company", "address"} else "any",
    )


@bp.post("/documents/contacts/<contact_id>/metadata")
@login_required
def update_metadata(contact_id: str):
    manager = _management()
    try:
        manager.update_metadata(contact_id, _actor(), request.form.get("tags", "").split(","), request.form.get("groups", "").split(","))
        flash("Tags und Gruppen gespeichert.")
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("documents.contact_detail", contact_id=contact_id))


@bp.post("/documents/contacts/<contact_id>/access")
@login_required
def update_sharing(contact_id: str):
    actor = _actor()
    valid_users = {row["username"] for row in get_db().execute("SELECT username FROM user").fetchall()}
    managers = request.form.getlist("managers")
    readers = request.form.getlist("readers")
    unknown = sorted((set(managers) | set(readers)) - valid_users)
    try:
        if unknown:
            raise ValueError(f"unknown users: {', '.join(unknown)}")
        ContactStore(current_app.config["DOCUMENT_ROOT"]).share(contact_id, managers, actor, readers)
        flash("Kontaktfreigaben gespeichert. Lesen und Bearbeiten sind getrennt.")
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("documents.contact_detail", contact_id=contact_id))


@bp.post("/documents/contacts/bulk-metadata")
@login_required
def bulk_metadata():
    try:
        changed = _management().bulk_metadata(request.form.getlist("contact_ids"), _actor(), request.form.get("add_tags", "").split(","), request.form.get("add_groups", "").split(","))
        flash(f"{changed} Kontakt(e) aktualisiert.")
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("contact_audit.manage"))


@bp.post("/documents/contacts/bulk-export")
@login_required
def bulk_export():
    try:
        payload = _tools().export_selected(request.form.getlist("contact_ids"), _actor())
    except ValueError as exc:
        flash(str(exc))
        return redirect(url_for("contact_audit.manage"))
    response = Response(payload, content_type="text/vcard; charset=utf-8")
    response.headers["Content-Disposition"] = 'attachment; filename="simpleoffice-contacts.vcf"'
    return response


@bp.post("/documents/contacts/merge")
@login_required
def merge_contacts():
    target_id = request.form.get("target_id", "").strip()
    source_id = request.form.get("source_id", "").strip()
    try:
        merged = _management().merge(target_id, source_id, _actor())
        flash(translate(g.language, "duplicates.merge_success"))
        if request.form.get("return_to") == "duplicates":
            return redirect(url_for("contact_audit.duplicates"))
        return redirect(url_for("documents.contact_detail", contact_id=merged["contact_id"]))
    except ValueError as exc:
        flash(_duplicate_error_message(exc))
        return redirect(url_for("contact_audit.duplicates" if request.form.get("return_to") == "duplicates" else "contact_audit.manage"))


@bp.post("/documents/contacts/manage/duplicates/merge-bulk")
@login_required
def bulk_merge_contacts():
    pairs: list[tuple[str, str]] = []
    try:
        for selection in request.form.getlist("pairs"):
            target_id, separator, source_id = selection.partition(":")
            if not separator:
                raise ValueError("invalid duplicate selection")
            pairs.append((target_id, source_id))
        merged = _management().bulk_merge(pairs, _actor())
        flash(translate(g.language, "duplicates.bulk_success").format(count=len(merged)))
    except ValueError as exc:
        flash(_duplicate_error_message(exc))
    return redirect(url_for("contact_audit.duplicates"))


@bp.post("/documents/contacts/manage/duplicates/combine")
@login_required
def merge_selected_contacts():
    try:
        merged = _management().merge_many(
            request.form.getlist("contact_ids"),
            _actor(),
            request.form.get("target_id", "").strip(),
        )
        flash(translate(g.language, "duplicates.multi_success").format(count=len(request.form.getlist("contact_ids"))))
        return redirect(url_for("documents.contact_detail", contact_id=merged["contact_id"]))
    except ValueError as exc:
        flash(_duplicate_error_message(exc))
        return redirect(url_for(
            "contact_audit.combine_contacts",
            q=request.form.get("q", "").strip(),
            match=request.form.get("match", "any").strip(),
        ))


def _duplicate_error_message(error: ValueError) -> str:
    key = {
        "invalid duplicate selection": "duplicates.error.invalid",
        "no duplicate pairs selected": "duplicates.error.none_selected",
        "every selection requires two different contacts": "duplicates.error.distinct",
        "a contact may only occur in one selected duplicate pair": "duplicates.error.overlap",
        "one or more selected contacts no longer exist": "duplicates.error.missing",
        "all selected contacts must be editable": "duplicates.error.editable",
        "bulk merge only accepts high-confidence pairs without conflicting values": "duplicates.error.conflict",
        "contacts with different owners cannot be merged": "duplicates.error.owner",
        "two different contacts are required": "duplicates.error.distinct",
        "unknown contact": "duplicates.error.missing",
        "both contacts must be editable": "duplicates.error.editable",
        "at least two contacts are required": "duplicates.error.at_least_two",
        "at most 100 contacts can be merged at once": "duplicates.error.too_many",
    }.get(str(error))
    return translate(g.language, key) if key else str(error)


@bp.get("/documents/contacts/<contact_id>/snapshots")
@login_required
def snapshots(contact_id: str):
    manager = _management()
    if not manager.store.can_manage(contact_id, _actor()):
        abort(403)
    contact = manager.store.get(contact_id, _actor())
    return render_template("documents/contact_snapshots.html", contact=contact, snapshots=manager.snapshots(contact_id, _actor()))


@bp.get("/documents/contacts/<contact_id>/snapshots/<snapshot_id>/compare")
@login_required
def compare_snapshot(contact_id: str, snapshot_id: str):
    manager = _management()
    if not manager.store.can_manage(contact_id, _actor()):
        abort(403)
    try:
        comparison = _tools().compare_snapshot(contact_id, snapshot_id, _actor())
        return render_template("documents/contact_snapshot_compare.html", comparison=comparison)
    except ValueError as exc:
        flash(str(exc))
        return redirect(url_for("contact_audit.snapshots", contact_id=contact_id))


@bp.post("/documents/contacts/restore/<snapshot_id>")
@login_required
def restore_snapshot(snapshot_id: str):
    try:
        contact = _management().restore(snapshot_id, _actor())
        flash("Kontaktversion wiederhergestellt. Die vorherige aktuelle Version wurde ebenfalls gesichert.")
        return redirect(url_for("documents.contact_detail", contact_id=contact["contact_id"]))
    except ValueError as exc:
        flash(str(exc))
        return redirect(url_for("contact_audit.manage"))


def _uploaded_csv() -> str:
    upload = request.files.get("contacts_file")
    if upload is None:
        raise ValueError("Keine Importdatei ausgewählt.")
    raw = upload.read(2 * 1024 * 1024 + 1)
    if len(raw) > 2 * 1024 * 1024:
        raise ValueError("CSV import is limited to 2 MiB")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("CSV muss UTF-8 kodiert sein") from exc


@bp.post("/documents/contacts/import-preview")
@login_required
def import_preview():
    try:
        from .import_preview_hints import suggest_import_fixes
        preview = _tools().preview_csv(_uploaded_csv(), _actor())
        return render_template("documents/contact_import_preview.html", preview=preview, filename=request.files["contacts_file"].filename or "Import", import_hints=suggest_import_fixes(preview))
    except ValueError as exc:
        flash(f"Importvorschau fehlgeschlagen: {exc}")
        return redirect(url_for("contact_audit.manage"))


@bp.post("/documents/contacts/import-csv")
@login_required
def import_csv():
    try:
        result = _tools().import_csv(_uploaded_csv(), _actor())
        flash(f"CSV-Import abgeschlossen: {result['created']} neu, {result['skipped_duplicates']} vorhandene E-Mail-Dublette(n) übersprungen.")
    except ValueError as exc:
        flash(f"CSV-Import abgebrochen: {exc}")
    return redirect(url_for("contact_audit.manage"))


from .contact_extensions import register as _register_contact_extensions
_register_contact_extensions(bp)

# Business-document routes are nested into this already registered blueprint so
# the application keeps one contact-related registration point.
from .business_documents import bp as _business_documents_bp
bp.register_blueprint(_business_documents_bp)

from .customer_time_routes import bp as _customer_time_bp
bp.register_blueprint(_customer_time_bp)

from .einvoice_release_routes import bp as _einvoice_release_bp
bp.register_blueprint(_einvoice_release_bp)

from .euer import bp as _euer_bp
bp.register_blueprint(_euer_bp)
