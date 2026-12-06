"""HTTP transport for resumable SOFP downloads, uploads and delegated pushes."""
from __future__ import annotations

import base64
import binascii
import hmac
import re
import secrets
import time
from pathlib import Path
from contextlib import ExitStack

from flask import Blueprint, Response, current_app, jsonify, request, stream_with_context
from werkzeug.wsgi import ClosingIterator

from .app_config_store import SecretDecryptionError
from .document_store import DocumentStore, sha256_file
from .federation_core import (
    DEFAULT_CHUNK_SIZE,
    build_manifest,
    capability_summary,
    chunk_range,
    complete,
    empty_transfer_manifest,
    manifest_valid,
    normalize_sha256,
    preallocate,
    transfer_id,
    verify_chunk,
    verify_file,
    write_chunk,
)
from .federation_store import FederationStore, PeerBanned
from . import federation_local_identity as _identity
from .federation_local_profile import local_peer_id
from .federation_peer_auth import authenticate as authenticate_peer
from .federation_worker import BlobHashMismatch, _materialize_blob, push_blob_to_transient_target, validate_transient_target
from .federation_diagnostics import accept_inbound_probe
from .v2.materialize import materialize_verified_object
from .v2.authorization import AuthorizationStore, GrantRight
from .v2.encrypted_recovery_descriptor import validate_encrypted_recovery_descriptor
from .v2.encrypted_recovery_search import EncryptedRecoveryChunkSearch
from .v2.federation_policy import FederationPolicyStore

bp = Blueprint("federation_http", __name__, url_prefix="/federation/v1")
BLOCK_SIZE = 256 * 1024
RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")
TRANSFER_CAPABILITY_TTL = 60 * 60
ENCRYPTED_RECOVERY_QUERY_MAX_BYTES = 8 * 1024 * 1024
ENCRYPTED_RECOVERY_QUERY_LIMIT = 30
ENCRYPTED_RECOVERY_QUERY_WINDOW = 60
ENCRYPTED_RECOVERY_TRANSFER_LIMIT = 240
ENCRYPTED_RECOVERY_TRANSFER_WINDOW = 60
ENCRYPTED_RECOVERY_STORE_MAX_BYTES = 96 * 1024 * 1024


def _federation() -> FederationStore:
    return FederationStore(current_app.config["DOCUMENT_ROOT"])


def _bearer() -> str:
    header = request.headers.get("Authorization", "")
    return header[7:].strip() if header.startswith("Bearer ") else ""


def _transfer_capability_authorized(supplied: str) -> bool:
    if not supplied or request.endpoint not in {
        "federation_http.receive_transfer_chunk",
        "federation_http.transfer_status",
    }:
        return False
    job_id = str((request.view_args or {}).get("job_id") or "")
    if not job_id:
        return False
    transfer = _federation().get_transfer(job_id, include_secret=True)
    if not transfer:
        return False
    capability = str(transfer.get("capability") or "")
    created_at = int(transfer.get("created_at") or 0)
    if not capability or time.time() > created_at + TRANSFER_CAPABILITY_TTL:
        return False
    return hmac.compare_digest(capability, supplied)


def _authorized() -> bool:
    from .federation_moderation_auth import legacy_peer_allowed
    if not legacy_peer_allowed(current_app.config["DOCUMENT_ROOT"], request):
        return False
    supplied = _bearer()
    expected = _identity.shared_token()
    if expected and supplied and hmac.compare_digest(expected, supplied):
        return True
    if _transfer_capability_authorized(supplied):
        return True
    return bool(current_app.testing and not expected)


@bp.before_request
def authenticate():
    try:
        authorized = _authorized()
    except SecretDecryptionError:
        return jsonify({"error": "federation_credentials_unavailable"}), 503, {"Cache-Control": "no-store"}
    if not authorized:
        return Response(
            "federation authentication required\n",
            401,
            {"WWW-Authenticate": 'Bearer realm="SimpleOffice4Me Federation"', "Cache-Control": "no-store"},
        )
    return None


def _document_source(document_id: str):
    store = DocumentStore(current_app.config["DOCUMENT_ROOT"])
    item = store.get_document(document_id)
    if item.get("system_state") == "webdav_deleted" or item.get("deleted_at"):
        raise ValueError("document unavailable")
    return materialize_verified_object(
        current_app.config["DOCUMENT_ROOT"], "federation-transfer", document_id,
    )


def _blob_source(digest: str):
    return _materialize_blob(current_app.config["DOCUMENT_ROOT"], digest)


def _range(value: str, size: int) -> tuple[int, int] | None:
    if not value:
        return None
    if "," in value:
        raise ValueError("multiple ranges unsupported")
    match = RANGE_RE.fullmatch(value.strip())
    if not match or size < 1:
        raise ValueError("invalid range")
    first, last = match.groups()
    if not first:
        length = int(last or "0")
        if length < 1:
            raise ValueError("invalid suffix")
        return max(0, size - length), size - 1
    start = int(first)
    end = int(last) if last else size - 1
    if start >= size or end < start:
        raise ValueError("unsatisfiable range")
    return start, min(end, size - 1)


def _stream(path: Path, start: int, length: int, cleanup):
    try:
        remaining = length
        with path.open("rb") as source:
            source.seek(start)
            while remaining:
                block = source.read(min(BLOCK_SIZE, remaining))
                if not block:
                    break
                remaining -= len(block)
                yield block
    finally:
        cleanup()


def _send(path: Path, digest: str, cleanup, forced_range: tuple[int, int] | None = None) -> Response:
    size = path.stat().st_size
    digest = normalize_sha256(digest)
    etag = f'"sha256:{digest}"'
    headers = {
        "Accept-Ranges": "bytes",
        "ETag": etag,
        "X-Content-SHA256": digest,
        "Cache-Control": "private, no-transform",
        "Content-Type": "application/octet-stream",
    }
    if request.headers.get("If-None-Match", "").strip() == etag and not request.headers.get("Range") and forced_range is None:
        return Response(status=304, headers=headers)
    try:
        selected = forced_range if forced_range is not None else _range(request.headers.get("Range", ""), size)
    except ValueError:
        headers["Content-Range"] = f"bytes */{size}"
        return Response(status=416, headers=headers)
    if selected is None:
        start, end, status = 0, max(0, size - 1), 200
    else:
        start, end, status = selected[0], selected[1], 206
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    length = 0 if size == 0 else end - start + 1
    headers["Content-Length"] = str(length)
    body = b"" if request.method == "HEAD" else stream_with_context(_stream(path, start, length, cleanup))
    response = Response(body, status, headers=headers, direct_passthrough=request.method != "HEAD")
    response.content_length = length
    return response


def _send_source(source, digest: str = "", index: int | None = None):
    """Own verified temporary bytes until exhaustion or early response close."""
    stack = ExitStack()
    try:
        path = stack.enter_context(source)
        digest = normalize_sha256(digest) if digest else sha256_file(path)
        selected = None
        if index is not None:
            selected = chunk_range(index, path.stat().st_size, DEFAULT_CHUNK_SIZE)
            if selected[0] < 0 or selected[1] < selected[0] or selected[0] >= path.stat().st_size:
                stack.close()
                return jsonify({"error": "chunk_not_found"}), 404
        response = _send(path, digest, stack.close, selected)
        if request.method == "HEAD" or response.status_code not in {200, 206}:
            stack.close()
        else:
            response.response = ClosingIterator(response.response, stack.close)
        return response
    except BaseException:
        stack.close()
        raise


def _source_error():
    current_app.logger.warning("Verified Federation source unavailable for %s", request.endpoint)
    return jsonify({"error": "source_unavailable"}), 503


@bp.get("/capabilities")
def capabilities():
    result = capability_summary()
    result.update({
        "transport": "http",
        "curl_resume": True,
        "resources": ["documents", "contacts", "calendars", "tasks"],
        "incoming_chunk_put": True,
        "persistent_transfers": True,
        "delegated_push": True,
        "transfer_capabilities": True,
        "transfer_capability_ttl_seconds": TRANSFER_CAPABILITY_TTL,
        "encrypted_recovery_availability": True,
        "encrypted_recovery_chunk_read": True,
        "encrypted_recovery_chunk_store": True,
        "encrypted_recovery_grant_scope": "recovery:<descriptor_id>",
    })
    return jsonify(result)


@bp.post("/diagnostics/probe")
def diagnostics_probe():
    if request.content_length is None or request.content_length > 1024:
        return jsonify({"error": "invalid_diagnostic_size"}), 413, {"Cache-Control": "no-store"}
    result, status = accept_inbound_probe(current_app.config["DOCUMENT_ROOT"], request)
    if status != 200:
        return jsonify(result), status, {"Cache-Control": "no-store"}
    response = Response(result["body"], status=200, content_type="application/json; charset=utf-8")
    response.headers["X-SimpleOffice-Diagnostic-Signature"] = result["signature"]
    response.headers["Cache-Control"] = "no-store"
    return response


@bp.route("/documents/<document_id>/manifest", methods=["GET", "HEAD"])
def manifest(document_id: str):
    try:
        with _document_source(document_id) as path:
            digest = sha256_file(path)
            size = path.stat().st_size
    except (ValueError, KeyError, FileNotFoundError, PermissionError):
        return jsonify({"error": "not_found"}), 404
    except (OSError, RuntimeError):
        return _source_error()
    return jsonify({
        "document_id": document_id,
        "blob_hash": f"sha256:{digest}",
        "size": size,
        "accept_ranges": "bytes",
        "download": f"/federation/v1/documents/{document_id}/blob",
        "content_addressed_download": f"/federation/v1/blobs/{digest}",
    })


@bp.route("/documents/<document_id>/blob", methods=["GET", "HEAD"])
def document_blob(document_id: str):
    try:
        return _send_source(_document_source(document_id))
    except (ValueError, KeyError, FileNotFoundError, PermissionError):
        return jsonify({"error": "not_found"}), 404
    except (OSError, RuntimeError):
        return _source_error()


@bp.route("/blobs/<digest>", methods=["GET", "HEAD"])
def blob(digest: str):
    try:
        return _send_source(_blob_source(digest), digest)
    except BlobHashMismatch:
        return jsonify({"error": "index_hash_mismatch"}), 409
    except (ValueError, KeyError, FileNotFoundError, PermissionError):
        return jsonify({"error": "not_found"}), 404
    except (OSError, RuntimeError):
        return _source_error()


@bp.get("/blobs/<digest>/manifest")
def blob_manifest(digest: str):
    try:
        with _blob_source(digest) as path:
            result = build_manifest(path, DEFAULT_CHUNK_SIZE)
    except BlobHashMismatch:
        return jsonify({"error": "index_hash_mismatch"}), 409
    except (ValueError, KeyError, FileNotFoundError, PermissionError):
        return jsonify({"error": "not_found"}), 404
    except (OSError, RuntimeError):
        return _source_error()
    result["chunk_download_template"] = f"/federation/v1/blobs/{result['blob_hash']}/chunks/{{index}}"
    return jsonify(result)


@bp.route("/blobs/<digest>/chunks/<int:index>", methods=["GET", "HEAD"])
def blob_chunk(digest: str, index: int):
    try:
        return _send_source(_blob_source(digest), digest, index)
    except BlobHashMismatch:
        return jsonify({"error": "index_hash_mismatch"}), 409
    except (ValueError, KeyError, IndexError, FileNotFoundError, PermissionError):
        return jsonify({"error": "not_found"}), 404
    except (OSError, RuntimeError):
        return _source_error()


@bp.get("/blobs/<digest>/availability")
def availability(digest: str):
    try:
        with _blob_source(digest) as path:
            result = build_manifest(path, DEFAULT_CHUNK_SIZE)
    except BlobHashMismatch:
        return jsonify({"error": "index_hash_mismatch"}), 409
    except (ValueError, KeyError, FileNotFoundError, PermissionError):
        return jsonify({"error": "not_found"}), 404
    except (OSError, RuntimeError):
        return _source_error()
    return jsonify({
        "blob_hash": result["blob_hash"],
        "chunk_count": result["chunk_count"],
        "available": [[0, result["chunk_count"] - 1]] if result["chunk_count"] else [],
    })


def _recovery_query_denied(
    federation: FederationStore,
    peer_id: str,
    *,
    reason: str,
    descriptor_id: str = "",
) -> None:
    federation.record_event(
        "encrypted_recovery_query_denied",
        peer_id=peer_id,
        detail={
            "reason": str(reason)[:120],
            "descriptor_id": str(descriptor_id)[:64],
        },
    )


def _encrypted_recovery_right_allowed(
    root: str | Path,
    peer_id: str,
    descriptor: dict,
    authorization_ref: str,
    right: GrantRight,
    *,
    now: int,
) -> tuple[bool, str]:
    descriptor_id = descriptor["descriptor_id"]
    grant_ref = f"recovery:{descriptor_id}"
    authorization_path = (
        Path(root).expanduser().resolve()
        / ".simpleoffice-v2"
        / "authorization.sqlite3"
    )
    if not authorization_path.is_file():
        return False, "authorization_missing"
    authorization = AuthorizationStore(root)
    if not authorization.allows(
        authorization_ref,
        subject=peer_id,
        right=right,
        object_ref=grant_ref,
        now=now,
    ):
        return False, "authorization_denied"

    policy_path = (
        Path(root).expanduser().resolve()
        / ".simpleoffice-v2"
        / "federation-policy.sqlite3"
    )
    if policy_path.is_file():
        try:
            decision = FederationPolicyStore(root).decision(
                [local_peer_id(), peer_id],
                scope="storage",
                now=now,
                target_peer=peer_id,
                authorization_store=authorization,
                object_refs=(descriptor["object_id"], grant_ref),
            )
        except (RuntimeError, TypeError, ValueError):
            return False, "policy_invalid"
        if not decision.allowed:
            return False, f"policy:{decision.reason}"
    return True, ""


def _encrypted_recovery_transfer_rate_limited(
    federation: FederationStore,
    peer_id: str,
    action: str,
    *,
    now: int,
) -> bool:
    event = f"encrypted_recovery_{action}_attempt"
    if federation.recent_event_count(
        event,
        peer_id=peer_id,
        since=now - ENCRYPTED_RECOVERY_TRANSFER_WINDOW,
    ) >= ENCRYPTED_RECOVERY_TRANSFER_LIMIT:
        federation.record_event(
            f"encrypted_recovery_{action}_rate_limited",
            peer_id=peer_id,
            detail={"window_seconds": ENCRYPTED_RECOVERY_TRANSFER_WINDOW},
        )
        return True
    federation.record_event(event, peer_id=peer_id, detail={})
    return False


@bp.post("/recovery/encrypted/availability")
def encrypted_recovery_availability():
    content_length = request.content_length
    if (
        content_length is None
        or content_length <= 0
        or content_length > ENCRYPTED_RECOVERY_QUERY_MAX_BYTES
    ):
        return jsonify({"error": "invalid_recovery_query_size"}), 413

    root = current_app.config["DOCUMENT_ROOT"]
    federation = _federation()
    try:
        peer_id = authenticate_peer(root, request)
    except ValueError:
        return jsonify({"error": "peer_authentication_failed"}), 401

    now = int(time.time())
    if federation.recent_event_count(
        "encrypted_recovery_query_attempt",
        peer_id=peer_id,
        since=now - ENCRYPTED_RECOVERY_QUERY_WINDOW,
    ) >= ENCRYPTED_RECOVERY_QUERY_LIMIT:
        federation.record_event(
            "encrypted_recovery_query_rate_limited",
            peer_id=peer_id,
            detail={"window_seconds": ENCRYPTED_RECOVERY_QUERY_WINDOW},
        )
        return jsonify({"error": "recovery_query_rate_limited"}), 429
    federation.record_event(
        "encrypted_recovery_query_attempt",
        peer_id=peer_id,
        detail={},
    )

    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        _recovery_query_denied(federation, peer_id, reason="invalid_json")
        return jsonify({"error": "invalid_recovery_query"}), 400
    try:
        descriptor = validate_encrypted_recovery_descriptor(body.get("descriptor"))
        authorization_ref = str(body.get("authorization_ref") or "").strip()
        if not authorization_ref:
            raise ValueError("authorization reference is required")
        chunk_indexes = body.get("chunk_indexes")
        if chunk_indexes is not None and not isinstance(chunk_indexes, list):
            raise ValueError("chunk indexes must be a list")
    except (TypeError, ValueError):
        _recovery_query_denied(federation, peer_id, reason="invalid_descriptor")
        return jsonify({"error": "invalid_recovery_query"}), 400

    descriptor_id = descriptor["descriptor_id"]
    grant_ref = f"recovery:{descriptor_id}"
    authorization_path = (
        Path(root).expanduser().resolve()
        / ".simpleoffice-v2"
        / "authorization.sqlite3"
    )
    if not authorization_path.is_file():
        _recovery_query_denied(
            federation,
            peer_id,
            reason="authorization_missing",
            descriptor_id=descriptor_id,
        )
        return jsonify({"error": "recovery_query_forbidden"}), 403

    authorization = AuthorizationStore(root)
    if not authorization.allows(
        authorization_ref,
        subject=peer_id,
        right=GrantRight.READ,
        object_ref=grant_ref,
        now=now,
    ):
        _recovery_query_denied(
            federation,
            peer_id,
            reason="authorization_denied",
            descriptor_id=descriptor_id,
        )
        return jsonify({"error": "recovery_query_forbidden"}), 403

    policy_path = (
        Path(root).expanduser().resolve()
        / ".simpleoffice-v2"
        / "federation-policy.sqlite3"
    )
    if policy_path.is_file():
        try:
            decision = FederationPolicyStore(root).decision(
                [local_peer_id(), peer_id],
                scope="storage",
                now=now,
                target_peer=peer_id,
                authorization_store=authorization,
                object_refs=(descriptor["object_id"], grant_ref),
            )
        except (RuntimeError, TypeError, ValueError):
            _recovery_query_denied(
                federation,
                peer_id,
                reason="policy_invalid",
                descriptor_id=descriptor_id,
            )
            return jsonify({"error": "recovery_query_forbidden"}), 403
        if not decision.allowed:
            _recovery_query_denied(
                federation,
                peer_id,
                reason=f"policy:{decision.reason}",
                descriptor_id=descriptor_id,
            )
            return jsonify({"error": "recovery_query_forbidden"}), 403

    try:
        result = EncryptedRecoveryChunkSearch(root).availability(
            descriptor,
            chunk_indexes=chunk_indexes,
        )
    except (OSError, RuntimeError, TypeError, ValueError):
        _recovery_query_denied(
            federation,
            peer_id,
            reason="availability_invalid",
            descriptor_id=descriptor_id,
        )
        return jsonify({"error": "invalid_recovery_query"}), 400

    federation.record_event(
        "encrypted_recovery_query_allowed",
        peer_id=peer_id,
        detail={
            "descriptor_id": descriptor_id,
            "requested_chunks": len(result["requested_indexes"]),
            "available_chunks": len(result["available_indexes"]),
        },
    )
    response = jsonify(result)
    response.headers["Cache-Control"] = "no-store"
    return response


@bp.post("/recovery/encrypted/chunk")
def encrypted_recovery_chunk():
    content_length = request.content_length
    if (
        content_length is None
        or content_length <= 0
        or content_length > ENCRYPTED_RECOVERY_QUERY_MAX_BYTES
    ):
        return jsonify({"error": "invalid_recovery_chunk_request_size"}), 413

    root = current_app.config["DOCUMENT_ROOT"]
    federation = _federation()
    try:
        peer_id = authenticate_peer(root, request)
    except ValueError:
        return jsonify({"error": "peer_authentication_failed"}), 401
    now = int(time.time())
    if _encrypted_recovery_transfer_rate_limited(
        federation, peer_id, "chunk_read", now=now
    ):
        return jsonify({"error": "recovery_chunk_rate_limited"}), 429

    body = request.get_json(silent=True)
    try:
        if not isinstance(body, dict):
            raise ValueError("invalid json")
        descriptor = validate_encrypted_recovery_descriptor(body.get("descriptor"))
        authorization_ref = str(body.get("authorization_ref") or "").strip()
        chunk_index = body.get("chunk_index")
        if not authorization_ref:
            raise ValueError("authorization reference is required")
        if isinstance(chunk_index, bool) or not isinstance(chunk_index, int):
            raise ValueError("chunk index must be an integer")
    except (TypeError, ValueError):
        return jsonify({"error": "invalid_recovery_chunk_request"}), 400

    allowed, reason = _encrypted_recovery_right_allowed(
        root,
        peer_id,
        descriptor,
        authorization_ref,
        GrantRight.READ,
        now=now,
    )
    if not allowed:
        federation.record_event(
            "encrypted_recovery_chunk_read_denied",
            peer_id=peer_id,
            detail={
                "reason": reason[:120],
                "descriptor_id": descriptor["descriptor_id"],
            },
        )
        return jsonify({"error": "recovery_chunk_forbidden"}), 403

    try:
        payload = EncryptedRecoveryChunkSearch(root).read_chunk(
            descriptor,
            chunk_index,
        )
    except FileNotFoundError:
        return jsonify({"error": "recovery_chunk_not_found"}), 404
    except (OSError, RuntimeError, TypeError, ValueError):
        return jsonify({"error": "invalid_recovery_chunk_request"}), 400

    row = descriptor["ciphertext_chunks"][chunk_index]
    federation.record_event(
        "encrypted_recovery_chunk_read_allowed",
        peer_id=peer_id,
        detail={
            "descriptor_id": descriptor["descriptor_id"],
            "chunk_index": chunk_index,
            "bytes": len(payload),
        },
    )
    return Response(
        payload,
        200,
        {
            "Content-Type": "application/octet-stream",
            "Content-Length": str(len(payload)),
            "Cache-Control": "no-store",
            "X-Recovery-Descriptor-ID": descriptor["descriptor_id"],
            "X-Recovery-Chunk-Index": str(chunk_index),
            "X-Chunk-SHA256": str(row["ciphertext_sha256"]),
        },
    )


@bp.post("/recovery/encrypted/store")
def encrypted_recovery_store():
    content_length = request.content_length
    if (
        content_length is None
        or content_length <= 0
        or content_length > ENCRYPTED_RECOVERY_STORE_MAX_BYTES
    ):
        return jsonify({"error": "invalid_recovery_store_request_size"}), 413

    root = current_app.config["DOCUMENT_ROOT"]
    federation = _federation()
    try:
        peer_id = authenticate_peer(root, request)
    except ValueError:
        return jsonify({"error": "peer_authentication_failed"}), 401
    now = int(time.time())
    if _encrypted_recovery_transfer_rate_limited(
        federation, peer_id, "chunk_store", now=now
    ):
        return jsonify({"error": "recovery_store_rate_limited"}), 429

    body = request.get_json(silent=True)
    try:
        if not isinstance(body, dict):
            raise ValueError("invalid json")
        descriptor = validate_encrypted_recovery_descriptor(body.get("descriptor"))
        authorization_ref = str(body.get("authorization_ref") or "").strip()
        chunk_index = body.get("chunk_index")
        encoded = body.get("chunk")
        if not authorization_ref:
            raise ValueError("authorization reference is required")
        if isinstance(chunk_index, bool) or not isinstance(chunk_index, int):
            raise ValueError("chunk index must be an integer")
        if chunk_index < 0 or chunk_index >= len(descriptor["ciphertext_chunks"]):
            raise ValueError("chunk index outside descriptor")
        if not isinstance(encoded, str):
            raise ValueError("chunk payload is required")
        expected_size = int(descriptor["ciphertext_chunks"][chunk_index]["ciphertext_size"])
        maximum_encoded = ((expected_size + 2) // 3) * 4 + 8
        if len(encoded) > maximum_encoded:
            raise ValueError("encoded chunk exceeds descriptor size")
        payload = base64.b64decode(encoded.encode("ascii"), validate=True)
    except (UnicodeError, binascii.Error, TypeError, ValueError):
        return jsonify({"error": "invalid_recovery_store_request"}), 400

    allowed, reason = _encrypted_recovery_right_allowed(
        root,
        peer_id,
        descriptor,
        authorization_ref,
        GrantRight.STORE,
        now=now,
    )
    if not allowed:
        federation.record_event(
            "encrypted_recovery_chunk_store_denied",
            peer_id=peer_id,
            detail={
                "reason": reason[:120],
                "descriptor_id": descriptor["descriptor_id"],
            },
        )
        return jsonify({"error": "recovery_store_forbidden"}), 403

    try:
        EncryptedRecoveryChunkSearch(root).store_chunk(
            descriptor,
            chunk_index,
            payload,
        )
    except (OSError, RuntimeError, TypeError, ValueError):
        return jsonify({"error": "invalid_recovery_store_request"}), 400

    federation.record_event(
        "encrypted_recovery_chunk_store_allowed",
        peer_id=peer_id,
        detail={
            "descriptor_id": descriptor["descriptor_id"],
            "chunk_index": chunk_index,
            "bytes": len(payload),
        },
    )
    response = jsonify({
        "ok": True,
        "descriptor_id": descriptor["descriptor_id"],
        "chunk_index": chunk_index,
        "stored": True,
    })
    response.headers["Cache-Control"] = "no-store"
    return response


def _complete_incoming(jobs: FederationStore, transfer: dict, target: Path, *, reuse_empty: bool = False) -> dict | None:
    job_id = transfer["transfer_id"]
    digest = transfer["blob_hash"]
    if not verify_file(target, digest):
        jobs.update_transfer(job_id, status="failed", error="final hash mismatch")
        return None
    final = jobs.incoming / f"{digest}.blob"
    if (
        reuse_empty and not final.is_symlink() and final.is_file()
        and final.stat().st_size == 0 and verify_file(final, digest)
    ):
        target.unlink()
    else:
        target.replace(final)
    return jobs.update_transfer(
        job_id, status="complete", transferred_bytes=int(transfer.get("total_bytes", 0)),
        final_path=str(final), error="",
    )


def _complete_prepared_empty(jobs: FederationStore, transfer: dict) -> dict | None:
    job_id = transfer["transfer_id"]
    target = jobs.incoming / f"{job_id}.part"
    jobs.require_transfer_peers_allowed(job_id)
    if transfer.get("final_path") != str(target) or target.is_symlink():
        return None
    try:
        if target.is_file() and target.stat().st_size == 0:
            return _complete_incoming(jobs, transfer, target, reuse_empty=True)
    except FileNotFoundError:
        # Another authorized retry may have moved the same staged file.
        pass
    current = jobs.get_transfer(job_id) or {}
    if (
        current.get("status") == "complete" and current.get("direction") == "incoming"
        and current.get("blob_hash") == transfer["blob_hash"]
    ):
        return current  # Only acknowledge completion already persisted by that retry.
    return None


@bp.post("/transfers/prepare")
def prepare_transfer():
    body = request.get_json(silent=True) or {}
    try:
        digest = normalize_sha256(body.get("blob_hash", ""))
        size = int(body.get("size", 0))
        result_manifest = body.get("manifest") or {}
        if not manifest_valid(result_manifest):
            raise ValueError("invalid manifest")
        if normalize_sha256(result_manifest.get("blob_hash", "")) != digest:
            raise ValueError("manifest blob mismatch")
        if int(result_manifest.get("size", -1)) != size:
            raise ValueError("manifest size mismatch")
        request_limit = current_app.config.get("MAX_CONTENT_LENGTH")
        max_transfer_size = int(request_limit) * 100 if request_limit is not None else 512 * 1024 * 1024 * 100
        if size < 0 or size > max_transfer_size:
            raise ValueError("invalid size")
        total_chunks = int(result_manifest.get("chunk_count", body.get("chunk_count", 0)))
        if total_chunks < 0 or total_chunks > 1_000_000:
            raise ValueError("invalid chunk count")
    except (KeyError, TypeError, ValueError):
        return jsonify({"error": "invalid_transfer"}), 400
    delegated = bool(body.get("delegated", False))
    empty = size == 0 and not delegated
    job_id = str(body.get("transfer_id") or transfer_id())[:160]
    if empty and (not empty_transfer_manifest(result_manifest) or not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", job_id)):
        return jsonify({"error": "invalid_transfer"}), 400
    jobs = _federation()
    existing = jobs.get_transfer(job_id)
    if existing:
        if normalize_sha256(existing.get("blob_hash", "")) != digest:
            return jsonify({"error": "transfer_conflict", "transfer_id": job_id}), 409
        if (
            empty and existing.get("status") == "prepared" and existing.get("direction") == "incoming"
            and not existing.get("has_capability") and existing.get("error") != "peer_banned"
            and existing.get("total_bytes") == 0
            and existing.get("total_chunks") == 0 and empty_transfer_manifest(existing.get("manifest"))
            and existing.get("operation") == str(body.get("operation", "COPY")).upper()
            and existing.get("source_peer") == str(body.get("source_peer", ""))[:128]
        ):
            try:
                resumed = _complete_prepared_empty(jobs, existing)
            except PeerBanned:
                return jsonify({"error": "transfer_closed"}), 409
            if resumed is None:
                return jsonify({"error": "final_hash_mismatch"}), 409
            existing = resumed
        return jsonify({
            "transfer_id": job_id,
            "status": existing.get("status"),
            "have_bitmap": existing.get("have_bitmap", ""),
            "transferred_bytes": existing.get("transferred_bytes", 0),
            "total_bytes": existing.get("total_bytes", 0),
            "status_url": f"/federation/v1/transfers/{job_id}/status",
        }), 200
    capability = secrets.token_urlsafe(32) if delegated else ""
    partial = jobs.incoming / f"{job_id}.part"
    if empty:
        try:
            partial.touch(mode=0o600, exist_ok=False)
        except FileExistsError:
            return jsonify({"error": "transfer_conflict", "transfer_id": job_id}), 409
    else:
        preallocate(partial, size)
    jobs.create_transfer(
        job_id,
        direction="incoming",
        operation=str(body.get("operation", "COPY")).upper(),
        blob_hash=digest,
        status="prepared",
        source_peer=str(body.get("source_peer", ""))[:128],
        total_bytes=size,
        total_chunks=total_chunks,
        manifest=result_manifest,
        capability=capability,
    )
    if empty:
        try:
            prepared = jobs.update_transfer(job_id, final_path=str(partial))
            if _complete_prepared_empty(jobs, prepared) is None:
                return jsonify({"error": "final_hash_mismatch"}), 409
        except PeerBanned:
            return jsonify({"error": "transfer_closed"}), 409
    else:
        jobs.update_transfer(job_id, final_path=str(partial))
    response = {
        "transfer_id": job_id,
        "status": "complete" if empty else "prepared",
        "have_bitmap": "",
        "transferred_bytes": 0,
        "total_bytes": size,
        "chunk_upload_template": f"/federation/v1/transfers/{job_id}/chunks/{{index}}",
        "status_url": f"/federation/v1/transfers/{job_id}/status",
    }
    if capability:
        response["transfer_capability"] = capability
        response["transfer_capability_expires_in"] = TRANSFER_CAPABILITY_TTL
    return jsonify(response), 201


@bp.post("/delegations/push")
def delegated_push():
    body = request.get_json(silent=True) or {}
    try:
        job_id = str(body.get("transfer_id") or "")[:160]
        digest = normalize_sha256(body.get("blob_hash", ""))
        target_url = validate_transient_target(str(body.get("target_url") or ""))
        capability = str(body.get("target_capability") or "")
        result_manifest = body.get("manifest") or {}
        if not job_id or len(capability) < 24 or not manifest_valid(result_manifest):
            raise ValueError("invalid delegation")
        if normalize_sha256(result_manifest.get("blob_hash", "")) != digest:
            raise ValueError("manifest mismatch")
    except (TypeError, ValueError):
        return jsonify({"error": "invalid_delegation"}), 400
    jobs = _federation()
    existing = jobs.get_transfer(job_id)
    if existing:
        if normalize_sha256(existing.get("blob_hash", "")) != digest:
            return jsonify({"error": "transfer_conflict"}), 409
    else:
        jobs.create_transfer(
            job_id,
            direction="delegated-outgoing",
            operation=str(body.get("operation", "COPY")).upper(),
            blob_hash=digest,
            status="queued",
            target_url=target_url,
            total_bytes=int(result_manifest.get("size", 0)),
            total_chunks=int(result_manifest.get("chunk_count", 0)),
            manifest=result_manifest,
            capability=capability,
        )
    try:
        result = push_blob_to_transient_target(current_app.config["DOCUMENT_ROOT"], job_id)
    except Exception:
        return jsonify({"error": "delegated_transfer_failed", "transfer_id": job_id}), 502
    result.pop("capability_enc", None)
    result.pop("final_path", None)
    return jsonify(result)


@bp.put("/transfers/<job_id>/chunks/<int:index>")
def receive_transfer_chunk(job_id: str, index: int):
    jobs = _federation()
    transfer = jobs.get_transfer(job_id)
    if not transfer or transfer.get("direction") != "incoming":
        return jsonify({"error": "transfer_not_found"}), 404
    if transfer.get("status") in {"complete", "cancelled"} or transfer.get("error") == "peer_banned":
        return jsonify({"error": "transfer_closed"}), 409
    result_manifest = transfer.get("manifest") or {}
    chunks = result_manifest.get("chunks") or []
    if index < 0 or index >= len(chunks):
        return jsonify({"error": "chunk_not_found"}), 404
    chunk = chunks[index]
    data = request.get_data(cache=False)
    expected_length = int(chunk.get("length", -1))
    expected_hash = str(chunk.get("hash", ""))
    if len(data) != expected_length:
        return jsonify({"error": "wrong_length"}), 400
    try:
        if not verify_chunk(data, expected_hash):
            return jsonify({"error": "hash_mismatch"}), 409
    except ValueError:
        return jsonify({"error": "invalid_manifest_hash"}), 409
    try:
        jobs.require_transfer_peers_allowed(job_id)
        target = Path(str(transfer.get("final_path") or ""))
        resolved = target.resolve()
        if jobs.incoming.resolve() not in (resolved, *resolved.parents):
            return jsonify({"error": "unsafe_target"}), 409
        write_chunk(target, int(chunk.get("offset", 0)), data)
        have = jobs.have(job_id)
        have.add(index)
        jobs.set_have(job_id, have, int(transfer.get("total_chunks", len(chunks))))
        transferred = sum(int(chunks[i].get("length", 0)) for i in have if i < len(chunks))
        jobs.update_transfer(job_id, status="receiving", transferred_bytes=transferred)
        if complete(have, int(transfer.get("total_chunks", len(chunks)))):
            if _complete_incoming(jobs, transfer, target) is None:
                return jsonify({"error": "final_hash_mismatch"}), 409
    except PeerBanned:
        return jsonify({"error": "transfer_closed"}), 409
    current = jobs.get_transfer(job_id) or {}
    return jsonify({
        "transfer_id": job_id,
        "chunk": index,
        "status": current.get("status"),
        "transferred_bytes": current.get("transferred_bytes", 0),
        "total_bytes": current.get("total_bytes", 0),
    })


@bp.get("/transfers/<job_id>/status")
def transfer_status(job_id: str):
    transfer = _federation().get_transfer(job_id)
    if not transfer:
        return jsonify({"error": "transfer_not_found"}), 404
    transfer.pop("capability_enc", None)
    transfer.pop("final_path", None)
    return jsonify(transfer)
