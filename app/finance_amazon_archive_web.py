"""Read-only Amazon order comparison with one explicitly selected archived PDF."""

import hashlib
import io
import json
from pathlib import Path
import re
import time

from flask import abort, current_app, g, make_response, render_template, request
from werkzeug.exceptions import NotFound

from .db import get_db
from .documents_routes_transfer import _transfer_document
from .finance_amazon_preview import (
    AmazonPreviewError, CSV_LIMIT, PDF_LIMIT, _SLOT, _pdf_text,
    match_pdf_text, parse_orders, parse_physical_orders,
)
from .finance_scan_archived_source import ScanSource
from .finance_source_profiles import list_source_profiles, lookup_source_profile
from .finance_web_response import finance_access_denied_response, finance_session_is_current
from .private_read_aloud import ReadAloudError
from .reader_speech_text import copy_verified_reader_source
from .v2.storage_runtime import storage_for


def limit_archive_request():
    """Only this new non-staged CSV/JSON form; run before CSRF parses multipart."""
    if request.mimetype != "multipart/form-data":
        abort(415)
    if request.headers.get("Transfer-Encoding") or request.headers.get("Content-Encoding"):
        abort(415)
    maximum = CSV_LIMIT + 64 * 1024
    if request.content_length is None or request.content_length <= 0:
        abort(411)
    if request.content_length > maximum:
        abort(413)
    previous = request.max_content_length
    request.max_content_length = min(previous, maximum) if previous is not None else maximum
    request.max_form_parts = min(request.max_form_parts or 4, 4)
    request.max_form_memory_size = min(request.max_form_memory_size or 64 * 1024, 64 * 1024)


def _private(response):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _deny(status):
    text = ""
    if status == 409:
        text = ("Source or document changed. Open the document again."
                if g.language == "en" else "Quelle oder Dokument geändert. Bitte erneut öffnen.")
    abort(_private(make_response(text, status)))


def _current_actor():
    if not finance_session_is_current(documents=True):
        abort(_private(finance_access_denied_response()))


def _authorized(document_id):
    _current_actor()
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", document_id, re.ASCII):
        _deny(404)
    try:
        document, stored = _transfer_document(document_id)
    except NotFound:
        _deny(404)
    _current_actor()
    if document.get("document_id") != document_id or Path(document.get("last_path", "")).suffix.casefold() != ".pdf":
        _deny(404)
    try:
        source = ScanSource(document_id, document.get("sha256", ""), 1)
        revision = int(document.get("version_number") or 1)
        if revision < 1:
            raise ValueError("invalid version")
    except (TypeError, ValueError):
        _deny(404)
    return document, stored, f"{source.document_id}:{source.revision_sha256}:{revision}"


def _profiles():
    _current_actor()
    return tuple(dict(row) for row in list_source_profiles(get_db(), g.user["id"]) if row["provider"] == "amazon")


def _profile_token(profile):
    digest = hashlib.sha256(json.dumps(dict(profile), sort_keys=True, ensure_ascii=False,
                                      separators=(",", ":")).encode("utf-8")).hexdigest()
    return f"{profile['id']}:{digest}"


def _options(rows):
    suffixes = [row["id"][-8:] for row in rows]
    return tuple({**row, "token": _profile_token(row),
                  "short_id": row["id"][-8:] if suffixes.count(row["id"][-8:]) == 1 else row["id"]}
                 for row in rows)


def amazon_archive_preview(document_id):
    document, stored, revision = _authorized(document_id)
    profiles = _profiles()

    def check():
        current, current_stored, current_revision = _authorized(document_id)
        if (current_revision != revision or current.get("last_path") != document.get("last_path")
                or current_stored != stored or _profiles() != profiles):
            _deny(409)
        _current_actor()

    def show(*, error="", status=200, selected="", profile=None, result=None):
        check()
        response = _private(make_response(render_template(
            "finance/amazon_archive_preview.html", name=Path(document["last_path"]).name,
            document_id=document_id, revision=revision, digest=document["sha256"],
            profiles=_options(profiles), selected=selected, profile=profile,
            result=result, error=error,
        ), status))
        check()
        return response

    if stored.size > PDF_LIMIT:
        return show(error="large", status=413)
    if request.method == "GET":
        return show()

    if (set(request.form) != {"_csrf_token", "source_revision", "source_profile"}
            or any(len(request.form.getlist(key)) != 1 for key in request.form)
            or set(request.files) != {"orders"} or len(request.files.getlist("orders")) != 1):
        return show(error="invalid", status=400)
    if request.form["source_revision"] != revision:
        _deny(409)
    selection = request.form["source_profile"]
    if not selection:
        return show(error="profile", status=400)
    if not re.fullmatch(r"[0-9a-f]{32}:[0-9a-f]{64}", selection, re.ASCII):
        _deny(404)
    identifier = selection.split(":", 1)[0]
    row = lookup_source_profile(get_db(), g.user["id"], identifier, "amazon")
    if row is None:
        _deny(404)
    profile = dict(row)
    if _profile_token(profile) != selection or profile not in profiles:
        _deny(409)
    selected = selection
    chosen = next(option for option in _options(profiles) if option["id"] == identifier)
    upload = request.files["orders"]
    suffix = Path(upload.filename or "").suffix.casefold()
    if suffix not in {".csv", ".json"}:
        return show(error="invalid", status=400, selected=selected)
    if not _SLOT.acquire(blocking=False):
        return show(error="busy", status=503, selected=selected)
    try:
        check()
        parse = parse_physical_orders if suffix == ".json" else parse_orders
        orders = parse(upload.stream.read(CSV_LIMIT + 1))
        check()
        with io.BytesIO() as content:
            copy_verified_reader_source(storage_for(current_app.config["DOCUMENT_ROOT"], str(g.user["username"])),
                                        document, content, PDF_LIMIT,
                                        expected_location=document["last_path"], deadline=time.monotonic() + 10)
            check()
            state, reference, kind = match_pdf_text(_pdf_text(content.getvalue()), {row.id for row in orders.orders})
        check()
        result = {"state": state, "reference": reference if state == "suggested" else "", "kind": kind,
                  "order_count": len(orders.orders), "unknown": orders.unknown_rows}
        return show(selected=selected, profile=chosen, result=result)
    except AmazonPreviewError as exc:
        return show(error=str(exc), status=400, selected=selected)
    except ReadAloudError as exc:
        if exc.status in {404, 409}:
            _deny(exc.status)
        return show(error="large" if exc.status == 413 else "unavailable", status=exc.status, selected=selected)
    except (OSError, RuntimeError):
        return show(error="unavailable", status=503, selected=selected)
    finally:
        _SLOT.release()
