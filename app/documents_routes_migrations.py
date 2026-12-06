"""Bounded, authenticated imports for groupware migration data."""
from __future__ import annotations

from .documents_core import *  # noqa: F401,F403


@bp.post("/contacts/import/ldif/preview")
@login_required
def preview_ldif_contacts():
    from .ldif_contacts import MAX_LDIF_BYTES, convert_ldif

    uploaded = request.files.get("ldif_file")
    try:
        if uploaded is None or not uploaded.filename:
            raise ValueError("LDIF file required")
        actor = str(g.user["username"])
        _, preview = convert_ldif(
            uploaded.stream.read(MAX_LDIF_BYTES + 1), actor, request.form.get("source_book", "")
        )
        return render_template("documents/contact_ldif_preview.html", preview=preview, filename=uploaded.filename)
    except ValueError as exc:
        flash(str(exc))
        return redirect(url_for("documents.contacts") + "#contacts-import")


@bp.post("/contacts/import/ldif")
@login_required
def import_ldif_contacts():
    from .ldif_contacts import MAX_LDIF_BYTES, convert_ldif

    uploaded = request.files.get("ldif_file")
    try:
        if uploaded is None or not uploaded.filename:
            raise ValueError("LDIF file required")
        actor = str(g.user["username"])
        cards, _ = convert_ldif(
            uploaded.stream.read(MAX_LDIF_BYTES + 1), actor, request.form.get("source_book", "")
        )
        imported = _contacts().import_vcards(cards, actor)
        flash(f"{imported} Kontakt(e) aus LDIF importiert." if g.language != "en" else f"{imported} contact(s) imported from LDIF.")
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("documents.contacts") + "#contacts-import")


@bp.post("/tasks/import/vtodo")
@login_required
def import_vtodo_tasks():
    from .vtodo_import import MAX_TASK_IMPORT_BYTES

    actor = str(g.user["username"])
    list_id = request.form.get("list_id", "")
    preview = request.form.get("mode") != "import"
    try:
        uploaded = request.files.get("task_file")
        if uploaded is None or not uploaded.filename:
            raise ValueError("iCalendar task file required")
        payload = uploaded.stream.read(MAX_TASK_IMPORT_BYTES + 1)
        if len(payload) > MAX_TASK_IMPORT_BYTES:
            raise ValueError("task export exceeds 1 MiB")
        report = _todos().import_vtodo_batch(payload.decode("utf-8-sig"), actor, list_id, preview=preview)
        if preview:
            return render_template("documents/task_import_preview.html", report=report, filename=uploaded.filename)
        imported, skipped = report["imported"], report["already_imported"]
        flash(f"{imported} Aufgabe(n) importiert; {skipped} bereits importiert." if g.language != "en" else f"{imported} task(s) imported; {skipped} task(s) already imported.")
    except (UnicodeDecodeError, ValueError) as exc:
        flash(str(exc))
    return redirect(url_for("documents.tasks", list_id=list_id) + "#task-import")
