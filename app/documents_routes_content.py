"""Document HTTP route group extracted from app.documents."""
from __future__ import annotations

import tempfile
from flask import current_app
from . import access_hand_staging
from .customer_time_work_sources import task_edit_contact_values, update_task_with_contact_guard
from .record_table import catalog_table
from .invoice_units import INVOICE_UNITS
from .documents_core import *  # noqa: F401,F403
from .object_evidence_navigation import attached_object_documents, lot_evidence_context, object_document_target
from .preview_service import AUDIO_SUFFIXES, IMAGE_SUFFIXES, VIDEO_SUFFIXES, media_mimetype
from .v2.contracts import LogicalObjectId

def _verified_preview_response(
    document: dict[str, Any],
    *,
    max_age: int = 0,
    as_attachment: bool = False,
):
    spool = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode="w+b")
    try:
        result = _storage(str(g.user["username"])).copy_verified_to(
            LogicalObjectId(str(document["document_id"])),
            spool,
        )
        if not result.ok:
            abort(404)
        stored = result.value
        spool.seek(0)
        filename = Path(str(document.get("last_path") or "")).name or (
            str(document["document_id"]) + ".bin"
        )
        mimetype = media_mimetype(filename) or mimetypes.guess_type(filename)[0] or "application/octet-stream"
        response = send_file(
            spool,
            download_name=filename,
            mimetype=mimetype,
            as_attachment=as_attachment,
            conditional=False,
            etag=False,
            max_age=max_age,
        )
        response.content_length = stored.size
        version = str(stored.version or "").strip()
        if version:
            response.set_etag(version)
        response.headers["Cache-Control"] = (
            f"private, max-age={max_age}" + (", immutable" if max_age else ", no-cache")
        )
        response.call_on_close(spool.close)
        return response
    except Exception:
        spool.close()
        raise


def _single_byte_range(value: str, size: int) -> tuple[int, int] | None:
    """Parse one RFC 7233 byte range. Multiple ranges stay unsupported here."""
    raw = str(value or "").strip()
    if not raw:
        return None
    if not raw.startswith("bytes=") or "," in raw or size < 1:
        raise ValueError("invalid byte range")
    spec = raw[6:].strip()
    first, separator, last = spec.partition("-")
    if not separator:
        raise ValueError("invalid byte range")
    if not first:
        if not last.isdigit():
            raise ValueError("invalid suffix range")
        length = int(last)
        if length < 1:
            raise ValueError("invalid suffix range")
        return max(0, size - length), size - 1
    if not first.isdigit() or (last and not last.isdigit()):
        raise ValueError("invalid byte range")
    start = int(first)
    end = int(last) if last else size - 1
    if start >= size or end < start:
        raise ValueError("unsatisfiable byte range")
    return start, min(end, size - 1)


def _verified_media_response(document: dict[str, Any], *, as_attachment: bool = False):
    """Serve audio/video/PDF through StoragePort, including one verified byte range."""
    range_header = request.headers.get("Range", "")
    if not range_header or request.method != "GET":
        response = _verified_preview_response(document, as_attachment=as_attachment)
        response.headers["Accept-Ranges"] = "bytes"
        return response
    storage = _storage(str(g.user["username"]))
    object_id = LogicalObjectId(str(document["document_id"]))
    described = storage.stat(object_id)
    if not described.ok:
        abort(404)
    expected = described.value
    size = expected.size
    # Only an exact strong validator permits a partial response. Unknown dates,
    # weak validators and stale versions require the complete current object.
    if_range = request.headers.get("If-Range")
    if if_range and (not expected.version or if_range.strip() != f'"{expected.version}"'):
        response = _verified_preview_response(document, as_attachment=as_attachment)
        response.headers["Accept-Ranges"] = "bytes"
        return response
    try:
        selected = _single_byte_range(range_header, size)
    except ValueError:
        return Response(
            status=416,
            headers={
                "Accept-Ranges": "bytes",
                "Content-Range": f"bytes */{max(0, size)}",
                "Cache-Control": "private, no-cache",
            },
        )
    if selected is None:
        response = _verified_preview_response(document, as_attachment=as_attachment)
        response.headers["Accept-Ranges"] = "bytes"
        return response

    start, end = selected
    length = end - start + 1
    spool = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode="w+b")
    result = storage.copy_verified_range_to(
        object_id,
        spool,
        start=start,
        length=length,
    )
    if not result.ok:
        spool.close()
        abort(404)
    stored = result.value
    if stored.size != size or stored.version != expected.version:
        spool.close()
        abort(404)
    spool.seek(0)
    filename = Path(str(document.get("last_path") or "")).name or (
        str(document["document_id"]) + ".bin"
    )
    mimetype = media_mimetype(filename) or mimetypes.guess_type(filename)[0] or "application/octet-stream"
    try:
        response = send_file(
            spool,
            download_name=filename,
            mimetype=mimetype,
            as_attachment=as_attachment,
            conditional=False,
            etag=False,
            max_age=0,
        )
    except Exception:
        spool.close()
        raise
    response.status_code = 206
    response.headers["Accept-Ranges"] = "bytes"
    response.headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    response.headers["Content-Length"] = str(length)
    response.headers["Cache-Control"] = "private, no-cache"
    version = str(stored.version or "").strip()
    if version:
        response.set_etag(version)
    response.call_on_close(spool.close)
    return response


def _verified_video_response(document: dict[str, Any]):
    """Compatibility wrapper retained for internal callers using the old helper name."""
    return _verified_media_response(document)


@bp.route("/")
@login_required
def index():
    try: page = max(1, int(request.args.get("page", "1")))
    except ValueError: page = 1
    result = _store().document_page(page=page)
    documents = result["documents"]
    quick_query = request.args.get("quick", "").strip()
    quick_results, quick_error = [], ""
    if quick_query:
        try:
            # JSON quoting produces a parser-safe phrase even for umlauts,
            # whitespace and operator-looking input supplied by a user.
            literal = json.dumps(quick_query + "*", ensure_ascii=False)
            quick_results = _store().search_page(
                f"name: {literal} ODER tag: {literal}", page_size=25
            )["results"]
        except ValueError as exc:
            quick_error = str(exc)
    from .documents_routes_folder_staged_upload import staging_template_context
    return render_template(
        "documents/index.html",
        document_tree=_document_tree(documents),
        defaults=_settings().settings(),
        quick_query=quick_query,
        quick_results=quick_results,
        quick_error=quick_error,
        max_upload_bytes=current_app.config["MAX_CONTENT_LENGTH"],
        **staging_template_context(),
        **result,
    )


@bp.get("/search")
@login_required
def document_search():
    from .search_index_hints import index_search_availability
    from .document_search_cursor import search_link_page
    store = _store()
    query = request.args.get("q", "").strip()
    try:
        page = max(1, int(request.args.get("page", "1")))
    except ValueError:
        page = 1
    result = {"results": [], "page": page, "page_size": 25, "has_next": False}
    error = ""
    if query:
        # Never scan or backfill here: an initial scan may take a long time and
        # runs independently in the launcher.  The existing index can answer
        # immediately and is extended as the background scan progresses.
        try:
            result = search_link_page(store, query, page, include_excerpt=True)
            for item in result["results"]:
                store.record_access(item["document_id"], str(g.user["username"]), "found")
        except ValueError as exc:
            error = str(exc)
    return render_template(
        "documents/search.html", query=query, error=error,
        index_status=index_search_availability(store.scan_status()), **result
    ), {"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"}


@bp.get("/quick-search")
@login_required
def quick_search():
    """Find records; jump to a unique result unless the caller wants the list."""
    query = request.args.get("q", "").strip()
    explicit_results = request.args.get("view") == "results"
    matches: list[dict[str, str]] = []
    from .documents_routes_quicksearch import collect_quick_matches, quick_collection_scope
    if query:
        matches = collect_quick_matches(query)
        for match in matches:
            if match["kind"] == "document":
                _store().record_access(match["ref"], str(g.user["username"]), "found")
        if len(matches) == 1 and not explicit_results:
            response = redirect(matches[0]["url"])
            response.headers["Cache-Control"] = "private, no-store"
            response.headers["Referrer-Policy"] = "no-referrer"
            return response
    from .search_narrow_hints import suggest_search_narrowing
    page = render_template("documents/quick_search.html", query=query, matches=matches,
                           collection_scope=quick_collection_scope(),
                           explicit_results=explicit_results,
                           narrow_hints=suggest_search_narrowing(matches, query))
    # Search results, private case titles and collection metadata must not be cached or sent as referrers.
    return page, {"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"}


@bp.post("/search/index")
@login_required
def refresh_document_search():
    try:
        updated = _store().refresh_missing_text(str(g.user["username"]))
        flash(f"Textextraktion und OCR nachgearbeitet: {updated} Dokument(e) aktualisiert.")
    except (OSError, RuntimeError, ValueError) as exc:
        flash(f"Textextraktion fehlgeschlagen: {exc}")
    return redirect(url_for("documents.document_search", q=request.form.get("q", "").strip()))


@bp.get("/bedienhilfe")
@login_required
def access_navigation_proof():
    return access_hand_staging.response()


@bp.get("/dashboard")
@login_required
def dashboard():
    from .business_documents import customer_account_overview
    from .dashboard_briefing import build_dashboard_briefing
    from .optional_local_setup import hand_override, readiness

    store = _store()
    actor = str(g.user["username"])
    todos = _todos().items(actor)
    timezone_name = _settings().settings().get("interface", {}).get("timezone", "Europe/Berlin")
    inbox = store.inbox_page(page=1, page_size=8)
    return render_template(
        "documents/dashboard.html",
        hand_nav_enabled=access_hand_staging.enabled(),
        system=_system_overview(),
        inbox=inbox["documents"],
        inbox_total=inbox["total"],
        todos=todos,
        briefing=build_dashboard_briefing(
            store.root,
            actor,
            _calendar(),
            todos,
            timezone_name=timezone_name,
        ),
        pending=_calendar().pending_bookings(),
        scan_status=_store().scan_status(),
        setup_status=_setup().status(str(g.user["username"])),
        optional_setup=readiness(store.root, manual_hand_directory=hand_override(current_app.config)),
        customer_accounts=customer_account_overview(_store().root, str(g.user["username"])),
    )


@bp.get("/setup")
@login_required
def first_run_setup():
    username = str(g.user["username"])
    return render_template("documents/setup.html", setup=_setup().status(username), remote=_remote_setup_context(username), credentials=None)


@bp.post("/setup/access")
@login_required
def first_run_access():
    """Create separate one-time credentials for all three DAV services."""
    from .webdav import activate

    username = str(g.user["username"])
    if not _remote_setup_context(username)["secure_transport"]:
        return Response("HTTPS ist vor dem Erzeugen von App-Passwörtern erforderlich.\n", 400, content_type="text/plain; charset=utf-8")
    credentials = {
        "webdav": activate(username, username, label="Erststart: Dateien und SFTP", scope="write", expires_days=365),
        "caldav": secrets.token_urlsafe(24),
        "carddav": secrets.token_urlsafe(24),
    }
    _calendars().activate(username, credentials["caldav"], username)
    _contacts().activate_carddav(username, credentials["carddav"], username)
    flash("Drei getrennte App-Passwörter wurden erzeugt. Sie werden nur auf dieser Seite angezeigt.")
    return render_template("documents/setup.html", setup=_setup().status(username), remote=_remote_setup_context(username), credentials=credentials)


@bp.post("/setup/complete")
@login_required
def complete_first_run_setup():
    username = str(g.user["username"])
    try:
        _setup().complete(username, request.form.get("platform", "windows"), username)
        flash("Erststart abgeschlossen. Der Assistent bleibt über Einstellungen erreichbar.")
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("documents.first_run_setup"))


@bp.get("/setup/export.txt")
@login_required
def export_first_run_setup():
    remote = _remote_setup_context(str(g.user["username"]))
    text = render_template("documents/setup_export.txt", remote=remote)
    return Response(text, content_type="text/plain; charset=utf-8", headers={"Content-Disposition": "attachment; filename=SimpleOffice-Einrichtung.txt"})


@bp.route("/objects", methods=("GET", "POST"))
@login_required
def objects():
    if request.method == "POST":
        try:
            item = _objects().create(request.form.to_dict(), str(g.user["username"]))
            flash("Objekt wurde angelegt.")
            return redirect(url_for("documents.object_detail", object_id=item["object_id"]))
        except ValueError as exc:
            flash(str(exc))
    query = request.args.get("q", "").strip()
    from .object_duplicates import suggest_object_duplicates

    found, software_view, table_context = catalog_table(_objects(), query, request.args, english=g.language == "en")
    return render_template(
        "documents/objects.html", invoice_units=INVOICE_UNITS, query=query, software_view=software_view, duplicate_suggestions=suggest_object_duplicates(found),
        **table_context)


@bp.route("/objects/<object_id>", methods=("GET", "POST"))
@login_required
def object_detail(object_id: str):
    try:
        if request.method == "POST":
            _objects().update(object_id, request.form.to_dict(), str(g.user["username"]))
            flash("Objekt wurde gespeichert.")
            return redirect(url_for("documents.object_detail", object_id=object_id))
        item = _objects().object(object_id)
    except ValueError as exc:
        flash(str(exc))
        return redirect(url_for("documents.objects"))
    attached = attached_object_documents(_store(), item.get("document_ids", []))
    document_query = request.args.get("document_query", "").strip()
    matches = _store().search(document_query, limit=20) if document_query else []
    return render_template(
        "documents/object_detail.html",
        item=item, invoice_units=INVOICE_UNITS,
        attached=attached,
        matches=[match for match in matches if match["document_id"] not in item.get("document_ids", [])],
        document_query=document_query,
        lot_evidence=lot_evidence_context(),
    )


@bp.post("/objects/<object_id>/documents")
@login_required
def attach_object_document(object_id: str):
    try:
        document_id = request.form.get("document_id", "")
        _store().get_document(document_id)
        _objects().attach_document(object_id, document_id, str(g.user["username"]))
        flash("Dokument wurde mit dem Objekt verbunden.")
    except ValueError as exc:
        flash(str(exc))
    return redirect(object_document_target(object_id))


@bp.post("/objects/<object_id>/documents/<document_id>/remove")
@login_required
def detach_object_document(object_id: str, document_id: str):
    try:
        _objects().detach_document(object_id, document_id, str(g.user["username"]))
        flash("Dokumentverknüpfung wurde entfernt; die Datei blieb unverändert.")
    except ValueError as exc:
        flash(str(exc))
    return redirect(object_document_target(object_id))


@bp.post("/objects/<object_id>/notes")
@login_required
def add_object_note(object_id: str):
    try:
        _objects().add_note(object_id, request.form.get("text", ""), str(g.user["username"]))
        flash("Notiz wurde gespeichert.")
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("documents.object_detail", object_id=object_id))


@bp.route("/projects", methods=("GET", "POST"))
@login_required
def projects():
    if request.method == "POST":
        try:
            values = request.form.to_dict()
            if not bool(g.user["is_admin"]):
                values.pop("repository_path", None)
            project = _projects().create_project(values, str(g.user["username"]))
            flash("Projekt angelegt.")
            return redirect(url_for("documents.project_detail", project_id=project["project_id"]))
        except ValueError as exc:
            flash(str(exc))
    actor = str(g.user["username"])
    project_rows = _projects().projects()
    _todos().migrate_project_tasks(project_rows, actor)
    project_rows = [
        {**project, "tasks": _todos().project_tasks(project["project_id"], actor)}
        for project in project_rows
    ]
    from .project_attention import suggest_project_attention

    return render_template(
        "documents/projects.html",
        projects=project_rows,
        attention_suggestions=suggest_project_attention(project_rows),
    )


def _project_with_tasks(project_id: str, actor: str) -> dict[str, Any]:
    project = _projects().project(project_id)
    _todos().migrate_project_tasks([project], actor)
    return {**project, "tasks": _todos().project_tasks(project_id, actor)}


@bp.route("/projects/<project_id>", methods=("GET", "POST"))
@login_required
def project_detail(project_id: str):
    actor = str(g.user["username"])
    try:
        if request.method == "POST":
            values = request.form.to_dict()
            if not bool(g.user["is_admin"]):
                current = _projects().project(project_id)
                values["repository_path"] = current.get("repository_path", "")
            _projects().update_project(project_id, values, actor)
            flash("Projekt gespeichert.")
            return redirect(url_for("documents.project_detail", project_id=project_id))
        project = _project_with_tasks(project_id, actor)
    except ValueError as exc:
        flash(str(exc)); return redirect(url_for("documents.projects"))
    linked_documents = []
    for document_id in project.get("document_ids", []):
        try:
            linked_documents.append(_store().get_document(document_id))
        except ValueError:
            continue
    from .project_git import ProjectGitService
    code_available = ProjectGitService(current_app.config["DOCUMENT_ROOT"], project).available()
    return render_template(
        "documents/project_detail.html", project=project, linked_documents=linked_documents,
        billing=_projects().billing_projection(project_id, actor, project["tasks"]),
        available_time_group_entries=_projects().available_time_group_entries(project_id, project["tasks"]),
        code_available=code_available,
    )


@bp.get("/projects/<project_id>/tasks")
@login_required
def project_tasks(project_id: str):
    actor = str(g.user["username"])
    try:
        project = _project_with_tasks(project_id, actor)
    except ValueError as exc:
        flash(str(exc))
        return redirect(url_for("documents.projects"))
    return render_template("documents/project_tasks.html", project=project)


@bp.post("/projects/<project_id>/tasks")
@login_required
def add_project_task(project_id: str):
    try:
        actor = str(g.user["username"]); project = _projects().project(project_id); _todos().migrate_project_tasks([project], actor)
        values = request.form.to_dict(); values["predecessors"] = request.form.getlist("predecessors"); values.update({"project_id": project_id, "list_id": "project-" + project_id, "start": values.get("planned_start", ""), "due": values.get("planned_end", ""), "assigned_to": request.form.getlist("resources") or values.get("resources", ""), "status": {"open": "needs-action", "in_progress": "in-process", "waiting": "in-process"}.get(values.get("status", "open"), values.get("status"))})
        _todos().add(values.get("title", ""), actor, task_edit_contact_values(Path(current_app.config["DOCUMENT_ROOT"]), values, actor))
        flash("Aufgabe angelegt.")
    except ValueError as exc: flash(str(exc))
    if request.form.get("return_to") == "project_tasks":
        return redirect(url_for("documents.project_tasks", project_id=project_id) + "#new-task")
    return redirect(url_for("documents.project_detail", project_id=project_id) + "#aufgaben")


@bp.post("/projects/<project_id>/tasks/<task_id>")
@login_required
def update_project_task(project_id: str, task_id: str):
    try:
        values = request.form.to_dict(); values["predecessors"] = request.form.getlist("predecessors"); values.update({"project_id": project_id, "start": values.get("planned_start", ""), "due": values.get("planned_end", ""), "assigned_to": request.form.getlist("resources") or values.get("resources", ""), "status": {"open": "needs-action", "in_progress": "in-process", "waiting": "in-process"}.get(values.get("status", "open"), values.get("status"))})
        update_task_with_contact_guard(Path(current_app.config["DOCUMENT_ROOT"]), task_id, values, str(g.user["username"]))
        flash("Aufgabe gespeichert.")
    except ValueError as exc: flash(str(exc))
    if request.form.get("return_to") == "project_tasks":
        return redirect(url_for("documents.project_tasks", project_id=project_id) + f"#task-{task_id}")
    return redirect(url_for("documents.project_detail", project_id=project_id) + f"#task-{task_id}")


@bp.post("/projects/<project_id>/tasks/<task_id>/time")
@login_required
def book_project_task_time(project_id: str, task_id: str):
    try:
        minutes = ProjectStore._duration_minutes(request.form.get("hours", ""), request.form.get("minutes"))
        entry = _todos().book_time(task_id, minutes, request.form.get("note", ""), str(g.user["username"]), request.form.get("date", ""))
        flash(f"{entry['minutes'] // 60}:{entry['minutes'] % 60:02d} Stunden gebucht.")
    except ValueError as exc:
        flash(str(exc))
    if request.form.get("return_to") == "project_tasks":
        return redirect(url_for("documents.project_tasks", project_id=project_id) + f"#task-{task_id}")
    return redirect(url_for("documents.project_detail", project_id=project_id) + f"#task-{task_id}")


@bp.post("/projects/<project_id>/time-groups")
@login_required
def create_project_time_group(project_id: str):
    try:
        actor = str(g.user["username"])
        _projects().create_time_group(project_id, {
            "title": request.form.get("title", ""),
            "invoice_text": request.form.get("invoice_text", ""),
            "hours": request.form.get("hours", ""),
            "minutes": request.form.get("minutes", ""),
            "entry_ids": request.form.getlist("entry_ids"),
        }, actor)
        flash("Abrechnungsgruppe wurde angelegt. Einzelzeiten bleiben intern erhalten.")
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("documents.project_detail", project_id=project_id) + "#abrechnung")


@bp.get("/projects/<project_id>/billing.json")
@login_required
def project_billing_projection(project_id: str):
    try: projection = _projects().billing_projection(project_id, str(g.user["username"]))
    except ValueError: abort(404)
    if projection.get("reservation_unavailable"):
        return {"error": "Abrechnungsquellen nicht verfügbar"}, 503, {"Cache-Control": "private, no-store"}
    return {"project_id": projection["project_id"], "project_title": projection["project_title"], "lines": projection["lines"]}, 200, {"Cache-Control": "private, no-store"}


@bp.post("/projects/<project_id>/notes")
@login_required
def add_project_note(project_id: str):
    try: _projects().add_note(project_id, request.form.get("text", ""), str(g.user["username"]), request.form.get("task_id", "")); flash("Notiz gespeichert.")
    except ValueError as exc: flash(str(exc))
    return redirect(url_for("documents.project_detail", project_id=project_id) + "#akte")


@bp.post("/projects/<project_id>/links")
@login_required
def add_project_link(project_id: str):
    try: _projects().add_link(project_id, request.form.get("url", ""), request.form.get("label", ""), str(g.user["username"]), request.form.get("task_id", "")); flash("Link gespeichert.")
    except ValueError as exc: flash(str(exc))
    return redirect(url_for("documents.project_detail", project_id=project_id) + "#akte")


@bp.post("/projects/<project_id>/documents")
@login_required
def attach_project_document(project_id: str):
    document_id = request.form.get("document_id", "")
    try:
        _document_or_404(document_id)
        _projects().attach_document(project_id, document_id, str(g.user["username"]), request.form.get("task_id", "")); flash("Datei verknüpft.")
    except ValueError as exc: flash(str(exc))
    return redirect(url_for("documents.project_detail", project_id=project_id) + "#akte")


@bp.get("/projects/documents/search")
@login_required
def search_project_documents():
    query = request.args.get("q", "").strip()
    results = _store().search_page(query, page_size=20)["results"] if len(query) >= 2 else []
    for result in results:
        _store().record_access(result["document_id"], str(g.user["username"]), "found")
    return Response(json.dumps(results), mimetype="application/json")


@bp.get("/replication")
@login_required
def replication():
    from .replication_hints import suggest_replication_review

    status = _replication().status()
    return render_template("documents/replication.html", status=status, categories=CATEGORIES, restic_installed=shutil.which("restic") is not None,
                           replication_hints=suggest_replication_review(status))


@bp.post("/replication/targets")
@login_required
def add_replication_target():
    try:
        target = _replication().add_target(request.form.to_dict(), str(g.user["username"])); result = target.get("initial_import", {})
        flash(f"Speicherziel angelegt. Import: {result.get('copied', 0)} neu, {result.get('unchanged', 0)} vorhanden, {result.get('errors', 0)} nicht lesbar.")
    except (OSError, ValueError) as exc: flash(str(exc))
    return redirect(url_for("documents.replication"))


@bp.post("/replication/targets/<target_id>/import")
@login_required
def import_replication_target(target_id: str):
    try:
        result = _replication().import_target(target_id, str(g.user["username"]))
        flash(f"Speicher importiert: {result['copied']} neu, {result['unchanged']} bereits vorhanden, {result.get('errors', 0)} nicht lesbar.")
    except (OSError, ValueError) as exc:
        flash(str(exc))
    return redirect(url_for("documents.replication"))


@bp.post("/replication/targets/<target_id>/enabled")
@login_required
def set_replication_target_enabled(target_id: str):
    try:
        enabled = request.form.get("enabled") == "1"
        _replication().set_target_enabled(target_id, enabled, str(g.user["username"]))
        flash("Speicherziel aktiviert." if enabled else "Speicherziel pausiert. Import und Spiegelung sind angehalten.")
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("documents.replication"))


@bp.post("/replication/rules")
@login_required
def add_replication_rule():
    try:
        values = request.form.to_dict(); values["categories"] = request.form.getlist("categories")
        _replication().add_rule(values, str(g.user["username"])); flash("Spiegelungsregel angelegt.")
    except ValueError as exc: flash(str(exc))
    return redirect(url_for("documents.replication"))


@bp.post("/replication/rules/<rule_id>/run")
@login_required
def run_replication_rule(rule_id: str):
    try:
        result = _replication().run_rule(rule_id, str(g.user["username"])); flash(f"Spiegelung abgeschlossen: {result['copied']} kopiert, {result['unchanged']} unverändert.")
    except ValueError as exc: flash(str(exc))
    return redirect(url_for("documents.replication"))


@bp.post("/replication/restic")
@login_required
def add_restic_repository():
    try:
        values = request.form.to_dict(); values["categories"] = request.form.getlist("categories")
        _replication().add_restic_repository(values, str(g.user["username"])); flash("Restic-Repository angelegt. Das Passwort wurde nicht gespeichert.")
    except ValueError as exc: flash(str(exc))
    return redirect(url_for("documents.replication"))


@bp.post("/replication/restic/<repository_id>/<action>")
@login_required
def run_restic(repository_id: str, action: str):
    try:
        result = _replication().run_restic(repository_id, action, request.form.get("password", ""), str(g.user["username"]), request.form.get("restore_path", "")); flash(result["output"] or f"Restic {action} abgeschlossen.")
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc: flash(str(exc))
    return redirect(url_for("documents.replication"))


@bp.post("/todo")
@login_required
def add_todo():
    try:
        values = request.form.to_dict()
        values.pop("source_document_id", None)
        _todos().add(request.form.get("title", ""), str(g.user["username"]), task_edit_contact_values(Path(current_app.config["DOCUMENT_ROOT"]), values, str(g.user["username"])))
    except ValueError as exc: flash(str(exc))
    return redirect(url_for("documents.tasks") if request.form.get("return_to") == "tasks" else url_for("documents.dashboard"))


@bp.post("/todo/<item_id>")
@login_required
def update_todo(item_id: str):
    try: update_task_with_contact_guard(Path(current_app.config["DOCUMENT_ROOT"]), item_id, request.form.to_dict(), str(g.user["username"]))
    except ValueError as exc: flash(str(exc))
    return redirect(url_for("documents.tasks") if request.form.get("return_to") == "tasks" else url_for("documents.dashboard") + "#todo")


@bp.post("/todo/<item_id>/toggle")
@login_required
def toggle_todo(item_id: str):
    try: _todos().toggle(item_id, str(g.user["username"]))
    except ValueError as exc: flash(str(exc))
    return redirect(url_for("documents.tasks") if request.form.get("return_to") == "tasks" else url_for("documents.dashboard"))


@bp.get("/tasks")
@login_required
def tasks():
    actor = str(g.user["username"]); rows = _todos().items(actor)
    status = request.args.get("status", "").strip(); list_id = request.args.get("list_id", "").strip()
    project_id = request.args.get("project_id", "").strip(); contact_id = request.args.get("contact_id", "").strip()
    category = request.args.get("category", "").strip(); priority = request.args.get("priority", "").strip(); period = request.args.get("period", "").strip()
    if status: rows = [row for row in rows if row.get("status") == status]
    if list_id: rows = [row for row in rows if row.get("list_id") == list_id]
    if project_id: rows = [row for row in rows if row.get("project_id") == project_id]
    if contact_id: rows = [row for row in rows if row.get("contact_id") == contact_id]
    if category: rows = [row for row in rows if category in row.get("categories", [])]
    if priority: rows = [row for row in rows if str(row.get("priority", 0)) == priority]
    today = date.today(); week_end = today + timedelta(days=7)
    if period == "today": rows = [row for row in rows if str(row.get("due", ""))[:10] == today.isoformat()]
    elif period == "week": rows = [row for row in rows if row.get("due") and today.isoformat() <= str(row["due"])[:10] <= week_end.isoformat()]
    elif period == "overdue": rows = [row for row in rows if row.get("due") and str(row["due"])[:10] < today.isoformat() and row.get("status") not in {"completed", "cancelled"}]
    elif period == "none": rows = [row for row in rows if not row.get("due")]
    all_rows = _todos().items(actor)
    document_ids = {str(document_id) for row in rows for document_id in row.get("document_ids", [])}
    document_ids.update(str(row.get("email_document_id")) for row in rows if row.get("email_document_id"))
    document_ids.update(str(row.get("source_document_id")) for row in rows if row.get("source_document_id"))
    task_documents: dict[str, dict[str, Any]] = {}
    for document_id in document_ids:
        try:
            document = _store().get_document(document_id)
        except (OSError, ValueError):
            continue
        if not document.get("last_path") or document.get("system_state") == "webdav_deleted":
            continue
        task_documents[document_id] = document
    task_external_attachments: dict[str, list[dict[str, str]]] = {}
    for row in rows:
        links = []
        for line in row.get("extra_lines", []):
            raw = str(line)
            if not raw.upper().startswith("ATTACH") or ":" not in raw:
                continue
            header, value = raw.split(":", 1)
            value = value.strip()
            if len(value) > 2000 or any(ord(character) < 32 for character in value):
                continue
            try:
                parsed = urlsplit(value)
            except ValueError:
                continue
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                continue
            label = next((part.split("=", 1)[1].strip('"') for part in header.split(";") if part.upper().startswith("FILENAME=")), "")
            links.append({"url": value, "label": label or parsed.path.rsplit("/", 1)[-1] or parsed.netloc})
        task_external_attachments[str(row["id"])] = links[:50]
    contact_store = _contacts(); contacts = contact_store.contacts(actor)
    task_contacts = {str(contact["contact_id"]): contact for contact in contacts}
    return render_template("documents/tasks.html", tasks=rows, task_lists=_todos().lists(actor), projects=_projects().projects(), contacts=contacts,
                           users=[item["username"] for item in get_db().execute("SELECT username FROM user ORDER BY username COLLATE NOCASE").fetchall()],
                           categories=sorted({value for row in all_rows for value in row.get("categories", [])}, key=str.casefold), today=today.isoformat(), view=request.args.get("view", "list"),
                           task_documents=task_documents, task_external_attachments=task_external_attachments, task_contacts=task_contacts, manageable_contacts=[contact for contact in contacts if contact_store.can_manage_contact(contact, actor)])


@bp.post("/tasks/lists")
@login_required
def create_task_list():
    try: _todos().create_list(request.form.to_dict(), str(g.user["username"])); flash("Aufgabenliste angelegt. / Task list created.")
    except ValueError as exc: flash(str(exc))
    return redirect(url_for("documents.tasks"))


@bp.post("/tasks/lists/<list_id>")
@login_required
def update_task_list(list_id: str):
    permissions: dict[str, list[str]] = {}
    for user in request.form.getlist("shared_users"):
        permissions[user] = [right for right in ("read", "create", "edit", "complete", "delete", "manage") if user in request.form.getlist(right)]
    try:
        _todos().update_list(list_id, {**request.form.to_dict(), "archived": request.form.get("archived") == "1", "permissions": permissions}, str(g.user["username"]))
        flash("Aufgabenliste gespeichert. / Task list saved.")
    except ValueError as exc: flash(str(exc))
    return redirect(url_for("documents.tasks"))


@bp.post("/tasks/<item_id>/comments")
@login_required
def add_task_comment(item_id: str):
    try: _todos().add_comment(item_id, request.form.get("text", ""), str(g.user["username"]))
    except ValueError as exc: flash(str(exc))
    return redirect(url_for("documents.tasks") + "#task-" + item_id)


@bp.post("/tasks/<item_id>/time")
@login_required
def add_task_time(item_id: str):
    try: _todos().book_time(item_id, request.form.get("minutes", ""), request.form.get("note", ""), str(g.user["username"]), request.form.get("date", ""))
    except ValueError as exc: flash(str(exc))
    return redirect(url_for("documents.tasks") + "#task-" + item_id)


@bp.post("/tasks/<item_id>/delete")
@login_required
def delete_task(item_id: str):
    try: _todos().soft_delete(item_id, str(g.user["username"])); flash("Aufgabe gelöscht. / Task deleted.")
    except ValueError as exc: flash(str(exc))
    return redirect(url_for("documents.tasks"))


@bp.route("/inbox")
@login_required
def inbox():
    try:
        page = max(1, int(request.args.get("page", "1")))
    except ValueError:
        page = 1
    result = _store().inbox_page(page=page)
    documents = result["documents"]
    return render_template(
        "documents/index.html",
        document_tree=_document_tree(documents),
        inbox_only=True,
        defaults=_settings().settings(),
        **result,
    )


@bp.route("/images")
@login_required
def images():
    tag = request.args.get("tag", "").strip()
    period = request.args.get("period", "all")
    try:
        page = max(1, int(request.args.get("page", "1")))
    except ValueError:
        page = 1
    page_size = 500
    if period not in {"all", "week", "month", "year"}:
        period = "all"
    now = datetime.now(timezone.utc)

    def in_period(item: dict) -> bool:
        if period == "all":
            return True
        try:
            seen = datetime.fromisoformat(item.get("first_seen_at", "").replace("Z", "+00:00"))
        except ValueError:
            return False
        if seen.tzinfo is None:
            seen = seen.replace(tzinfo=timezone.utc)
        if period == "week":
            return seen >= now - timedelta(days=7)
        if period == "month":
            return seen.year == now.year and seen.month == now.month
        return seen.year == now.year

    matches = [
        item for item in _store().list_documents()
        if item.get("last_path", "").lower().endswith((".jpg", ".jpeg", ".png", ".gif", ".webp"))
        and (not tag or any(_store().tag_matches(tag, item_tag) for item_tag in item.get("tags", []))) and in_period(item)
    ]
    total = len(matches)
    start = (page - 1) * page_size
    pictures = matches[start:start + page_size]
    return render_template(
        "documents/images.html",
        pictures=pictures,
        tag=tag,
        period=period,
        page=page,
        page_size=page_size,
        total=total,
        has_next=start + len(pictures) < total,
    )


@bp.get("/<document_id>/preview")
@login_required
def image_preview(document_id: str):
    document = _document_or_404(document_id)
    suffix = Path(str(document.get("last_path") or "")).suffix.lower()
    as_attachment = request.args.get("download") == "1"
    if "reader_version" in request.args:
        from .reader_pdf_preview import versioned_pdf_preview

        return versioned_pdf_preview(document, suffix, _document_or_404, _verified_media_response, as_attachment)
    if suffix in VIDEO_SUFFIXES | AUDIO_SUFFIXES | {".pdf"}:
        return _verified_media_response(document, as_attachment=as_attachment)
    return _verified_preview_response(document, as_attachment=as_attachment)


@bp.get("/<document_id>/thumbnail")
@login_required
def document_thumbnail(document_id: str):
    document = _document_or_404(document_id)
    path = PreviewService(_store().root).cached_path(document, "thumbnail")
    if path is None:
        suffix = Path(str(document.get("last_path") or "")).suffix.lower()
        if suffix not in IMAGE_SUFFIXES:
            abort(404)
        return _verified_preview_response(document)
    max_age = 31536000
    response = send_file(path, conditional=True, etag=True, max_age=max_age)
    response.headers["Cache-Control"] = f"private, max-age={max_age}" + (", immutable" if max_age else ", no-cache")
    return response


@bp.get("/<document_id>/collage")
@login_required
def document_collage(document_id: str):
    document = _document_or_404(document_id)
    path = PreviewService(_store().root).cached_path(document, "collage")
    if path is None:
        abort(404)
    response = send_file(path, conditional=True, etag=True, max_age=31536000)
    response.headers["Cache-Control"] = "private, max-age=31536000, immutable"
    return response


@bp.post("/<document_id>/tags")
@login_required
def set_document_tags(document_id: str):
    try: _store().set_tags(document_id, request.form.get("tags", "").split(","), str(g.user["username"]))
    except ValueError as exc: flash(str(exc))
    return redirect(url_for("documents.images"))


@bp.post("/<document_id>/portable-metadata")
@login_required
def export_portable_metadata(document_id: str):
    try:
        sidecar = _store().export_portable_metadata(document_id, str(g.user["username"]))
        flash(f"Portable Metadaten aktualisiert: {sidecar.name}")
    except (OSError, ValueError) as exc:
        flash(f"Metadatenexport fehlgeschlagen: {exc}")
    return redirect(url_for("documents.detail", document_id=document_id))


@bp.post("/portable-metadata/export-all")
@login_required
def export_all_portable_metadata():
    result = _store().export_all_portable_metadata(str(g.user["username"]))
    flash(f"Portable Metadaten: {result['exported']} exportiert, {result['errors']} Fehler.")
    return redirect(url_for("documents.index"))


@bp.post("/<document_id>/analyze-image")
@login_required
def analyze_image(document_id: str):
    english = g.language == "en"
    try:
        document = _store().analyze_image(document_id, str(g.user["username"]))
        analysis = document["image_analysis"]
        if analysis.get("ocr_retry_status") == "unavailable":
            if analysis.get("ocr_characters"):
                flash("OCR could not run again. Previous text for this image was kept." if english else
                      "OCR konnte nicht erneut ausgeführt werden. Der bisherige Text dieses Bildes bleibt erhalten.")
            else:
                flash("OCR could not run again. The previous run found no readable text." if english else
                      "OCR konnte nicht erneut ausgeführt werden. Beim letzten erfolgreichen Lauf wurde kein lesbarer Text gefunden.")
        elif analysis.get("ocr_status") != "completed":
            flash("Local OCR could not run. Check Tesseract and its language packs, then try again." if english else
                  "Lokale OCR konnte nicht ausgeführt werden. Prüfe Tesseract und die Sprachpakete und versuche es erneut.")
        elif analysis.get("ocr_characters"):
            flash("Recognized text is now searchable." if english else "Der erkannte Text ist jetzt durchsuchbar.")
        else:
            flash("OCR ran but found no readable text." if english else
                  "OCR wurde ausgeführt, hat aber keinen lesbaren Text gefunden.")
    except (OSError, RuntimeError, ValueError) as exc:
        current_app.logger.info("Image analysis could not be updated: %s", type(exc).__name__)
        flash("Image analysis could not be updated." if english else "Die Bildanalyse konnte nicht aktualisiert werden.")
    if request.form.get("return_view") == "detail":
        return redirect(url_for("documents.detail", document_id=document_id, _anchor="image-analysis"))
    return redirect(url_for("documents.images"))
