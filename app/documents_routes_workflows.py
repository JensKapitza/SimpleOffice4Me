"""Document HTTP route group extracted from app.documents."""
from __future__ import annotations
import secrets

from flask import make_response
from .android_image_ocr import configured as android_image_ocr_configured
from .documents_core import *  # noqa: F401,F403
from .smart_folder_views import SmartFolderViews
from .contact_birthdays import birthday_review_page, conflicting_birthdays, normal_birthday
from .contact_company_data import company_data_metadata_from_form, company_search_items
from .mail_document_access import private_mail_document
from .form_store import StockAdjustmentCommittedError
from .document_search_return import document_search_return
from .document_copy_events import capture_copy_completed
from .v2.contracts import LogicalObjectId, StorageLocation
from .v2.storage_runtime import (
    restore_document as restore_document_v2,
    restore_document_content as restore_document_content_v2,
)
@bp.route("/<document_id>")
@login_required
def detail(document_id: str):
    document = _document_or_404(document_id)
    store = _store()
    document = store.record_access(document_id, str(g.user["username"]), "seen")
    query = request.args.get("link_query", "").strip()
    linked_documents = store.relationship_targets(document)
    relationships = []
    for relationship in document.get("relationships", []):
        target_id = str(relationship.get("target_document_id", ""))
        target = linked_documents.get(target_id)
        if "target_document_id" in relationship and target is None:
            relationships.append({
                "target": None,
                "unavailable": True,
            })
            continue
        relationships.append({**relationship, "target": target})
    security = _attachment_security()
    try:
        security.scanner.executable()
        detail_can_scan = True
    except (OSError, RuntimeError):
        detail_can_scan = False
    smart_views = SmartFolderViews(store, str(g.user["username"]))
    safe_attachments = _released_eml_attachments(store, document)
    eml_attachments = []
    if Path(str(document.get("last_path", ""))).suffix.casefold() == ".eml":
        from .contact_extensions import _eml_preview
        try:
            eml_attachments = _eml_preview(
                Path(current_app.config["DOCUMENT_ROOT"]), document_id, str(g.user["username"]), include_body=False
            )["attachments"]
        except (OSError, RuntimeError, ValueError):
            current_app.logger.warning("EML attachment metadata unavailable for document %s", document_id)
    preview_context = _document_detail_preview_context(document)
    # The image-analysis card may also display OCR. Give it the same approved
    # excerpt as the main preview rather than unverified raw metadata.
    preview = preview_context["preview"]
    visible_document = {**document, "ocr_text": preview["text"] if preview["kind"] == "image" else ""}
    response = make_response(render_template(
        "documents/detail.html",
        document=visible_document,
        image_ocr_on_device=android_image_ocr_configured(),
        smart_folders=smart_views.activated_folders(),
        document_smart_folders=smart_views.assigned_to(document_id),
        import_origin_path=smart_views.import_origin_view_path(document),
        versions=store.versions(document_id),
        content_recovery_versions=store.content_recovery_versions(document_id),
        relationships=relationships,
        search_return_url=document_search_return(),
        shares=store.document_shares(document_id),
        public_sharing_allowed=not private_mail_document(document),
        retention=store.retention_status(document_id),
        link_query=query,
        link_matches=[item for item in store.search(query, limit=10) if item["document_id"] != document_id] if query else [],
        **preview_context,
        defaults=_settings().settings(),
        document_tasks=[
            row for row in _todos().items(str(g.user["username"]))
            if document_id in row.get("document_ids", [])
            or document_id == str(row.get("source_document_id", ""))
        ],
        malware_scan=security.latest_document_scan(document),
        safe_attachments=safe_attachments,
        eml_attachments=eml_attachments,
        scanner_name=getattr(security.scanner, "display_name", "ClamAV"),
        can_scan=detail_can_scan,
    ))
    response.headers["Cache-Control"] = "private, no-store"
    return response

@bp.route("/<document_id>/attachments", methods=["GET", "POST"])
@login_required
def document_attachments(document_id: str):
    actor = str(g.user["username"])
    document = _document_or_404(document_id)
    if Path(str(document.get("last_path", ""))).suffix.casefold() != ".eml":
        abort(404)
    try:
        if request.method == "GET":
            manifest = _attachment_security().preview_eml(document_id, actor)
            safe_attachments = _released_eml_attachments(_store(), document)
            return render_template("documents/attachments.html", document=document, manifest=manifest, safe_attachments=safe_attachments)
        selected = [int(value) for value in request.form.getlist("parts")]
        results = _attachment_security().extract(request.form.get("manifest_id", ""), selected, actor)
        clean = sum(1 for row in results if row.get("verdict") == "clean")
        infected = sum(1 for row in results if row.get("verdict") == "infected")
        flash(f"{clean} Anhang/Anhänge sicher übernommen; {infected} infizierte Datei(en) bleiben in Quarantäne.")
    except (OSError, PermissionError, RuntimeError, ValueError) as exc:
        flash(f"Anhänge wurden nicht freigegeben: {exc}")
    return redirect(url_for("documents.detail", document_id=document_id))

@bp.get("/security")
@login_required
def security_center():
    actor = str(g.user["username"])
    from .scan_review_hints import suggest_scan_review
    security = _attachment_security()
    status = security.scanner.status()
    scans = security.recent_scans()
    return render_template("documents/security.html", status=status, scans=scans, scan_hints=suggest_scan_review(status, scans), is_admin=_security_admin(actor), scanner_name=getattr(security.scanner, "display_name", "ClamAV"), can_scan=status.get("state") == "available")

@bp.post("/security/scan-now")
@login_required
def security_scan_now():
    actor = str(g.user["username"])
    if not _security_admin(actor): abort(403)
    try: flash(f"Serverprüfung abgeschlossen: {_attachment_security().scan_documents(actor)}")
    except (OSError, RuntimeError, ValueError) as exc: flash(f"Serverprüfung fehlgeschlagen: {exc}")
    return redirect(url_for("documents.security_center"))

@bp.post("/<document_id>/security/scan")
@login_required
def security_scan_document(document_id: str):
    _document_or_404(document_id)
    security = _attachment_security()
    name = getattr(security.scanner, "display_name", "ClamAV")
    try:
        record = security.scan_document(document_id, str(g.user["username"]))
        if record["verdict"] == "clean":
            flash(f"{name}: The document is clean." if g.language == "en" else f"{name}: Das Dokument ist unauffällig.")
        elif record["verdict"] == "infected":
            flash(f"{name}: Malware detected. The document was reported and not modified." if g.language == "en" else f"{name}: Schadsoftware erkannt. Das Dokument wurde gemeldet und nicht verändert.")
        else:
            flash((f"{name} scan failed: " if g.language == "en" else f"{name}-Prüfung fehlgeschlagen: ") + record.get("detail", ""))
    except (OSError, RuntimeError, ValueError) as exc:
        flash((f"{name} scan failed: " if g.language == "en" else f"{name}-Prüfung fehlgeschlagen: ") + str(exc))
    view = request.form.get("return_view", "detail")
    if view == "search":
        return redirect(url_for("documents.document_search", q=request.form.get("q", ""), page=request.form.get("page", "1")))
    if view == "index":
        return redirect(url_for("documents.index", page=request.form.get("page", "1")))
    return redirect(url_for("documents.detail", document_id=document_id))

@bp.post("/security/update")
@login_required
def security_update():
    actor = str(g.user["username"])
    if not _security_admin(actor): abort(403)
    security = _attachment_security()
    name = getattr(security.scanner, "display_name", "ClamAV")
    try:
        output = security.scanner.update()
        _store().history.record("clamav_signatures_updated", actor, "security", "clamav", {"engine": name, "output": output[-1000:]})
        flash(f"{name}-Signaturen wurden aktualisiert.")
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc: flash(f"Signatur-Update fehlgeschlagen: {exc}")
    return redirect(url_for("documents.security_center"))

@bp.post("/<document_id>/relationships")
@login_required
def add_document_relationship(document_id: str):
    _document_or_404(document_id)
    try:
        relation_type = request.form.get("custom_relation_type", "").strip() or request.form.get("relation_type", "related")
        if request.form.get("target", "").strip():
            _store().add_link(
                document_id,
                request.form["target"],
                relation_type,
                request.form.get("label", ""),
                str(g.user["username"]),
                request.form.get("propagates_retention") == "1",
            )
        else:
            _store().add_text_link(document_id, request.form.get("target_text", ""), relation_type, request.form.get("label", ""), str(g.user["username"]))
        flash("Dokumentverknüpfung gespeichert.")
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("documents.detail", document_id=document_id, link_query=request.form.get("link_query", "")))

@bp.post("/<document_id>/notes")
@login_required
def add_note(document_id: str):
    _document_or_404(document_id)
    try:
        _store().add_note(document_id, request.form.get("text", ""), str(g.user["username"]))
        flash("Notiz wurde als eigene Revision gespeichert.")
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("documents.detail", document_id=document_id))

@bp.post("/<document_id>/deadlines")
@login_required
def add_document_deadline(document_id: str):
    _document_or_404(document_id)
    try:
        _store().add_deadline(
            document_id,
            request.form.get("kind", "retention"),
            request.form.get("expires_at", ""),
            request.form.get("label", ""),
            str(g.user["username"]),
        )
        flash("Frist wurde nachvollziehbar am Dokument gespeichert.")
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("documents.detail", document_id=document_id))

@bp.get("/retention")
@login_required
def retention_overview():
    store = _store()
    documents = {item["document_id"]: item for item in store._all_documents()}
    statuses = store.retention_statuses()
    missing = [
        {"document": documents[document_id], "status": status}
        for document_id, status in statuses.items()
        if status["status"] == "deadline_missing"
    ]
    candidates = [
        {
            "document_id": document_id,
            "path": documents[document_id].get("last_path", ""),
            "retention_until": status["retention_until"],
        }
        for document_id, status in statuses.items()
        if status["cleanup_eligible"]
    ]
    from .retention_hints import suggest_retention_gaps
    folder_rules = store.folder_retention_rules()
    archive_folders = sorted(
        {".", *(str(Path(item.get("last_path", "")).parent) for item in documents.values())},
        key=str.casefold,
    )
    return render_template(
        "documents/retention.html",
        candidates=sorted(candidates, key=lambda item: (item["retention_until"], item["path"])),
        missing=sorted(missing, key=lambda item: item["document"].get("last_path", "")),
        folder_rules=folder_rules,
        folders=archive_folders,
        retention_hints=suggest_retention_gaps(statuses, folder_rules, archive_folders),
    )

@bp.post("/retention/rules")
@login_required
def add_retention_rule():
    try:
        _store().add_folder_retention_rule(
            request.form.get("folder", "."),
            request.form.get("kind", "retention"),
            request.form.get("label", ""),
            str(g.user["username"]),
            tag=request.form.get("tag", ""),
            expires_at=request.form.get("expires_at", ""),
            years=request.form.get("years", ""),
        )
        flash("Ordnerregel wurde gespeichert und wird auf Unterordner vererbt.")
    except (OSError, ValueError) as exc:
        flash(str(exc))
    return redirect(url_for("documents.retention_overview"))


@bp.post("/retention/rules/<rule_id>/remove")
@login_required
def remove_retention_rule(rule_id: str):
    try:
        _store().remove_folder_retention_rule(
            request.form.get("folder", "."), rule_id, str(g.user["username"])
        )
        flash("Ordnerregel wurde entfernt. Dokumentfristen blieben unverändert.")
    except (OSError, ValueError) as exc:
        flash(str(exc))
    return redirect(url_for("documents.retention_overview"))


@bp.post("/retention/cleanup")
@login_required
def run_retention_cleanup():
    if request.form.get("confirm") != "AUSSONDERN":
        flash("Zum Verschieben muss AUSSONDERN eingegeben werden.")
        return redirect(url_for("documents.retention_overview"))
    try:
        result = _store().cleanup_expired(
            request.form.get("destination_folder", ""),
            str(g.user["username"]),
            apply=True,
        )
        flash(f"{len(result['moved'])} Dokument(e) wurden verschoben; nichts wurde gelöscht.")
    except (OSError, ValueError) as exc:
        flash(str(exc))
    return redirect(url_for("documents.retention_overview"))


@bp.get("/<document_id>/notes/<note_id>/snapshot.pdf")
@login_required
def download_note_snapshot(document_id: str, note_id: str):
    try:
        path = _store().note_snapshot(document_id, note_id)
        return send_file(path, as_attachment=True, download_name=f"notiz-{note_id}.pdf", mimetype="application/pdf")
    except (OSError, RuntimeError, ValueError):
        abort(404)


@bp.post("/<document_id>/state")
@login_required
def set_state(document_id: str):
    _document_or_404(document_id)
    try:
        _store().set_state(document_id, request.form.get("state", ""), str(g.user["username"]))
        flash("Zustand wurde als eigene Revision gespeichert.")
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("documents.detail", document_id=document_id))


@bp.post("/<document_id>/move")
@login_required
def move_document(document_id: str):
    try:
        actor = str(g.user["username"])
        document = _store().get_document(document_id)
        filename = Path(str(document.get("last_path") or "")).name
        destination_folder = request.form.get("destination_folder", "").strip()
        destination = StorageLocation((Path(destination_folder) / filename).as_posix())
        result = _storage(actor).move(LogicalObjectId(str(document["document_id"])), destination)
        if not result.ok:
            flash(result.error.message)
        else:
            flash(
                f"Dokument verschoben nach {result.value.location.relative_path}. "
                "Die Dokument-ID bleibt unverändert."
            )
    except (OSError, ValueError) as exc:
        flash(str(exc))
    return redirect(url_for("documents.detail", document_id=document_id))


@bp.post("/<document_id>/copy")
@login_required
def copy_document(document_id: str):
    try:
        actor = str(g.user["username"])
        document = _store().get_document(document_id)
        filename = Path(str(document.get("last_path") or "")).name
        destination_folder = request.form.get("destination_folder", "").strip()
        destination = StorageLocation((Path(destination_folder) / filename).as_posix())
        result = _storage(actor).copy(LogicalObjectId(str(document["document_id"])), destination)
        if not result.ok:
            flash(result.error.message)
        else:
            capture_copy_completed(current_app.config["DOCUMENT_ROOT"], actor, result.value.object_id.value)
            flash(
                f"Dokument kopiert nach {result.value.location.relative_path}. "
                "Die Kopie hat eine eigene Dokument-ID."
            )
            return redirect(url_for("documents.detail", document_id=result.value.object_id.value))
    except (OSError, ValueError) as exc:
        flash(str(exc))
    return redirect(url_for("documents.detail", document_id=document_id))


@bp.post("/<document_id>/delete")
@login_required
def delete_document(document_id: str):
    if request.form.get("confirm") != "LOESCHEN":
        flash("Zum Löschen muss LOESCHEN bestätigt werden.")
        return redirect(url_for("documents.detail", document_id=document_id))
    try:
        actor = str(g.user["username"])
        document = _store().get_document(document_id)
        result = _storage(actor).delete(
            LogicalObjectId(str(document["document_id"])),
            expected_version=str(document.get("sha256") or ""),
        )
        if not result.ok:
            flash(result.error.message)
            return redirect(url_for("documents.detail", document_id=document_id))
        flash("Dokument wurde sicher gelöscht und kann über die Wiederherstellung zurückgeholt werden.")
        return redirect(url_for("documents.document_recovery"))
    except (OSError, ValueError) as exc:
        flash(str(exc))
        return redirect(url_for("documents.detail", document_id=document_id))


@bp.post("/<document_id>/share")
@login_required
def create_share(document_id: str):
    _document_or_404(document_id)
    try:
        share = _store().create_share(
            document_id,
            request.form.get("password", ""),
            int(request.form.get("expires_days", "7")),
            str(g.user["username"]),
            request.form.get("note_id", ""),
        )
        flash(f"HTTPS-Link (nur jetzt vollständig sichtbar): {url_for('documents.open_share', share_id=share['share_id'], _external=True)}")
    except (TypeError, ValueError) as exc:
        flash(str(exc))
    return redirect(url_for("documents.detail", document_id=document_id))


@bp.post("/<document_id>/share/<share_id>/renew")
@login_required
def renew_share(document_id: str, share_id: str):
    _document_or_404(document_id)
    try:
        _store().renew_share(document_id, share_id, request.form.get("password", ""), int(request.form.get("expires_days", "7")), str(g.user["username"]))
        flash("Freigabelink mit neuem Passwort reaktiviert.")
    except (TypeError, ValueError) as exc:
        flash(str(exc))
    return redirect(url_for("documents.detail", document_id=document_id))


@bp.post("/<document_id>/offload-versions")
@login_required
def offload_versions(document_id: str):
    if not bool(g.user["is_admin"]):
        abort(403)
    _document_or_404(document_id)
    if request.form.get("confirm") != "AUSLAGERN":
        flash("Zum Auslagern muss AUSLAGERN bestätigt werden.")
        return redirect(url_for("documents.detail", document_id=document_id))
    try:
        result = _store().offload_old_versions(document_id, request.form.get("archive_path", ""), str(g.user["username"]))
        flash(f"{len(result['moved_document_ids'])} alte Version(en) auf {result['archive']['label']} ausgelagert. Die aktuelle Version bleibt lokal.")
    except (OSError, RuntimeError, ValueError) as exc:
        flash(str(exc))
    return redirect(url_for("documents.detail", document_id=document_id))


@bp.route("/share/<share_id>", methods=("GET", "POST"))
def open_share(share_id: str):
    if request.method == "GET":
        store = _store(); store.record_share_view(share_id, request.remote_addr or "")
        return render_template("documents/share.html", share_id=share_id, share=store.share_status(share_id))
    try:
        opened = _store().open_share(share_id, request.form.get("password", ""), request.remote_addr or "")
    except ValueError as exc:
        return render_template("documents/share.html", share_id=share_id, share=_store().share_status(share_id), error=str(exc)), 403
    if "note" in opened:
        return render_template("documents/shared_note.html", note=opened["note"], document=opened["document"], share=opened["share"])
    return send_file(opened["path"], as_attachment=True, download_name=opened["path"].name)


@bp.route("/wiki/notes")
@login_required
def notes_wiki():
    return render_template("documents/notes.html", notes=_store().note_wiki())


@bp.route("/logbook")
@login_required
def logbook():
    try:
        page = max(1, int(request.args.get("page", "1")))
    except ValueError:
        page = 1
    filters = {key: request.args.get(key, "").strip() for key in ("q", "actor", "action", "from_at", "to_at")}
    result = _store().logbook_page(page=page, query=filters["q"], actor=filters["actor"], action=filters["action"], from_at=filters["from_at"], to_at=filters["to_at"])
    return render_template("documents/logbook.html", events=result["events"], page=result["page"], has_next=result["has_next"], filters=filters)


@bp.route("/archives")
@login_required
def archives():
    return render_template("documents/archives.html", main_archive=_store().main_archive(), archives=_store().archives())


@bp.post("/archives/register")
@login_required
def register_archive():
    if not bool(g.user["is_admin"]):
        abort(403)
    try:
        tags = [tag.strip() for tag in request.form.get("tags", "").split(",") if tag.strip()]
        _store().register_external_archive(request.form.get("path", ""), request.form.get("label", ""), tags, str(g.user["username"]))
        flash("Externes Archiv wurde markiert und registriert.")
    except (OSError, ValueError) as exc:
        flash(str(exc))
    return redirect(url_for("documents.archives"))


@bp.post("/archives/discover")
@login_required
def discover_archives():
    _store().discover_archives(str(g.user["username"]))
    flash("Angeschlossene Laufwerke wurden nach Archivmarkern geprüft.")
    return redirect(url_for("documents.archives"))


@bp.route("/sources/ssh")
@login_required
def ssh_sources():
    return render_template("documents/ssh_sources.html", sources=_store().ssh_sources())


@bp.post("/sources/ssh")
@login_required
def register_ssh_source():
    try:
        _store().register_ssh_source(
            request.form.get("name", ""), request.form.get("host", ""), request.form.get("username", ""),
            request.form.get("remote_path", ""), request.form.get("key_path", ""), str(g.user["username"]),
        )
        flash("SSH-Quelle registriert. Für die Synchronisation wird ein SSH-Schlüssel verwendet.")
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("documents.ssh_sources"))


@bp.post("/sources/ssh/<source_id>/sync")
@login_required
def sync_ssh_source(source_id: str):
    try:
        imported = _store().sync_ssh_source(source_id, str(g.user["username"]))
        flash(f"SSH-Import abgeschlossen: {imported} Datei(en) übernommen.")
    except (OSError, RuntimeError, ValueError) as exc:
        flash(str(exc))
    return redirect(url_for("documents.ssh_sources"))


@bp.post("/sources/ssh/<source_id>/remove")
@login_required
def remove_ssh_source(source_id: str):
    try:
        _store().remove_ssh_source(source_id, str(g.user["username"]))
        flash("SSH-Quelle entfernt. Auf dem entfernten System und im Archiv wurden keine Dateien gelöscht.")
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("documents.ssh_sources"))


@bp.route("/contacts")
@login_required
def contacts():
    actor = str(g.user["username"])
    query = request.args.get("q", "").strip()
    try:
        page = max(1, int(request.args.get("page", "1")))
    except ValueError:
        page = 1
    page_size = 50
    store = _contacts()
    visible_contacts = store.contacts(actor)
    matches = store.search(query, actor, contacts=visible_contacts)
    total = len(matches)
    pages = max(1, (total + page_size - 1) // page_size)
    page = min(page, pages)
    start = (page - 1) * page_size
    contacts = matches[start:start + page_size]
    address_values = sorted({address.get("value", "") for contact in contacts for address in contact.get("addresses", []) if address.get("value")}, key=str.casefold)
    carddav_endpoint = url_for("carddav.endpoint", path=f"addressbooks/{g.user['username']}/default/", _external=True)
    company_contacts = [{"contact_id": item["contact_id"], "name": store.company_name(item)} for item in visible_contacts if store.company_name(item)]
    return render_template(
        "documents/contacts.html", contacts=contacts, query=query,
        schema=store.schema(), carddav=store.carddav(), carddav_endpoint=carddav_endpoint,
        address_matches=store.address_matches(contacts), address_values=address_values,
        page=page, pages=pages, total=total, company_contacts=company_contacts,
    )


@bp.get("/contacts/birthdays")
@login_required
def contact_birthdays():
    visible = _contacts().contacts(str(g.user["username"]))
    eligible = [item for item in visible if normal_birthday(item.get("fields", {}).get("birthday"))]
    eligible.sort(key=lambda item: (item["fields"]["birthday"][-5:], item["fields"].get("display_name", "").casefold()))
    review_only = request.args.get("view") == "review"
    try:
        page = max(1, int(request.args.get("page", "1")))
    except ValueError:
        page = 1
    rows, page, last, warning_count = birthday_review_page(eligible, page, review_only)
    response = make_response(render_template("documents/contact_birthdays.html", rows=rows, page=page, last=last,
                                             review_only=review_only, warning_count=warning_count))
    response.headers["Cache-Control"] = "private, no-store"
    return response


@bp.get("/forms")
@login_required
def forms():
    from .form_usage_hints import suggest_unused_forms

    definitions = _forms().definitions()
    counts = {item["form_id"]: len(_forms().records(item["form_id"])) for item in definitions}
    return render_template("documents/forms.html", forms=definitions, counts=counts,
                           usage_hints=suggest_unused_forms(definitions, counts))


@bp.route("/forms/<form_id>", methods=("GET", "POST"))
@login_required
def form_records(form_id: str):
    try:
        form = _forms().definition(form_id)
    except ValueError:
        abort(404)
    if request.method == "POST":
        try:
            _forms().save_record(form_id, request.form.to_dict(), str(g.user["username"]))
            flash(f"{form['name']} gespeichert.")
        except ValueError as exc:
            flash(str(exc))
        return redirect(url_for("documents.form_records", form_id=form_id))
    records = _forms().records(form_id)
    return render_template("documents/form_records.html", form=form, records=records,
                           relation_choices=_form_relation_choices(form, str(g.user["username"])),
                           invoice_products=_invoice_products() if form.get("layout") == "invoice" else [])


@bp.route("/forms/<form_id>/<record_id>", methods=("GET", "POST"))
@login_required
def form_record_detail(form_id: str, record_id: str):
    try:
        form = _forms().definition(form_id)
        record = _forms().record(form_id, record_id)
    except ValueError:
        abort(404)
    if request.method == "POST":
        try:
            if form_id == "product" and not request.form.get("_expected_updated_at", ""):
                raise ValueError("record version is missing; reload before saving")
            record = _forms().save_record(
                form_id, request.form.to_dict(), str(g.user["username"]), record_id,
                expected_updated_at=request.form.get("_expected_updated_at", ""),
            )
            flash("Formular gespeichert. Der vorherige Stand bleibt in der Historie.")
        except ValueError as exc:
            flash(str(exc))
        return redirect(url_for("documents.form_record_detail", form_id=form_id, record_id=record_id))
    return render_template("documents/form_record_detail.html", form=form, record=record,
                           relation_choices=_form_relation_choices(form, str(g.user["username"])),
                           invoice_products=_invoice_products() if form.get("layout") == "invoice" else [],
                           stock_request_id=secrets.token_urlsafe(24))


@bp.post("/forms/product/<record_id>/stock-adjustments")
@login_required
def adjust_product_stock(record_id: str):
    try:
        _forms().adjust_product_stock(
            record_id=record_id,
            magnitude=request.form.get("magnitude", ""),
            direction=request.form.get("direction", ""),
            reason=request.form.get("reason", ""),
            actor=str(g.user["username"]),
            expected_updated_at=request.form.get("_expected_updated_at", ""),
            request_id=request.form.get("_request_id", ""),
        )
        flash("Lagerbewegung gespeichert. Eine Wiederholung derselben Anfrage ändert den Bestand nicht.")
    except StockAdjustmentCommittedError:
        current_app.logger.exception("Stock movement committed but secondary revision history failed for product %s", record_id)
        flash("Bestand und Bewegungsprotokoll sind gespeichert. Nur die zusätzliche Formularhistorie ist nicht verfügbar; dieselbe Anfrage kann sicher wiederholt werden.")
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("documents.form_record_detail", form_id="product", record_id=record_id))


@bp.post("/forms/definitions")
@login_required
def save_form_definition():
    try:
        definition = json.loads(request.form.get("definition", "{}"))
        form = _forms().save_definition(definition, str(g.user["username"]))
        flash(f"Formularvorlage {form['name']} gespeichert.")
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        flash(f"Formularvorlage ungültig: {exc}")
    return redirect(url_for("documents.forms"))


@bp.get("/contacts/<contact_id>")
@login_required
def contact_detail(contact_id: str):
    actor = str(g.user["username"])
    try:
        contact = _contacts().get(contact_id, actor)
    except ValueError:
        abort(404)
    users = [row["username"] for row in get_db().execute("SELECT username FROM user ORDER BY username COLLATE NOCASE").fetchall()]
    store = _contacts(); visible = store.contacts(actor); company_id = str(contact.get("fields", {}).get("company_contact_id", ""))
    linked_company = next((item for item in visible if item.get("contact_id") == company_id), None)
    company_contacts = [{"contact_id": item["contact_id"], "name": store.company_name(item)} for item in visible if item.get("contact_id") != contact_id and store.company_name(item)]
    contact_tasks = _todos().items(actor, contact_id=contact_id)
    task_invoices: dict[str, list[dict[str, Any]]] = {}
    if store.can_manage(contact_id, actor):
        from .business_document_generation import invoices as business_invoices

        for row in business_invoices(_store().root):
            task_id = str(row.get("task_id", ""))
            if task_id and row.get("contact_id") == contact_id:
                task_invoices.setdefault(task_id, []).append(row)
    return render_template("documents/contact_detail.html", contact=contact, users=users, has_photo=store.has_photo(contact), is_owner=not contact.get("owner") or contact.get("owner") == actor,
                           contact_tasks=contact_tasks, task_invoices=task_invoices, task_lists=_todos().lists(actor), company_contacts=company_contacts,
                           company_people=store.company_people(contact, actor), linked_company=linked_company,
                           birthday_conflicts=conflicting_birthdays(contact, visible)[:20])


@bp.get("/contacts/company-search")
@login_required
def company_contact_search():
    query = request.args.get("q", "").strip()
    if len(query) < 2 or len(query) > 200:
        return jsonify({"items": [], "provider": "local_contacts"})
    actor = str(g.user["username"]); store = _contacts(); excluded = request.args.get("exclude", "").strip()
    # This lookup stays local; external provider links are a separate explicit
    # user action and are never contacted by this endpoint.
    return jsonify({
        "items": company_search_items(store, query, actor, excluded),
        "provider": "local_contacts",
    })


@bp.get("/contacts/<contact_id>/photo")
@login_required
def contact_photo(contact_id: str):
    try:
        payload, media_type = _contacts().photo(contact_id, str(g.user["username"]))
    except ValueError:
        abort(404)
    return Response(payload, mimetype=media_type, headers={"Content-Security-Policy": "default-src 'none'", "X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=300"})


_MANUAL_ADDRESS_FIELDS = {"street": 300, "postal": 20, "city": 100, "state": 100, "country": 2}
_MANUAL_ADDRESS_LABELS = {"Privat", "Geschäftlich", "Weitere"}


def _manual_address_from_form(values: dict[str, Any], format_address) -> dict[str, Any] | None:
    """Build one user-confirmed address from the contact create form, if any.

    Values come from explicit form inputs (typed by hand or adopted per
    field from an Engel suggestion); nothing is invented. Unknown labels
    fall back to "Privat". Returns None when all inputs are empty.
    """
    label = str(values.pop("contact_address_label", "") or "").strip() or "Privat"
    if label not in _MANUAL_ADDRESS_LABELS:
        label = "Privat"
    components: dict[str, str] = {}
    for key, limit in _MANUAL_ADDRESS_FIELDS.items():
        value = str(values.pop(f"contact_address_{key}", "") or "").strip()
        if len(value) > limit:
            raise ValueError(f"Die Anschrift-Angabe für {key} ist zu lang.")
        if value:
            components[key] = value
    country = components.get("country", "")
    if country and not (len(country) == 2 and country.isalpha() and country.isascii()):
        raise ValueError("Das Land muss als zweistelliger ISO-Code angegeben werden.")
    if not components:
        return None
    return {"label": label, "value": format_address(components), "components": components}


@bp.post("/contacts")
@login_required
def save_contact():
    contact_id = request.form.get("contact_id", "")
    try:
        store = _contacts(); actor = str(g.user["username"]); values = request.form.to_dict(); company_id = values.get("company_contact_id", "").strip()
        raw_birthday = values.get("birthday", "").strip()
        if raw_birthday and not normal_birthday(raw_birthday):
            raise ValueError("Geburtstag als JJJJ-MM-TT oder --MM-TT eingeben.")
        if "birthday" in values:
            values["birthday"] = raw_birthday
        existing = None
        if contact_id:
            existing = store.get(contact_id, actor)
            for key, raw in existing.get("fields", {}).items():
                if key == "vcard_uid" or (
                    key.startswith("vcard_")
                    and store._vcard_property_name(str(raw)) == "PHOTO"
                ):
                    values.setdefault(f"custom_{key}", str(raw))
        metadata = company_data_metadata_from_form(values, existing, store.format_postal_address)
        manual_address = _manual_address_from_form(values, store.format_postal_address)
        if manual_address is not None and not contact_id:
            metadata.setdefault("append_addresses", []).append(manual_address)
        candidates = store.contacts(actor); company_contact = None
        if company_id:
            if company_id == contact_id: raise ValueError("Ein Kontakt kann nicht sich selbst als Firma zugeordnet werden")
            company_contact = next((item for item in candidates if item.get("contact_id") == company_id), None)
            if company_contact is None: raise ValueError("Die ausgewählte Firma ist nicht verfügbar")
            values["company"] = store.company_name(company_contact); values["custom_company_contact_id"] = company_id
        else:
            typed = str(values.get("company", "")).strip().casefold()
            exact = [item for item in candidates if item.get("contact_id") != contact_id and store.company_name(item).casefold() == typed] if typed else []
            if len(exact) == 1:
                company_contact = exact[0]; values["company"] = store.company_name(company_contact); values["custom_company_contact_id"] = company_contact["contact_id"]
        contact = store.upsert(values, actor, contact_id, metadata=metadata or None)
        if company_contact and not contact.get("addresses") and company_contact.get("addresses"):
            source_address = company_contact["addresses"][0]
            store.add_address(contact["contact_id"], "Firma", str(source_address.get("value", "")), actor, components=source_address.get("components", {}))
            contact = store.get(contact["contact_id"], actor)
        flash("Kontakt gespeichert.")
    except ValueError as exc:
        flash(str(exc))
        contact = None
    if contact_id and contact is not None:
        return redirect(url_for("documents.contact_detail", contact_id=contact["contact_id"]))
    return redirect(url_for("documents.contacts"))


@bp.get("/contacts/export.vcf")
@login_required
def export_contacts():
    payload = _contacts().export_vcards(str(g.user["username"])).encode("utf-8")
    return send_file(io.BytesIO(payload), as_attachment=True, download_name="simpleoffice-kontakte.vcf", mimetype="text/vcard; charset=utf-8")


@bp.post("/contacts/import")
@login_required
def import_contacts():
    uploaded = request.files.get("contacts_file")
    if uploaded is None or not uploaded.filename:
        flash("Bitte eine .vcf-Datei auswählen.")
        return redirect(url_for("documents.contacts"))
    try:
        imported = _contacts().import_vcards(uploaded.read().decode("utf-8-sig"), str(g.user["username"]))
        flash(f"{imported} Kontakt(e) importiert.")
    except (UnicodeDecodeError, ValueError):
        flash("Kontaktimport fehlgeschlagen. Datei und vCard-Format prüfen.")
    return redirect(url_for("documents.contacts"))


@bp.post("/contacts/import/ldif/preview")
@login_required
def preview_ldif_contacts():
    from .ldif_contacts import MAX_LDIF_BYTES, convert_ldif

    uploaded = request.files.get("ldif_file")
    try:
        if uploaded is None or not uploaded.filename:
            raise ValueError("LDIF file required")
        actor = str(g.user["username"])
        _, preview = convert_ldif(uploaded.stream.read(MAX_LDIF_BYTES + 1), actor, request.form.get("source_book", ""))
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
        cards, preview = convert_ldif(uploaded.stream.read(MAX_LDIF_BYTES + 1), actor, request.form.get("source_book", ""))
        imported = _contacts().import_vcards(cards, actor)
        flash(f"{imported} Kontakt(e) aus LDIF importiert." if g.language != "en" else f"{imported} contact(s) imported from LDIF.")
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("documents.contacts") + "#contacts-import")


@bp.post("/contacts/<contact_id>/addresses")
@login_required
def add_contact_address(contact_id: str):
    try:
        components = {key: request.form.get(key, "") for key in ("street", "city", "state", "postal", "country")}
        _contacts().add_address(contact_id, request.form.get("label", ""), request.form.get("address", ""), str(g.user["username"]), components)
        flash("Adresse gespeichert.")
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("documents.contact_detail", contact_id=contact_id))


@bp.post("/contacts/<contact_id>/sharing")
@login_required
def share_contact(contact_id: str):
    actor = str(g.user["username"])
    valid_users = {row["username"] for row in get_db().execute("SELECT username FROM user").fetchall()}
    managers = request.form.getlist("managers")
    unknown = sorted(set(managers) - valid_users)
    try:
        if unknown:
            raise ValueError(f"unknown users: {', '.join(unknown)}")
        _contacts().share(contact_id, managers, actor)
        flash("Verwaltungsfreigabe gespeichert.")
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("documents.contact_detail", contact_id=contact_id))


@bp.post("/contacts/schema")
@login_required
def save_contact_schema():
    try:
        aliases = json.loads(request.form.get("aliases", "{}"))
        if not isinstance(aliases, dict) or not all(isinstance(value, list) for value in aliases.values()):
            raise ValueError("aliases must be a JSON object whose values are lists")
        _contacts().save_schema(request.form.get("required", "").split(","), aliases, str(g.user["username"]))
        flash("Kontaktfeld-Zuordnung gespeichert.")
    except (json.JSONDecodeError, ValueError) as exc:
        flash(str(exc))
    return redirect(url_for("documents.contacts"))


@bp.post("/contacts/carddav")
@login_required
def activate_carddav():
    try:
        _contacts().activate_carddav(str(g.user["username"]), request.form.get("password", ""), str(g.user["username"]))
        endpoint = url_for("carddav.endpoint", path=f"addressbooks/{g.user['username']}/default/", _external=True)
        flash(f"CardDAV aktiviert. Thunderbird-URL: {endpoint}")
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("documents.contacts"))


@bp.route("/calendar")
@login_required
def calendar():
    actor = str(g.user["username"])
    reminder_now = datetime.now(timezone.utc)
    try:
        reminders = _calendar().due_alarms(actor, reminder_now - timedelta(hours=12), reminder_now + timedelta(days=7))
    except ValueError as exc:
        reminders = []
        flash(f"Erinnerungen konnten nicht berechnet werden: {exc}")
    calendars = _calendars().calendars(actor)
    calendar_map = {item["calendar_id"]: item for item in calendars}
    today = date.today()
    requested_month = request.args.get("month", today.strftime("%Y-%m"))
    try:
        shown_month = date.fromisoformat(f"{requested_month}-01")
    except ValueError:
        shown_month = today.replace(day=1)
    events_by_day: dict[int, list[dict]] = {}
    visible_events = _calendar().events(actor)
    deleted_events = sorted(
        (event for event in visible_events if event.get("status") == "deleted"),
        key=lambda event: event.get("status_changed_at") or event.get("updated_at") or "",
        reverse=True,
    )
    for event in deleted_events:
        calendar_id = event.get("calendar_id") or "default"
        collection = calendar_map.get(calendar_id)
        event["calendar_name"] = collection.get("name", calendar_id) if collection else calendar_id
        event["can_restore"] = bool(
            _calendar().can_restore(event)
            and _calendar()._can_edit(event, actor)
            and collection
            and _calendars().can_write(collection, actor)
        )
    events = [event for event in visible_events if event.get("status", "active") not in {"cancelled", "deleted", "moved"}]
    month_lower = datetime(shown_month.year, shown_month.month, 1, tzinfo=timezone.utc)
    next_month = (shown_month.replace(day=28) + timedelta(days=4)).replace(day=1)
    month_upper = datetime(next_month.year, next_month.month, 1, tzinfo=timezone.utc)
    try:
        occurrences = _calendar().occurrences(actor, month_lower, month_upper)
    except ValueError as exc:
        occurrences = []; flash(f"Serientermine konnten nicht dargestellt werden: {exc}")
    for event in events:
        collection = calendar_map.get(event.get("calendar_id") or "default", {"name": "Persönlich", "color": "#2563eb"})
        event["calendar_name"] = collection["name"]; event["calendar_color"] = collection["color"]
    for event in occurrences:
        collection = calendar_map.get(event.get("calendar_id") or "default", {"name": "Persönlich", "color": "#2563eb"})
        event["calendar_name"] = collection["name"]; event["calendar_color"] = collection["color"]
        try:
            event_day = datetime.fromisoformat(event["start"].replace("Z", "+00:00")).date()
        except (KeyError, ValueError):
            continue
        if event_day.year == shown_month.year and event_day.month == shown_month.month:
            events_by_day.setdefault(event_day.day, []).append(event)
    previous = (shown_month.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    following = (shown_month.replace(day=28) + timedelta(days=4)).replace(day=1).strftime("%Y-%m")
    users = [row["username"] for row in get_db().execute("SELECT username FROM user ORDER BY username COLLATE NOCASE").fetchall()]
    video_chat_users = [
        row["username"]
        for row in get_db().execute(
            "SELECT username FROM user WHERE is_disabled=0 ORDER BY username COLLATE NOCASE"
        ).fetchall()
    ]
    for event in events:
        # Events created before calendar sharing was introduced do not have
        # these fields.  Normalize only the in-memory view so opening the
        # calendar stays backwards compatible without rewriting user data.
        event["access"] = event.get("access") if isinstance(event.get("access"), dict) else {}
        event["managers"] = event.get("managers") if isinstance(event.get("managers"), list) else []
        if event.get("requester_email") or event.get("source") == "external_booking":
            event["origin"] = "external"; event["origin_label"] = "Externe Buchung"; event["origin_class"] = "text-bg-warning"
        elif event.get("source_uid") or event.get("source") == "ical_import":
            event["origin"] = "imported"; event["origin_label"] = "Importiert"; event["origin_class"] = "text-bg-secondary"
        elif event.get("owner") and event.get("owner") != actor:
            event["origin"] = "shared"; event["origin_label"] = f"Von {event['owner']}"; event["origin_class"] = "text-bg-info"
        else:
            event["origin"] = "own"; event["origin_label"] = "Von mir angelegt"; event["origin_class"] = "text-bg-primary"
        event["can_edit"] = _calendar()._can_edit(event, actor)
        event["is_owner"] = (event.get("owner") or actor) == actor
        event["access_role"] = "owner" if event["is_owner"] else event.get("access", {}).get(actor, "edit" if actor in event.get("managers", []) else "read")
        if event.get("status") == "confirmed" and event.get("requester_email"):
            ics_url = url_for("documents.download_booking_confirmation", event_id=event["event_id"], _external=True)
            subject = f"Terminbestätigung: {event['title']}"
            body = f"Hallo {event.get('requester_name') or ''},\n\ndein Termin wurde bestätigt. Die Kalendereinladung kannst du hier herunterladen:\n{ics_url}\n"
            event["confirmation_mailto"] = "mailto:" + event["requester_email"] + "?" + urlencode({"subject": subject, "body": body})
    contacts = _contacts().contacts(actor)
    contact_map = {contact["contact_id"]: contact for contact in contacts}
    for event in events:
        contact = contact_map.get(event.get("contact_id"), {})
        fields = contact.get("fields", {})
        contact_name = str(fields.get("display_name") or "").strip()
        event["invite_recipient"] = str(fields.get("email") or "").strip()
        event["invite_search_label"] = " · ".join(
            value for value in (str(event.get("title") or "Termin"), contact_name, str(event.get("start") or "")) if value
        )
    label_counts = Counter(event["invite_search_label"] for event in events)
    for event in events:
        if label_counts[event["invite_search_label"]] > 1:
            event["invite_search_label"] += f" · #{str(event.get('event_id') or '')[:8]}"
    from .calendar_followups import single_followup_source
    from .calendar_overlaps import suggest_calendar_overlaps
    from .itip_wait_hints import suggest_itip_review
    itip_messages = _itip().messages(actor)

    readable_calendars = set(calendar_map)
    followup_sources = {event["event_id"] for event in events if single_followup_source(event, readable_calendars)}
    followup_tasks = _todos().open_calendar_followup_ids(actor) if followup_sources else {}
    return render_template("documents/calendar.html", followup_sources=followup_sources, followup_tasks=followup_tasks, events=events, deleted_events=deleted_events, calendars=calendars, contacts=contacts, users=users, video_chat_users=video_chat_users, current_username=actor, current_user_email=str(g.user["email"] or ""), mail_accounts=_mail().accounts(actor), local_calendar_address=local_calendar_address(actor), scheduling_access=_scheduling_access().get(actor), google_sync=_google_calendar().status(actor, user_id=int(g.user["id"])), booking=_calendar().booking_settings(), booking_url=url_for("documents.book_calendar_slot", _external=True), pending=_calendar().pending_bookings(), itip_messages=itip_messages, itip_hints=suggest_itip_review(itip_messages, actor), reminders=reminders, reminder_now=reminder_now.isoformat(timespec="seconds"), defaults=_settings().settings(), calendar_weeks=monthcalendar(shown_month.year, shown_month.month), today_day=today.day if shown_month == today.replace(day=1) else None, calendar_events=events_by_day, shown_month=shown_month.strftime("%Y-%m"), shown_month_name=f"{month_name[shown_month.month]} {shown_month.year}", previous_month=previous, following_month=following, overlap_suggestions=suggest_calendar_overlaps(events))
