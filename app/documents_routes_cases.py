"""Opt-in personal cases and dynamic tag views for existing documents."""
from __future__ import annotations

from functools import partial
import unicodedata

from flask import abort, flash, g, make_response, redirect, render_template, request, send_file, url_for
from werkzeug.exceptions import HTTPException

from .access_control import has_feature
from .auth import login_required
from .db import get_db
from .document_case_archive import ZIP_INPUT_LIMIT, ZIP_SLOT, CaseArchiveChanged, build_case_zip
from .document_cases import (
    CASE_STATUSES, CaseStatusChanged, DocumentCases, MAX_BATCH, MAX_TAG, MAX_TITLE, candidate_tags, tag_cloud,
)
from .documents_core import _storage, _store, bp
from .documents_routes_transfer import _transfer_document
from .quick_search_metadata import case_member_sort_key
from .safe_paths import SAFE_DOCUMENT_ID
from .simpleoffice_file import safe_filename
from .v2.contracts import LogicalObjectId

_CANDIDATE_LIMIT = 100
_BODY_LIMIT = 32 * 1024


def _case_registry(store):
    """Reuse the account/database-bound identity for every case entry point."""
    if not has_feature(g.user, "documents"):
        abort(403)
    namespace = get_db().execute("SELECT namespace FROM document_case_identity WHERE id=1").fetchone()
    if namespace is None:
        abort(503)
    owner = f"{namespace['namespace']}:user:{int(g.user['id'])}"
    return DocumentCases(store.root, owner)


def _context():
    if not has_feature(g.user, "documents"):
        abort(403)
    actor = str(g.user["username"])
    store = _store()
    try:
        storage = _storage(actor)
    except (OSError, RuntimeError):
        abort(503)
    return _case_registry(store), store, storage


def _visible_document(store, storage, document_id):
    if not SAFE_DOCUMENT_ID.fullmatch(document_id):
        return None
    try:
        document = store.get_document(document_id)
        if (document.get("document_id") != document_id or document.get("deleted_at")
                or document.get("system_state") == "webdav_deleted"):
            return None
        return document if storage.stat(LogicalObjectId(document_id)).ok else None
    except (OSError, ValueError, KeyError):
        return None


def require_case_upload_target(case_id):
    """Check the account and server-bound case before importing a file."""
    cases, _, _ = _context()
    try:
        cases.get(case_id)
    except KeyError:
        abort(404)
    except (OSError, ValueError):
        abort(503)


def link_confirmed_case_upload(case_id, document_id, digest):
    """Attach the verified canonical document; failure must not undo the import."""
    try:
        cases, store, storage = _context()

        def visible(key):
            document = _visible_document(store, storage, key)
            return bool(digest and document and document.get("sha256") == digest)

        cases.add(case_id, [document_id], visible)
    except (HTTPException, KeyError, PermissionError, OSError, RuntimeError, ValueError):
        return False
    return True


def _filters():
    tag = unicodedata.normalize("NFC", request.args.get("tag", "").strip()).casefold()
    query = request.args.get("q", "").strip()
    if len(tag) > MAX_TAG * 3 or len(query) > MAX_TITLE:
        abort(400)
    return tag, query


def _private_cases(**context):
    response = make_response(render_template("documents/case_files.html", **context))
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _page(case_id=""):
    cases, store, storage = _context()
    tag, query = _filters()
    try:
        selected = cases.get(case_id) if case_id else None
        summaries = cases.summaries(include_status=True)
    except KeyError:
        abort(404)
    except (OSError, ValueError):
        abort(503)
    load_document = partial(_visible_document, store, storage)
    pinned_id = request.args.get("document", "")
    pinned = load_document(pinned_id) if pinned_id else None
    if pinned_id and pinned is None:
        abort(404)
    page = store.document_page(page_size=_CANDIDATE_LIMIT)
    candidates = []
    for row in page["documents"]:
        key = str(row.get("document_id", ""))
        if document := load_document(key):
            candidates.append(document)
    cloud = tag_cloud(candidates)
    if pinned and all(row["document_id"] != pinned_id for row in candidates):
        candidates.insert(0, pinned)
    visible = [
        row for row in candidates
        if (not tag or tag in {value.casefold() for value in candidate_tags(row)})
        and (not query or query.casefold() in str(row.get("last_path", "")).casefold())
    ]
    linked_ids = set(selected["members"]) if selected else set()
    members = [row for key in selected["members"] if (row := load_document(key))] if selected else []
    # This is presentation only: retain the stored case membership and ZIP order.
    member_sort = "name-desc" if selected and request.args.get("member_sort") == "name-desc" else "name-asc"
    members.sort(key=case_member_sort_key, reverse=member_sort == "name-desc")
    return _private_cases(
        cases=summaries, case_id=case_id, case_title=selected["title"] if selected else "",
        case_status=selected.get("status") if selected else None, case_statuses=CASE_STATUSES,
        candidates=[row for row in visible if row["document_id"] not in linked_ids],
        members=members, member_sort=member_sort, cloud=cloud, selected_tag=tag, query=query,
        pinned_id=pinned_id, max_batch=MAX_BATCH, max_title=MAX_TITLE,
    )


@bp.get("/case-files")
@login_required
def case_files():
    return _page()


@bp.get("/case-files/<case_id>")
@login_required
def case_file(case_id):
    return _page(case_id)


@bp.before_app_request
def limit_case_form_before_csrf():
    # The documents blueprint is registered before the app-wide CSRF hook.
    if request.method != "POST" or request.endpoint not in {
        "documents.create_case_file", "documents.modify_case_documents", "documents.download_case_archive",
        "documents.update_case_status",
    }:
        return
    if (request.content_length is None or request.content_length > _BODY_LIMIT
            or request.mimetype != "application/x-www-form-urlencoded"):
        abort(400)
    existing = request.max_content_length
    request.max_content_length = min(existing, _BODY_LIMIT) if existing is not None else _BODY_LIMIT


@bp.post("/case-files")
@login_required
def create_case_file():
    cases, store, storage = _context()
    pinned = request.form.get("document", "")
    if pinned and _visible_document(store, storage, pinned) is None:
        abort(404)
    try:
        case_id = cases.create(request.form.get("title", ""))
    except ValueError:
        flash("Die Akte konnte nicht angelegt werden." if g.language != "en" else "The case could not be created.")
        return redirect(url_for("documents.case_files", document=pinned or None), code=303)
    except OSError:
        abort(503)
    return redirect(url_for("documents.case_file", case_id=case_id, document=pinned or None), code=303)


@bp.post("/case-files/<case_id>/status")
@login_required
def update_case_status(case_id):
    cases, _, _ = _context()
    expected = request.form.getlist("expected_status")
    selected = request.form.getlist("status")
    if (len(expected) != 1 or len(selected) != 1 or expected[0] not in ("unset", *CASE_STATUSES)
            or selected[0] not in CASE_STATUSES):
        abort(400)
    en = g.language == "en"
    try:
        cases.set_status(case_id, None if expected[0] == "unset" else expected[0], selected[0])
    except KeyError:
        abort(404)
    except CaseStatusChanged:
        message = ("Case status has changed. Reload the case and try again." if en else
                   "Der Aktenstatus wurde inzwischen geändert. Bitte Akte neu laden.")
        response = make_response(message, 409)
        response.mimetype = "text/plain"
    except (OSError, ValueError):
        abort(503)
    else:
        flash("Case status saved. Documents remain unchanged." if en else
              "Aktenstatus gespeichert. Dokumente bleiben unverändert.")
        # Preserve the view's explicit reverse order; do not persist a sort preference.
        order = "name-desc" if request.args.get("member_sort") == "name-desc" else None
        response = redirect(url_for("documents.case_file", case_id=case_id, member_sort=order), code=303)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@bp.post("/case-files/<case_id>/documents")
@login_required
def modify_case_documents(case_id):
    cases, store, storage = _context()
    action = request.form.get("action", "")
    selected = request.form.getlist("document_ids")
    def visible(key):
        return _visible_document(store, storage, key) is not None

    try:
        if action == "add":
            cases.add(case_id, selected, visible)
        elif action == "remove" and len(selected) == 1:
            cases.remove(case_id, selected[0], visible)
        else:
            abort(400)
    except (KeyError, PermissionError):
        abort(404)
    except ValueError:
        abort(400)
    except OSError:
        abort(503)
    flash("Akte aktualisiert. Originale bleiben unverändert." if g.language != "en"
          else "Case updated. Originals are unchanged.")
    return redirect(url_for("documents.case_file", case_id=case_id), code=303)

@bp.post("/case-files/<case_id>/archive")
@login_required
def download_case_archive(case_id):
    cases, store, storage = _context()
    try:
        case = cases.get(case_id)
    except KeyError:
        abort(404)
    except (OSError, ValueError):
        abort(503)
    selected = [key for key in case["members"] if _visible_document(store, storage, key) is not None]
    if not selected:
        abort(404)
    entries = [_transfer_document(key) for key in selected]
    size = sum(stored.size for _, stored in entries)
    if size > ZIP_INPUT_LIMIT:
        from .documents_routes_simpleoffice_file import _archive_limit_error

        _archive_limit_error(None, size, ZIP_INPUT_LIMIT, is_bundle=True, case_id=case_id)
    if any(stored.size < 0 for _, stored in entries):
        abort(404)
    if not ZIP_SLOT.acquire(blocking=False):
        from .documents_routes_simpleoffice_file import _archive_busy_error

        _archive_busy_error(case_id=case_id)
    payload = None
    try:
        payload = build_case_zip(entries, storage)
        # Revalidate read permission and versions before exposing any archive bytes.
        for key, (_, stored) in zip(selected, entries, strict=True):
            _, current = _transfer_document(key)
            if (current.version, current.size) != (stored.version, stored.size):
                abort(404)
        title = safe_filename(case["title"].encode("utf-8")[:240].decode("utf-8", "ignore")) + ".zip"
        response = send_file(payload, as_attachment=True, download_name=title,
                             mimetype="application/zip", conditional=False)
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        payload = None  # Response owns the file from this point.
        return response
    except CaseArchiveChanged:
        abort(404)
    except OSError:
        abort(503)
    finally:
        if payload is not None:
            payload.close()
        ZIP_SLOT.release()
