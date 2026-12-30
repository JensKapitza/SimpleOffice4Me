"""Authenticated file and folder import routes."""
from __future__ import annotations
import hashlib
import re
from uuid import UUID, uuid4, uuid5
from .documents_core import *  # noqa: F401,F403
from .v3_inbox_web import begin_web_inbox_upload, complete_web_inbox_upload, fail_web_inbox_upload
from .v2.contracts import ErrorCode, StorageLocation
from .folder_import_batch_settings import FolderBatchSettings, bind_folder_batch_settings
from .folder_import_batch_paths import FolderBatchPathConflict, reserve_folder_batch_paths
from .folder_import_recovery import (
    FolderImportProvenanceError,
    FolderImportMetadataConflict,
    existing_matching_folder_import,
    folder_import_origin,
    confirm_new_folder_import,
)

MAX_PREVIEW_FILES = 1000
PREVIEW_DUP_SCAN_CAP = 10000
PREVIEW_STATE_PATTERN = re.compile(r"[A-Za-z0-9ÄÖÜäöüß._ \-]+")
MAX_PREVIEW_TAGS = 10
MAX_PREVIEW_TAG_LEN = 40


def _decode_folder_manifests(file_count):
    """Decode folder-import manifests exactly as the storing upload does."""
    from .folder_import_validation import (
        decode_relative_path_manifest,
        decode_source_identity_manifest,
        decode_source_modified_manifest,
        validate_source_identity_groups,
    )

    for field in ("relative_paths", "source_ids", "source_modified_ms"):
        if len(request.form.getlist(field)) > 1:
            return None, "Ordnerimport unvollständig: Mehrfach übermittelte Manifestfelder."

    relative_paths, error = decode_relative_path_manifest(
        request.form.get("relative_paths", ""), file_count
    )
    if error:
        return None, error
    source_identities, error = decode_source_identity_manifest(
        request.form.get("source_ids", ""), file_count
    )
    if error:
        return None, error
    source_modified_times, error = decode_source_modified_manifest(
        request.form.get("source_modified_ms"), file_count
    )
    if error:
        return None, error
    error = validate_source_identity_groups(relative_paths, source_identities)
    if error:
        return None, error
    return (relative_paths, source_identities, source_modified_times), ""


def _parse_preview_overrides(form):
    """Batch metadata for one import; never changes stored settings."""
    tags_value = form.get("preview_tags", "")
    state_value = form.get("preview_state", "")
    tags = [tag.strip() for tag in tags_value.split(",") if tag.strip()]
    if len(tags) > MAX_PREVIEW_TAGS or any(
        len(tag) > MAX_PREVIEW_TAG_LEN or any(ord(char) < 32 or ord(char) == 127 for char in tag)
        for tag in tags
    ):
        return None, "Ungültige Vorschau-Tags."
    state = state_value.strip()
    if state and (len(state) > 80 or not PREVIEW_STATE_PATTERN.fullmatch(state)):
        return None, "Ungültiger Vorschau-Status."
    return {"tags": tags, "state": state}, ""


def _folder_metadata_conflict_message(upload_name):
    if g.language == "en":
        return (f"{upload_name}: Original is already stored, but import metadata is incomplete. "
                "Review the existing document before retrying; do not start a new import.")
    return (f"{upload_name}: Original bereits gespeichert, Importmetadaten sind unvollständig. "
            "Vor erneutem Versuch das vorhandene Dokument prüfen; keinen neuen Import starten.")


def _library_content_hashes(document_store):
    """Read the bounded shared index without initializing or recovering it."""
    from .folder_import_preview_index import preview_content_hashes

    return preview_content_hashes(document_store, PREVIEW_DUP_SCAN_CAP)


@bp.post("/upload/preview")
@login_required
def upload_preview():
    """Validate a folder batch and describe it without storing anything."""
    from .folder_import_validation import validate_upload_batch

    files = [item for item in request.files.getlist("files") if item and item.filename]
    if request.form.get("folder_import") != "1" or not files:
        return jsonify({"ok": False, "error": "Vorschau nur für Ordnerimporte mit Dateien."}), 400
    if len(files) > MAX_PREVIEW_FILES:
        return jsonify({"ok": False, "error": "Zu viele Dateien für eine Vorschau (maximal 1000)."}), 400
    manifests, error = _decode_folder_manifests(len(files))
    if error:
        return jsonify({"ok": False, "error": error}), 400
    relative_paths, _, source_modified_times = manifests
    error = validate_upload_batch(files, relative_paths, folder_import=True)
    if error:
        return jsonify({"ok": False, "error": error}), 400
    max_bytes = int(current_app.config["MAX_CONTENT_LENGTH"])
    known, dup_unknown = _library_content_hashes(_store())
    described = []
    seen_content: set[tuple[str, int]] = set()
    total_bytes = 0
    for item_index, item in enumerate(files):
        digest, size = hashlib.sha256(), 0
        try:
            item.stream.seek(0)
            while True:
                block = item.stream.read(1024 * 1024)
                if not block:
                    break
                size += len(block)
                if size > max_bytes:
                    return jsonify({"ok": False, "error": f"{item.filename}: Datei zu groß."}), 400
                digest.update(block)
        except (OSError, ValueError) as exc:
            current_app.logger.warning("Folder preview could not read upload (%s)", type(exc).__name__)
            return jsonify({
                "ok": False,
                "error": f"Datei {item_index + 1} konnte nicht gelesen werden. Bitte erneut versuchen.",
            }), 503
        total_bytes += size
        hex_digest = digest.hexdigest()
        content_key = (hex_digest, size)
        duplicate_in_batch = content_key in seen_content
        seen_content.add(content_key)
        modified = source_modified_times[item_index]
        described.append({
            "name": item.filename.replace(chr(92), "/").rsplit("/", 1)[-1],
            "path": relative_paths[item_index].replace(chr(92), "/"),
            "size": size,
            "sha256": hex_digest[:16],
            "modified_ms": modified if isinstance(modified, int) else None,
            "duplicate": None if dup_unknown else content_key in known,
            "duplicate_in_batch": duplicate_in_batch,
        })
    defaults = _settings().settings()["documents"]
    response = jsonify({"ok": True, "files": described,
                        "batch": {"count": len(described), "bytes": total_bytes,
                                  "duplicates_unknown": dup_unknown},
                        "defaults": {"tags": defaults["default_tags"],
                                     "state": defaults["default_state"]}})
    response.headers["Cache-Control"] = "private, no-store"
    return response


@bp.post("/case-files/<case_id>/upload", endpoint="upload_to_case")
@bp.post("/upload")
@login_required
def upload(case_id=None):
    if case_id is not None:
        from .documents_routes_cases import require_case_upload_target

        require_case_upload_target(case_id)
    files = [item for item in request.files.getlist("files") if item and item.filename]
    batch_upload = request.form.get("batch_upload") == "1"
    if case_id is not None and (len(files) != 1 or batch_upload
                                or request.form.get("folder_import") == "1"
                                or request.form.get("archive") == "1"):
        abort(400)
    json_response = batch_upload or (
        request.form.get("folder_import") == "1" and bool(request.form.get("import_id"))
    )

    def failure(message: str, status: int = 400):
        if json_response:
            return jsonify({"ok": False, "stored": 0, "expected": len(files),
                            "retryable": False, "error": message}), status
        flash(message)
        return redirect(url_for("documents.index"))

    if not files:
        return failure("Bitte mindestens eine Datei auswählen.")
    from .folder_import_validation import validate_upload_batch
    folder_import = request.form.get("folder_import") == "1"
    relative_paths = []
    source_identities = [""] * len(files)
    source_modified_times = [None] * len(files)
    if folder_import:
        manifests, error = _decode_folder_manifests(len(files))
        if error:
            return failure(error)
        relative_paths, source_identities, source_modified_times = manifests
    error = validate_upload_batch(files, relative_paths, folder_import=folder_import)
    if error:
        return failure(error)
    overrides, error = _parse_preview_overrides(request.form)
    if error:
        return failure(error)
    import_root = ""
    import_id = ""
    resumable_import = False
    if folder_import:
        supplied_import_id = request.form.get("import_id", "")
        if supplied_import_id and (len(supplied_import_id) != 32 or any(char not in "0123456789abcdef" for char in supplied_import_id)):
            return failure("Ungültige Importkennung.")
        # Bind client batch IDs to the authenticated actor and server secret.
        # A caller must not be able to select another user's or an old import directory.
        if supplied_import_id:
            resumable_import = True
            namespace = uuid5(UUID(int=0), str(current_app.secret_key))
            import_id = uuid5(namespace, str(g.user["username"]) + ":" + supplied_import_id).hex
        else:
            import_id = uuid4().hex
        import_root = "imports/" + import_id
    stored = 0
    case_document = None
    errors = []
    retryable = True
    actor = str(g.user["username"])
    defaults = _settings().settings()["documents"]
    storage = _storage(actor)
    archive = request.form.get("archive") == "1"
    if folder_import and archive:
        return failure("Ordnerimport und Archivablage können nicht kombiniert werden.")
    batch = FolderBatchSettings(
        tuple(overrides["tags"] or defaults["default_tags"]), overrides["state"] or defaults["default_state"],
    )
    retained_metadata = False
    if resumable_import:
        try:
            saved = bind_folder_batch_settings(current_app.config["DOCUMENT_ROOT"], import_id, batch)
        except (OSError, ValueError) as exc:
            current_app.logger.warning("Folder batch settings unavailable (%s)", type(exc).__name__)
            return jsonify({"ok": False, "stored": 0, "expected": len(files), "retryable": True,
                            "error": "Importeinstellungen konnten nicht gesichert werden. Bitte erneut versuchen."}), 503
        retained_metadata = saved != batch
        batch = saved
        try:
            reserve_folder_batch_paths(current_app.config["DOCUMENT_ROOT"], import_id,
                                       relative_paths, source_identities)
        except FolderBatchPathConflict:
            return failure("Datei- oder Ordnerpfad steht mit einem früheren Importstapel im Konflikt.", 409)
        except (OSError, ValueError) as exc:
            current_app.logger.warning("Folder batch paths unavailable (%s)", type(exc).__name__)
            return jsonify({"ok": False, "stored": 0, "expected": len(files), "retryable": True,
                            "error": "Importpfade konnten nicht gesichert werden. Bitte erneut versuchen."}), 503
    max_bytes = int(current_app.config["MAX_CONTENT_LENGTH"])
    document_store = _store()
    for item_index, item in enumerate(files):
        upload_name = item.filename.replace(chr(92), "/").rsplit("/", 1)[-1] if folder_import else item.filename
        relative_path = relative_paths[item_index].replace(chr(92), "/") if folder_import else ""
        existing = None
        if resumable_import:
            try:
                existing = existing_matching_folder_import(
                    document_store, storage,
                    import_root + "/" + relative_path, relative_path, import_id,
                    actor, source_identities[item_index], item.stream, current_app.logger,
                    source_modified_ms=source_modified_times[item_index], batch_settings=batch,
                )
            except FolderImportMetadataConflict:
                message = _folder_metadata_conflict_message(upload_name)
                errors.append(message)
                flash(message)
                continue
            except FolderImportProvenanceError:
                message = f"{upload_name}: Herkunft konnte nicht bestätigt werden. Bitte erneut versuchen."
                errors.append(message)
                flash(message)
                continue
        if existing is not None:
            source_key = (
                "folder-import:" + import_id + ":"
                + hashlib.sha256(relative_path.encode("utf-8")).hexdigest()
            )
            complete_web_inbox_upload(
                current_app.config["DOCUMENT_ROOT"],
                {"malware_status": ""},
                source_key=source_key,
                original_name=item.filename,
                actor=actor,
                document_id=existing["document_id"],
                imported_metadata=existing,
                imported_size=int(existing.get("size") or 0),
                mime_type=item.mimetype or "",
            )
            stored += 1
            continue
        source_key = (
            "folder-import:" + import_id + ":"
            + hashlib.sha256(relative_path.encode("utf-8")).hexdigest()
            if folder_import and resumable_import
            else f"{getattr(g, 'request_id', 'web')}:{item_index}:{item.filename}"
        )
        inbox = begin_web_inbox_upload(current_app.config, item, actor, source_key)
        if inbox["error"]:
            message = f"{item.filename}: {inbox['error']}"
            errors.append(message)
            flash(message)
            continue
        try:
            if folder_import:
                result = storage.import_stream_at(
                    StorageLocation(import_root + "/" + relative_path),
                    item.stream,
                    max_bytes=max_bytes,
                )
            else:
                result = storage.import_stream(
                    item.stream,
                    upload_name,
                    archive=archive,
                    max_bytes=max_bytes,
                )
            if not result.ok:
                if result.error.code == ErrorCode.CONFLICT and resumable_import:
                    item.stream.seek(0)
                    existing = existing_matching_folder_import(
                        document_store, storage,
                        import_root + "/" + relative_path, relative_path, import_id,
                        actor, source_identities[item_index], item.stream, current_app.logger,
                        source_modified_ms=source_modified_times[item_index], batch_settings=batch,
                    )
                    if existing is not None:
                        complete_web_inbox_upload(
                            current_app.config["DOCUMENT_ROOT"], inbox,
                            source_key=source_key, original_name=item.filename,
                            actor=actor, document_id=existing["document_id"],
                            imported_metadata=existing, imported_size=int(existing.get("size") or 0),
                            mime_type=item.mimetype or "",
                        )
                        stored += 1
                        continue
                if result.error.code == ErrorCode.CONFLICT:
                    retryable = False
                fail_web_inbox_upload(
                    current_app.config["DOCUMENT_ROOT"], inbox["item"], result.error.message
                )
                message = f"{item.filename}: {result.error.message}"
                errors.append(message)
                flash(message)
                continue
            if batch.tags or batch.state != "new":
                metadata = document_store.get_document(result.value.object_id.value)
                if batch.tags:
                    document_store.set_tags(
                        metadata["document_id"],
                        [*metadata.get("tags", []), *batch.tags],
                        actor,
                    )
                if batch.state != "new":
                    document_store.set_state(metadata["document_id"], batch.state, actor)
            document_id = result.value.object_id.value
            imported_metadata = document_store.get_document(document_id)
            if folder_import:
                source_origin = folder_import_origin(
                    import_id, relative_path, actor, source_identities[item_index],
                    source_modified_ms=source_modified_times[item_index],
                )
                imported_metadata = confirm_new_folder_import(
                    document_store, imported_metadata, result.value,
                    import_root + "/" + relative_path, source_origin, actor, current_app.logger,
                    batch_settings=batch,
                )
            complete_web_inbox_upload(
                current_app.config["DOCUMENT_ROOT"],
                inbox,
                source_key=source_key,
                original_name=item.filename,
                actor=actor,
                document_id=document_id,
                imported_metadata=imported_metadata,
                imported_size=result.value.size,
                mime_type=item.mimetype or "",
            )
            stored += 1
            if case_id is not None:
                case_document = (document_id, imported_metadata.get("sha256"))
        except FolderImportMetadataConflict:
            fail_web_inbox_upload(
                current_app.config["DOCUMENT_ROOT"], inbox["item"], "folder import metadata not confirmed",
            )
            message = _folder_metadata_conflict_message(upload_name)
            errors.append(message)
            flash(message)
        except FolderImportProvenanceError:
            fail_web_inbox_upload(
                current_app.config["DOCUMENT_ROOT"], inbox["item"], "folder import provenance not confirmed",
            )
            message = f"{upload_name}: Herkunft konnte nicht bestätigt werden. Bitte erneut versuchen."
            errors.append(message)
            flash(message)
        except (OSError, ValueError) as exc:
            is_storage_error = isinstance(exc, OSError)
            failure_reason = "storage failure" if is_storage_error else "file import failure"
            current_app.logger.warning(
                "Document upload failed (%s)", type(exc).__name__,
            )
            fail_web_inbox_upload(
                current_app.config["DOCUMENT_ROOT"], inbox["item"], failure_reason,
            )
            detail = (
                "Speicherung fehlgeschlagen. Bitte erneut versuchen oder den Administrator kontaktieren."
                if is_storage_error
                else "Datei konnte nicht importiert werden. Bitte Datei und Speicherpfad prüfen."
            )
            message = f"{upload_name}: {detail}"
            errors.append(message)
            flash(message)
    if case_id is not None:
        if case_document is not None:
            from .documents_routes_cases import link_confirmed_case_upload

            if not link_confirmed_case_upload(case_id, *case_document):
                flash("Datei importiert, aber nicht mit der Akte verknüpft. Bitte nicht erneut hochladen. "
                      "Öffne die vorhandene Datei in Dokumente und füge sie dort der Akte hinzu."
                      if g.language != "en" else
                      "The file was imported but not linked to the case. Do not upload it again. "
                      "Open the existing file in Documents and add it to the case from there.")
                return redirect(url_for("documents.index"), code=303)
            flash("Datei importiert und mit der Akte verknüpft." if g.language != "en"
                  else "File imported and linked to the case.")
        return redirect(url_for("documents.case_file", case_id=case_id), code=303)
    if stored:
        flash(f"{stored} Datei(en) vollständig und hashbasiert importiert.")
    if json_response:
        if stored != len(files):
            return jsonify({"ok": False, "stored": stored, "expected": len(files),
                            "retryable": retryable, "errors": errors}), 409
        result = {"ok": True, "stored": stored}
        # Opt in from the Documents page only; the scanner and peer clients use
        # the established JSON contract without this presentation hint.
        if stored and not folder_import and request.form.get("refresh_documents") == "1":
            result["refresh_documents"] = True
        if retained_metadata:
            result["retained_metadata"] = True
        return jsonify(result), 200
    return redirect(url_for("documents.index"))
