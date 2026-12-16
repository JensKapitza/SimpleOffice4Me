"""Authorized read-only preview of an already saved statement PDF."""
from pathlib import Path

from flask import abort, current_app, g, make_response, render_template, request

from .access_control import has_feature
from .db import get_db
from .documents_routes_transfer import _transfer_document
from .finance_scan_archived_source import ScanSource, render_archived_statement_sample
from .finance_scan_sample import SCAN_SAMPLE_LIMIT_BYTES, SCAN_SAMPLE_SLOT
from .private_read_aloud import ReadAloudError
from .v2.storage_runtime import storage_for


def preview_archived_statement(document_id: str, maximum: int, private_response):
    """Preview an explicitly selected archived statement without another upload."""
    if not has_feature(g.user, "documents"):
        abort(403)
    document, stored = _transfer_document(document_id)
    if document.get("document_id") != document_id or Path(document.get("last_path") or "").suffix.casefold() != ".pdf":
        abort(404)
    digest = str(document.get("sha256") or "")
    try:
        version = ScanSource(document_id, digest, 1)
    except ValueError:
        abort(404)
    archive = {"document_id": document_id, "name": Path(document["last_path"]).name, "sha256": version.revision_sha256}

    def show(*, result=None, error="", status=200):
        return private_response(make_response(render_template(
            "finance/scan_sample.html", result=result, error=error, folders=(), applied=None, archive=archive,
        ), status))

    if stored.size > min(maximum, SCAN_SAMPLE_LIMIT_BYTES):
        return show(error="large", status=413)
    if request.method == "GET":
        return show()
    if request.mimetype != "application/x-www-form-urlencoded" or set(request.form) != {"page", "source_sha256", "_csrf_token"}:
        return show(error="invalid", status=400)
    if any(len(request.form.getlist(key)) != 1 for key in request.form):
        return show(error="invalid", status=400)
    if request.form["source_sha256"] != digest:
        return show(error="changed", status=409)
    page = request.form["page"]
    if not page.isascii() or not page.isdecimal() or len(page) > 3 or not 1 <= int(page) <= 100:
        return show(error="invalid", status=400)
    if not SCAN_SAMPLE_SLOT.acquire(blocking=False):
        return show(error="busy", status=503)
    try:
        source = ScanSource(document_id, digest, int(page))
        sample = render_archived_statement_sample(storage_for(current_app.config["DOCUMENT_ROOT"], str(g.user["username"])), document, source, language=g.language)
        actor = get_db().execute(
            "SELECT id, username, is_admin, is_disabled FROM user WHERE id = ?", (g.user["id"],),
        ).fetchone()
        if (actor is None or actor["username"] != g.user["username"]
                or not has_feature(actor, "documents") or not has_feature(actor, "contacts")):
            abort(403)
        current, current_stored = _transfer_document(document_id)
        if current_stored != stored or current.get("sha256") != digest:
            return show(error="changed", status=409)
    except ReadAloudError as exc:
        labels = {409: "changed", 413: "large", 503: "busy"}
        return show(error=labels.get(exc.status, "unreadable"), status=exc.status)
    except (OSError, ValueError):
        return show(error="unreadable", status=422)
    finally:
        SCAN_SAMPLE_SLOT.release()
    return show(result=sample)
