"""Resumable single-document imports for V1; ordinary imports remain available."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import sqlite3
from pathlib import Path
from urllib.parse import unquote_to_bytes

from flask import abort, current_app, g, jsonify, request, session

from .access_control import has_feature
from .db import get_db
from .documents_core import bp, _settings
from .upload_document_finalize import (
    DocumentReceipt, PURPOSE, cancel_document_stage, document_stage_status,
    document_target, enforce_current_cap, finalize_document, require_private_destination,
)
from .upload_staging import ChunkStaging, MAX_CHUNK, StagingError
from .v2.cutover import load_cutover_state
from .virtual_filesystem import VirtualFileSystem

_PREFIX = "documents.document_staging_"
_DIGEST = re.compile(r"[0-9a-f]{64}", re.ASCII)
_DECIMAL = re.compile(r"0|[1-9][0-9]{0,15}", re.ASCII)
_TOKEN = re.compile(r"[0-9a-f]{32}", re.ASCII)
_STATUS = {"not_found": 404, "invalid": 400, "length": 400, "hash": 400,
           "offset": 409, "incomplete": 409, "conflict": 409, "committing": 409,
           "ambiguous": 409, "limit": 413, "busy": 503, "space": 507,
           "integrity": 503, "storage": 503, "storage_mode": 409,
           "target_staging": 409, "scan_policy": 409, "scan": 422}


def _response(value, code=200):
    response = jsonify(value)
    response.status_code = code
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Pragma"] = "no-cache"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _error(code):
    return _response({"error": code}, _STATUS.get(code, 503))


def _chunk_cap():
    return min(MAX_CHUNK, int(current_app.config["UPLOAD_LIMIT_MIB"]) * 1024 * 1024 or MAX_CHUNK)


def limit_document_staging_request():
    """Reject oversized or unauthenticated bodies before Flask parses forms."""
    if not (request.endpoint or "").startswith((_PREFIX, "documents.folder_staging_")) or request.method not in {"POST", "PUT", "DELETE"}:
        return
    if not current_app.config.get("UPLOAD_STAGING_AVAILABLE", False):
        abort(404)
    supplied, expected = request.headers.get("X-CSRF-Token", ""), session.get("_csrf_token")
    if (g.get("user") is None or not isinstance(expected, str) or not expected or not expected.isascii()
            or not supplied.isascii() or not hmac.compare_digest(supplied, expected)):
        abort(403)
    if request.headers.get("Transfer-Encoding") or request.headers.get("Content-Encoding"):
        abort(415)
    length = request.content_length
    if request.endpoint.endswith("initialize"):
        maximum, mimetype = (16384 if request.endpoint.startswith("documents.folder_staging_") else 4096), "application/json"
    elif request.method == "PUT":
        maximum, mimetype = _chunk_cap(), "application/octet-stream"
    else:
        if length not in {None, 0}:
            abort(400)
        return
    if request.mimetype != mimetype:
        abort(415)
    if length is None or length <= 0:
        abort(411)
    if length > maximum:
        abort(413)
    previous = request.max_content_length
    request.max_content_length = min(previous, maximum) if previous is not None else maximum


def _keyed(parts):
    material = json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hmac.new(str(current_app.secret_key).encode("utf-8"), material, hashlib.sha256).hexdigest()


def _actor():
    user = g.get("user")
    if not current_app.config.get("UPLOAD_STAGING_AVAILABLE", False) or user is None:
        raise StagingError("not_found")
    row = get_db().execute(
        "SELECT id, username, is_admin, is_disabled, auth_version FROM user WHERE id = ?", (user["id"],),
    ).fetchone()
    if (row is None or row["username"] != user["username"]
            or row["auth_version"] != session.get("auth_version")
            or not has_feature(row, "documents")):
        raise StagingError("not_found")
    return row


def _authorize(right, target):
    actor = _actor()
    root = Path(current_app.config["DOCUMENT_ROOT"]).resolve(strict=True)
    if load_cutover_state(root).mode != "v1":
        raise StagingError("storage_mode")
    from .admin_lists import document_admins
    admins = document_admins()
    users = get_db().execute("SELECT username FROM user ORDER BY username LIMIT 2").fetchall()
    if len(users) == 1 and users[0]["username"] == actor["username"]:
        admins.add(actor["username"])
    vfs = VirtualFileSystem(root, admins)
    try:
        vfs.require(actor["username"], target, right)
    except (PermissionError, ValueError):
        raise StagingError("not_found") from None


def _context(filename, upload_id=None):
    actor = _actor()
    csrf = session.get("_csrf_token")
    if not isinstance(csrf, str) or len(csrf) < 32:
        raise StagingError("not_found")
    root = str(Path(current_app.config["DOCUMENT_ROOT"]).resolve(strict=True))
    account = _keyed(["document-staging-account-v1", str(Path(current_app.config["DATABASE"]).resolve()),
                      root, actor["id"]])
    owner = _keyed(["document-staging-session-v1", account, session.get("auth_version"), csrf])
    try:
        target = document_target(account, upload_id or "0" * 32, filename)
    except UnicodeError:
        raise StagingError("invalid") from None
    binding = _keyed(["document-staging-name-v1", account, filename])
    return actor, (account, owner, PURPOSE, binding), target


def _authorize_response(right, filename, upload_id, expected_context):
    """Authorize release against the actual owner/session and token-derived target."""
    actor, context, target = _context(filename, upload_id)
    if context != expected_context:
        raise StagingError("not_found")
    _authorize(right, target)
    current, current_context, current_target = _context(filename, upload_id)
    if dict(current) != dict(actor) or current_context != context or current_target != target:
        raise StagingError("not_found")


def _header_filename():
    raw = request.headers.get("Upload-Filename", "")
    if not raw or len(raw) > 1024 or not raw.isascii():
        raise StagingError("invalid")
    try:
        return unquote_to_bytes(raw).decode("utf-8", errors="strict")
    except UnicodeError:
        raise StagingError("invalid") from None


def _store(create=False):
    return ChunkStaging(current_app.config["DOCUMENT_ROOT"], current_app.instance_path, create=create)


def document_staging_available():
    """Read-only capability advertisement for the ordinary Documents page."""
    try:
        _authorize("write", "inbox")
        _authorize("read", "inbox")
        root = Path(current_app.config["DOCUMENT_ROOT"]).resolve(strict=True)
        require_private_destination(Path(current_app.instance_path), root / "inbox")
        if current_app.config.get("WEBDAV_UPLOAD_SCAN", False):
            from .v3_capabilities import enabled
            if not enabled("v3.inbox", root=root):
                return False
    except (OSError, ValueError, sqlite3.Error):
        return False
    return True


class _AuthorizedStream:
    def __init__(self, stream, target, declared, *, authorize=_authorize):
        self.stream, self.target, self.remaining = stream, target, declared
        self.authorize = authorize

    def read(self, length):
        if length < 0 or self.remaining < 0:
            raise StagingError("length")
        block = self.stream.read(min(length, self.remaining)) if self.remaining else b""
        if not isinstance(block, bytes) or len(block) > self.remaining:
            raise StagingError("length")
        self.remaining -= len(block)
        self.authorize("write", self.target)
        return block


@bp.post("/upload/staging")
def document_staging_initialize():
    data = request.get_json(silent=True)
    if (not isinstance(data, dict) or set(data) != {"purpose", "total_bytes", "sha256", "filename"}
            or data["purpose"] != PURPOSE or type(data["total_bytes"]) is not int
            or not 0 < data["total_bytes"] <= 2**53 - 1
            or not isinstance(data["sha256"], str) or not _DIGEST.fullmatch(data["sha256"])):
        return _error("invalid")
    try:
        _, context, target = _context(data["filename"])
        _authorize("write", target)
        enforce_current_cap(current_app.config, data["total_bytes"])
        stage = _store(create=True)
        require_private_destination(stage.root, Path(current_app.config["DOCUMENT_ROOT"]).resolve() / "inbox")
        DocumentReceipt(stage).initialize()
        result = stage.start(*context, data["total_bytes"], data["sha256"], chunk_bytes=_chunk_cap())
        _authorize_response("write", data["filename"], result["upload_id"], context)
        return _response(result, 201)
    except StagingError as exc:
        return _error(exc.code)
    except (OSError, sqlite3.Error):
        return _error("storage")


@bp.route("/upload/staging/<upload_token>", methods=("GET", "PUT", "DELETE"))
def document_staging_item(upload_token):
    if not _TOKEN.fullmatch(upload_token):
        return _error("not_found")
    try:
        filename = _header_filename()
        _, context, target = _context(filename, upload_token)
        _authorize("read" if request.method in {"GET", "HEAD"} else "write", target)
        stage = _store()
        account, owner, _, binding = context
        if request.method == "DELETE":
            cancel_document_stage(stage, upload_token, account, owner, binding)
            return _response({}, 204)
        status = document_stage_status(stage, upload_token, account, owner, binding)
        if request.method in {"GET", "HEAD"}:
            _authorize_response("read", filename, upload_token, context)
            return _response(status)
        if request.method != "PUT" or status["state"] not in {"open", "ready"}:
            return _error("committing")
        enforce_current_cap(current_app.config, status["total_bytes"])
        offset, digest = request.headers.get("Upload-Offset", ""), request.headers.get("Upload-Chunk-SHA256", "")
        if not _DECIMAL.fullmatch(offset) or not _DIGEST.fullmatch(digest):
            return _error("invalid")
        result = stage.put(upload_token, *context, int(offset), request.content_length, digest,
                           _AuthorizedStream(request.stream, target, request.content_length))
        _authorize("write", target)
        return _response(result)
    except StagingError as exc:
        return _error(exc.code)
    except (OSError, sqlite3.Error):
        return _error("storage")


@bp.post("/upload/staging/<upload_token>/finalize")
def document_staging_finalize(upload_token):
    if not _TOKEN.fullmatch(upload_token):
        return _error("not_found")
    try:
        filename = _header_filename()
        actor, context, target = _context(filename, upload_token)
        _authorize("read", target)
        stage = _store()
        account, owner, _, binding = context
        defaults = _settings().settings()["documents"]
        result = finalize_document(
            stage, upload_id=upload_token, account=account, owner=owner, binding=binding,
            filename=filename, actor=actor["username"], config=current_app.config,
            defaults={"tags": defaults["default_tags"], "state": defaults["default_state"]},
            authorize=_authorize,
        )
        _authorize_response("read", filename, upload_token, context)
        return _response(result)
    except StagingError as exc:
        return _error(exc.code)
    except (OSError, sqlite3.Error, ValueError):
        return _error("storage")
