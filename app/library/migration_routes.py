"""Authenticated CSV mapping, read-only preview and explicit confirmation."""
from __future__ import annotations

import hmac
import json

from flask import abort, current_app, g, jsonify, render_template, request
from itsdangerous import BadData, URLSafeTimedSerializer

from ..access_control import audit, is_admin
from ..auth import login_required
from ..security_controls import csrf_token
from .migration_csv import CsvMigrationError, MAX_CSV_BYTES, MAX_DATA_ROWS, csv_headers, preview_identity
from .migration_service import BLOCKED_STATES, commit_import, preview_import
from .routes import _actor, _root, bp

DELIMITERS = {"comma": ",", "semicolon": ";", "tab": "\t"}
PREVIEW_SECONDS = 15 * 60
_PUBLIC_ERRORS = {
    code: code for code in (
        "confirm_valid_only", "invalid_copy_identity", "invalid_delimiter", "invalid_encoding",
        "invalid_file_size", "invalid_header", "invalid_mapping", "invalid_source",
        "malformed_csv", "too_many_rows",
    )
}


def _signer() -> URLSafeTimedSerializer:
    # Login/logout rotates this value. The preview cannot authorize a write in
    # another browser session, even when it belongs to the same account.
    return URLSafeTimedSerializer(current_app.secret_key, salt=f"library-csv-preview:{csrf_token()}")


def _configuration(content, delimiter):
    raw = request.form.get("mapping", "")
    if not raw or len(raw) > 8192:
        raise CsvMigrationError("invalid_mapping")
    try:
        mapping = json.loads(raw)
    except (json.JSONDecodeError, RecursionError):
        raise CsvMigrationError("invalid_mapping") from None
    if not isinstance(mapping, dict) or any(not isinstance(value, str) for value in mapping.values()):
        raise CsvMigrationError("invalid_mapping")
    source = request.form.get("source", "").strip()
    return mapping, source, preview_identity(content, delimiter, mapping, source)


def _approved(token, principal, digest):
    if not token or len(token) > 512:
        return False
    try:
        value = _signer().loads(token, max_age=PREVIEW_SECONDS)
    except BadData:
        return False
    return (isinstance(value, list) and len(value) == 2 and value[0] == principal
            and isinstance(value[1], str) and hmac.compare_digest(value[1], digest))


def _sample(entry):
    row = entry.row.fields
    return {"line": entry.row.first_line, "state": entry.state, "problem": entry.row.problem, "values": {
        key: row[key] for key in ("title", "handwritten_title", "isbn", "page_count", "location", "shelf_code") if key in row
    }}


@bp.route("/import/books.csv", methods=["GET", "POST"])
@login_required
def import_books_csv():
    # Like the existing bulk bibliographic import, this is administrator-only.
    if not is_admin(g.user):
        abort(403)
    if request.method == "GET":
        return render_template("library/migration_csv.html", max_bytes=MAX_CSV_BYTES,
                               max_rows=MAX_DATA_ROWS, english=getattr(g, "language", "de") == "en")
    try:
        source_file = request.files.get("file")
        if source_file is None:
            raise CsvMigrationError("invalid_file_size")
        content = source_file.stream.read(MAX_CSV_BYTES + 1)
        if not 0 < len(content) <= MAX_CSV_BYTES:
            raise CsvMigrationError("invalid_file_size")
        delimiter = DELIMITERS.get(request.form.get("delimiter", ""))
        if delimiter is None:
            raise CsvMigrationError("invalid_delimiter")
        action = request.form.get("action")
        if action == "headers":
            return jsonify(headers=csv_headers(content, delimiter))
        if action not in {"preview", "commit"}:
            raise CsvMigrationError("invalid_action")
        mapping, source, digest = _configuration(content, delimiter)
        principal = str(g.user["id"])
        actor = _actor()
        if action == "preview":
            summary, example = preview_import(_root(), content, mapping, actor, principal, source, delimiter=delimiter)
            return jsonify(
                summary=dict(summary), rows=[_sample(entry) for entry in example],
                requires_valid_only=any(summary[state] for state in BLOCKED_STATES),
                token=_signer().dumps([principal, digest]),
            )
        if not _approved(request.form.get("preview_token", ""), principal, digest):
            return jsonify(error="preview_required"), 409
        if request.form.get("confirm") != "1":
            return jsonify(error="confirmation_required"), 400
        summary = commit_import(_root(), content, mapping, actor, principal, source, delimiter=delimiter,
                                valid_only=request.form.get("valid_only") == "1")
        audit("library_books_import", "library", "books", outcome="success",
              detail={"format": "mapped_csv", "created": summary["created"],
                      "already_imported": summary["already_imported"]})
        return jsonify(summary=dict(summary))
    except CsvMigrationError as exc:
        # Only known, user-actionable codes cross the HTTP boundary. If a future
        # parser adds exception details, they must not be reflected to the client.
        error_code = _PUBLIC_ERRORS.get(str(exc), "import_failed")
        return jsonify(error=error_code), 400
    except OSError:
        # The caller can retry; completed writes are discovered by copy ID.
        return jsonify(error="storage_retry"), 503
