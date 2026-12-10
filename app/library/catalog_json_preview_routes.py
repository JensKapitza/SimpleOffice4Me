"""Private, read-only preview of a versioned book catalog upload."""
import hmac

from flask import abort, current_app, g, jsonify, make_response, render_template, request
from itsdangerous import BadData, URLSafeTimedSerializer

from ..access_control import audit, is_admin
from ..auth import login_required
from ..security_controls import csrf_token
from .catalog_json_preview import add_catalog_json_copies, plan_fingerprint, preview_catalog_json
from .migration_csv import CsvMigrationError, MAX_CSV_BYTES, preview_identity
from .migration_routes import PREVIEW_SECONDS, _sample
from .migration_service import BLOCKED_STATES
from .routes import _actor, _root, bp

_PUBLIC_ERRORS = {
    "invalid_file_size", "invalid_source", "invalid_catalog_json", "unsupported_catalog_format",
    "invalid_catalog_record", "invalid_catalog_metadata", "invalid_catalog_identities",
    "invalid_catalog_source_id", "invalid_catalog_field", "invalid_encoding",
    "duplicate_json_key", "too_many_rows", "preview_only",
}


def _private_json(status=200, **values):
    response = jsonify(**values)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response, status


def _signer():
    return URLSafeTimedSerializer(current_app.secret_key, salt=f"library-json-preview:{csrf_token()}")


def _file_from_request(extra_fields=()):
    if request.form.keys() - {"_csrf_token", "source", *extra_fields} or set(request.files) - {"file"}:
        raise CsvMigrationError("preview_only")
    uploads = request.files.getlist("file")
    sources = request.form.getlist("source")
    if len(uploads) != 1:
        raise CsvMigrationError("invalid_file_size")
    if len(sources) != 1:
        raise CsvMigrationError("invalid_source")
    payload = uploads[0].stream.read(MAX_CSV_BYTES + 1)
    if not 0 < len(payload) <= MAX_CSV_BYTES:
        raise CsvMigrationError("invalid_file_size")
    source = sources[0].strip()
    return payload, source, preview_identity(payload, ",", {}, source)


def _inspection():
    try:
        payload, source, digest = _file_from_request()
        pending = []
        summary, rows = preview_catalog_json(_root(), payload, _actor(), str(g.user["id"]), source, pending=pending)
    except CsvMigrationError as exc:
        code = "invalid_source" if str(exc) == "invalid_copy_identity" else str(exc)
        return ({"error": code if code in _PUBLIC_ERRORS else "preview_failed"}, 400)
    except OSError:
        return ({"error": "storage_retry"}, 503)
    can_import = summary["new"] > 0 and not any(summary[state] for state in BLOCKED_STATES)
    result = dict(summary=dict(summary), source=source, samples=[
        {key: value for key, value in _sample(row).items() if key != "line"} for row in rows
    ], preview_only=True)
    if can_import:
        result["confirmation"] = _signer().dumps([str(g.user["id"]), digest, plan_fingerprint(pending)])
    return result, 200



@bp.post("/import/own-books.json/preview")
@login_required
def preview_owned_books_json():
    if not is_admin():
        abort(403)
    result, status = _inspection()
    return _private_json(status, **result)


@bp.route("/import/own-books.json", methods=["GET", "POST"])
@login_required
def open_owned_books_preview():
    if not is_admin():
        abort(403)
    if request.method == "GET":
        result, status = {}, 200
    elif "confirmation" in request.form or "approve" in request.form:
        result, status = _confirmation()
    else:
        result, status = _inspection()
    page = make_response(render_template("library/catalog_json_preview.html", result=result,
                                        english=getattr(g, "language", "de") == "en"), status)
    page.headers["Cache-Control"] = "no-store"
    page.headers["X-Content-Type-Options"] = "nosniff"
    return page


def _confirmation():
    try:
        payload, source, digest = _file_from_request({"confirmation", "approve"})
        principal = str(g.user["id"])
        tokens = request.form.getlist("confirmation")
        if len(tokens) != 1 or len(tokens[0]) > 512:
            return {"error": "preview_required"}, 409
        data = _signer().loads(tokens[0], max_age=PREVIEW_SECONDS)
        if (not isinstance(data, list) or len(data) != 3 or data[0] != principal
                or not isinstance(data[1], str) or not hmac.compare_digest(data[1], digest)
                or not isinstance(data[2], str) or len(data[2]) != 64):
            return {"error": "preview_required"}, 409
        if request.form.getlist("approve") != ["1"]:
            return {"error": "confirmation_required"}, 400
        outcome = add_catalog_json_copies(_root(), payload, _actor(), principal, source, approved_plan=data[2])
    except BadData:
        return {"error": "preview_required"}, 409
    except CsvMigrationError as exc:
        if str(exc) in {"confirm_valid_only", "preview_changed"}:
            return {"error": "preview_required"}, 409
        code = str(exc)
        return {"error": code if code in _PUBLIC_ERRORS else "import_failed"}, 400
    except OSError:
        return {"error": "storage_retry"}, 503
    if outcome["created"]:
        audit("library_books_import", "library", "books", outcome="success",
              detail={"format": "owned_json", "created": outcome["created"]})
    return {"imported": True, "summary": dict(outcome)}, 200



@bp.post("/import/own-books.json/confirm")
@login_required
def confirm_owned_books_json():
    if not is_admin():
        abort(403)
    result, status = _confirmation()
    return _private_json(status, **result)
