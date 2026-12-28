"""V1-only finalization of one verified ordinary document; no second importer."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import mimetypes
import shutil
from pathlib import Path
from types import SimpleNamespace

from .file_lock import exclusive_file_lock
from .folder_import_validation import valid_stored_source_path, _windows_reserved_segment
from .upload_staging import MIB, RESERVE, StagingError, _verify_full
from .v2.contracts import ErrorCode, LogicalObjectId, StorageLocation

RECEIPT_TTL = 7 * 24 * 60 * 60
MAX_RECEIPTS = 4096
PURPOSE = "document-file"

_LOG = logging.getLogger(__name__)


def _ambiguous(phase, result=None):
    """Report only fixed internal phase and typed adapter code, never payloads."""
    code = getattr(getattr(result, "error", None), "code", None)
    detail = code.value if isinstance(code, ErrorCode) else "none"
    _LOG.error("document_staging_ambiguous stage=%s detail=%s", phase, detail)
    return StagingError("ambiguous")


def document_target(account, upload_id, filename):
    if (not isinstance(filename, str) or "/" in filename or "\\" in filename
            or not valid_stored_source_path(filename, filename)
            or _windows_reserved_segment(filename) or len(filename.encode("utf-8")) > 200):
        raise StagingError("invalid")
    identity = hashlib.sha256(f"{account}:{upload_id}".encode()).hexdigest()[:20]
    return f"inbox/{identity}-{filename}"


def source_key(account, upload_id):
    return "chunk-upload:" + hashlib.sha256(f"{account}:{upload_id}".encode()).hexdigest()


def target_key(target):
    return hashlib.sha256(target.encode("utf-8")).hexdigest()


class VerifiedSource:
    """V1 storage must read bounded chunks to EOF; verify before atomic rename."""
    def __init__(self, source, total, digest, authorize=None):
        self.source = source
        self.authorize = authorize
        self.total = total
        self.digest = digest
        self.size = 0
        self.sha = hashlib.sha256()
        self.verified = False

    def read(self, size):
        if type(size) is not int or not 1 <= size <= MIB:
            raise OSError("unbounded staged source read")
        if self.authorize is not None:
            self.authorize()
        block = self.source.read(size)
        if not isinstance(block, bytes) or len(block) > size:
            raise OSError("invalid staged source read")
        self.size += len(block)
        if self.size > self.total:
            raise OSError("staged source length mismatch")
        if block:
            self.sha.update(block)
        elif self.size != self.total or not hmac.compare_digest(self.sha.hexdigest(), self.digest):
            raise OSError("staged source integrity mismatch")
        else:
            self.verified = True
        if self.authorize is not None:
            self.authorize()
        return block


class DigestSink:
    def __init__(self, total):
        self.total = total
        self.size = 0
        self.sha = hashlib.sha256()

    def write(self, block):
        self.size += len(block)
        if self.size > self.total:
            raise OSError("stored content length mismatch")
        self.sha.update(block)
        return len(block)


def nearest_existing(path):
    path = Path(path)
    while not path.exists():
        if path.is_symlink() or path.parent == path:
            raise StagingError("storage")
        path = path.parent
    if not path.is_dir() or path.is_symlink():
        raise StagingError("storage")
    return path.resolve(strict=True)


def volume_plan(stage_root, document_root, target_parent, quarantine_parent, total):
    """One full-size peak per device: quarantine and V1 rename are sequential."""
    stage = nearest_existing(stage_root)
    stage_dev = stage.stat().st_dev
    plan = {}
    for value in (target_parent, quarantine_parent):
        if value is None:
            continue
        path = nearest_existing(value)
        if not path.is_relative_to(document_root):
            raise StagingError("storage")
        dev = path.stat().st_dev
        free = shutil.disk_usage(path).free
        old = plan.get(dev)
        plan[dev] = free if old is None else min(free, old)
    for free in plan.values():
        if total > max(0, free - RESERVE):
            raise StagingError("space")
    return int(stage_dev in plan), plan.get(stage_dev)


def enforce_current_cap(config, total):
    # Positive settings still limit the whole document, including a file
    # staged before an administrator lowered the limit.
    if config.get("UPLOAD_LIMIT_MIB") == 0:
        return
    limit = config.get("MAX_CONTENT_LENGTH", 512 * MIB)
    if type(limit) is not int or limit <= 0 or total > limit:
        raise StagingError("limit")


def require_private_destination(stage_root, destination_parent):
    # A verified private copy can only be published atomically on its device.
    # No visible cross-device temporary or overwrite rename fallback.
    if nearest_existing(stage_root).stat().st_dev != nearest_existing(destination_parent).stat().st_dev:
        raise StagingError("target_staging")


class DocumentReceipt:
    """Control-only tombstone in existing private staging SQLite, not a document store."""
    def __init__(self, stage):
        self.stage = stage

    def initialize(self):
        with self.stage._tx() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS document_finalize (
                id TEXT PRIMARY KEY, account TEXT NOT NULL, owner TEXT NOT NULL,
                binding TEXT NOT NULL, sha TEXT NOT NULL, total INTEGER NOT NULL,
                target_key TEXT NOT NULL, defaults_json TEXT NOT NULL,
                malware_status TEXT NOT NULL, document_id TEXT NOT NULL DEFAULT '',
                phase TEXT NOT NULL CHECK(phase IN ('intent','done')),
                updated INTEGER NOT NULL)""")

    def get(self, db, upload_id, account, owner, binding):
        row = db.execute("SELECT * FROM document_finalize WHERE id=?", (upload_id,)).fetchone()
        if row is None:
            return None
        if (row["updated"] <= self.stage._now() - RECEIPT_TTL
                or not hmac.compare_digest(row["account"], account)
                or not hmac.compare_digest(row["owner"], owner)
                or not hmac.compare_digest(row["binding"], binding)):
            raise StagingError("not_found")
        return row

    def intent(self, db, stage_row, target, defaults, malware_status):
        snapshot = json.dumps(defaults, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        if len(snapshot.encode("utf-8")) > 32768:
            raise StagingError("invalid")
        if db.execute("SELECT COUNT(*) FROM document_finalize").fetchone()[0] >= MAX_RECEIPTS:
            raise StagingError("busy")
        db.execute("""INSERT INTO document_finalize
            (id,account,owner,binding,sha,total,target_key,defaults_json,malware_status,phase,updated)
            VALUES (?,?,?,?,?,?,?,?,?,'intent',?)""",
            (stage_row["id"], stage_row["account"], stage_row["owner"], stage_row["binding"],
             stage_row["sha"], stage_row["total"], target_key(target), snapshot, malware_status,
             self.stage._now()))

    def finish(self, db, upload_id, document_id):
        changed = db.execute("""UPDATE document_finalize
            SET phase='done',document_id=?,updated=? WHERE id=? AND phase='intent'""",
            (document_id, self.stage._now(), upload_id))
        if changed.rowcount != 1:
            raise StagingError("integrity")


def verify_document(store, storage, reference, target, sha256, total, authorize):
    authorize("read", target)
    try:
        metadata = store.get_document(reference)
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        raise _ambiguous("readback_metadata") from exc
    if (metadata.get("last_path") != target or metadata.get("sha256") != sha256
            or metadata.get("deleted_at") or metadata.get("system_state") == "webdav_deleted"):
        raise _ambiguous("readback_identity")
    document_id = metadata.get("document_id")
    sink = DigestSink(total)
    copied = storage.copy_verified_to(LogicalObjectId(document_id), sink)
    if not copied.ok:
        raise _ambiguous("readback_copy", copied)
    if (copied.value.object_id.value != document_id
            or copied.value.location.relative_path != target or copied.value.version != sha256
            or type(copied.value.size) is not int or copied.value.size != total
            or sink.size != total or not hmac.compare_digest(sink.sha.hexdigest(), sha256)):
        raise _ambiguous("readback_result")
    authorize("read", target)
    try:
        current = store.get_document(document_id)
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        raise _ambiguous("readback_current") from exc
    if any(current.get(key) != metadata.get(key) for key in ("document_id", "last_path", "sha256", "deleted_at", "system_state")):
        raise _ambiguous("readback_changed")
    if "size" in current and (type(current["size"]) is not int or current["size"] != total):
        raise _ambiguous("readback_size")
    return current


def confirm_origin(store, metadata, *, actor, upload_source, filename, sha256, total, defaults, fresh, authorize):
    expected = {"source": "web-chunk", "source_key": upload_source,
                "original_name": filename, "sha256": sha256, "size": total}
    origin = metadata.get("attributes", {}).get("chunk_upload_origin")
    if origin is not None:
        if (not isinstance(origin, dict)
                or json.dumps(origin, sort_keys=True, allow_nan=False) != json.dumps(expected, sort_keys=True, allow_nan=False)):
            raise _ambiguous("origin_existing")
        return
    history = metadata.get("content_history", [])
    if (not isinstance(history, list) or not history or not isinstance(history[0], dict)
            or history[0].get("actor") != actor or history[0].get("sha256") != sha256
            or type(history[0].get("size")) is not int or history[0]["size"] != total
            or type(metadata.get("content_revision")) is not int or metadata["content_revision"] != 1):
        raise _ambiguous("origin_history")
    tags, state = defaults["tags"], defaults["state"]
    authorize("write", metadata["last_path"])
    if fresh:
        if metadata.get("state") != state:
            store.set_state(metadata["document_id"], state, actor)
        tags = [*metadata.get("tags", []), *tags]
    else:
        # Never replay a possibly already modified user's default metadata.
        if (metadata.get("state") != state
                or not set(tags).issubset(metadata.get("tags", []))):
            raise _ambiguous("origin_defaults")
        tags = None
    store.update_metadata(metadata["document_id"], attributes={"chunk_upload_origin": expected},
                          tags=tags, author=actor)
    current = store.get_document(metadata["document_id"])
    if (current.get("sha256") != sha256 or current.get("last_path") != metadata["last_path"]
            or json.dumps(current.get("attributes", {}).get("chunk_upload_origin"), sort_keys=True, allow_nan=False)
            != json.dumps(expected, sort_keys=True, allow_nan=False)):
        raise _ambiguous("origin_confirmation")


def adopt_folder_replay(stage, row, folder, store, storage, ledger, defaults, inbox_enabled, scan_enabled, authorize):
    """A different staged transport may find an already imported folder file.

    Confirm existing origin and exact current bytes, never repair unknown origin
    or overwrite existing metadata even when the new bytes are identical.
    """
    from .v3_inbox import read_existing_inbox_item
    upload_id, sha256, total = row['id'], row['sha'], row['total']
    with stage._file(upload_id) as handle:
        _verify_full(handle,row)
    metadata = folder.check_receipt(store,storage,sha256,total,authorize)
    malware_status = 'not_configured'
    if inbox_enabled:
        item = read_existing_inbox_item(store.root, 'web', folder.source_key, folder.actor)
        if (item is None or item.status != 'accepted' or item.document_id != metadata['document_id']
                or item.sha256 != sha256 or item.size != total
                or (scan_enabled and item.malware_status != 'clean')):
            raise StagingError('scan_policy' if scan_enabled else 'ambiguous')
        malware_status = item.malware_status
    authorize('read',folder.target)
    defaults = {**defaults,'inbox_enabled':inbox_enabled,'scan_enabled':scan_enabled}
    with stage._tx() as db:
        ledger.intent(db,row,folder.target,defaults,malware_status)
        ledger.finish(db,upload_id,metadata['document_id'])
    with stage._tx() as db:
        stage._remove(db,upload_id)
    return {'document_id':metadata['document_id'],'replayed':True}


def finalize_document(stage, *, upload_id, account, owner, binding, filename, actor, config, defaults, authorize, folder=None):
    """Authorize callback rechecks current account/session/feature/VFS ACL every time.

    Returns the same verified document ID on a lost ACK; ambiguous commit never
    invokes a second importer. Route maps StagingError codes to private responses.
    """
    from .document_store import DocumentStore
    from .v2.adapters.document_store import DocumentStoreStorageAdapter
    from .v2.cutover import load_cutover_state
    from .v2.storage_runtime import storage_for
    from .v3_capabilities import enabled
    from .v3_inbox import InboxStore
    from .v3_inbox_web import begin_web_inbox_upload, complete_web_inbox_upload

    root = Path(config["DOCUMENT_ROOT"]).resolve(strict=True)
    if folder is not None and (folder.actor != actor or folder.filename != filename):
        raise StagingError("invalid")
    purpose = PURPOSE if folder is None else "folder-file"
    target = document_target(account, upload_id, filename) if folder is None else folder.target
    authorize("read", target)
    if load_cutover_state(root).mode != "v1":
        raise StagingError("storage_mode")
    storage = storage_for(root, actor)
    if type(storage) is not DocumentStoreStorageAdapter:
        raise StagingError("storage_mode")
    store = DocumentStore(root)
    ledger = DocumentReceipt(stage)
    final_lock = stage.root / ".document-finalize.lock"
    if final_lock.is_symlink():
        raise StagingError("storage")
    stage._path(upload_id)
    with exclusive_file_lock(final_lock, blocking=False) as acquired:
        if not acquired:
            raise StagingError("busy")
        with stage._stripe(upload_id):
            with stage._read_tx() as db:
                receipt = ledger.get(db, upload_id, account, owner, binding)
            if receipt is not None and receipt["target_key"] != target_key(target):
                raise StagingError("not_found")
            key = source_key(account, upload_id) if folder is None else folder.source_key
            if receipt is not None and receipt["phase"] == "done":
                if folder is not None:
                    metadata = folder.check_receipt(store, storage, receipt["sha"], receipt["total"], authorize)
                    if metadata["document_id"] != receipt["document_id"]:
                        raise StagingError("ambiguous")
                    return {"document_id": metadata["document_id"], "replayed": True}
                metadata = verify_document(store, storage, receipt["document_id"], target,
                                           receipt["sha"], receipt["total"], authorize)
                expected = {"source": "web-chunk", "source_key": key, "original_name": filename,
                            "sha256": receipt["sha"], "size": receipt["total"]}
                origin = metadata.get("attributes", {}).get("chunk_upload_origin")
                if json.dumps(origin, sort_keys=True, allow_nan=False) != json.dumps(expected, sort_keys=True, allow_nan=False):
                    raise _ambiguous("replay_origin")
                return {"document_id": metadata["document_id"], "replayed": True}
            inbox_enabled = enabled("v3.inbox", root=root)
            scan_enabled = bool(config.get("WEBDAV_UPLOAD_SCAN", False))
            if scan_enabled and not inbox_enabled:
                raise StagingError("scan_policy")
            fresh = receipt is None
            try:
                if fresh:
                    authorize("write", target)
                    with stage._read_tx() as db:
                        row = stage._row(db, upload_id, account, owner, purpose, binding)
                    if row["offset"] != row["total"]:
                        raise StagingError("incomplete")
                    sha256, total = row["sha"], row["total"]
                    enforce_current_cap(config, total)
                    destination = root / target
                    require_private_destination(stage.root, destination.parent)
                    if destination.exists() or destination.is_symlink() or store._db_id_for_key(target) is not None:
                        if folder is None or destination.is_symlink():
                            raise StagingError("conflict")
                        return adopt_folder_replay(stage, row, folder, store, storage, ledger, defaults,
                                                  inbox_enabled, scan_enabled, authorize)
                    store._safe_managed_relative_path(target, require_name=True)
                    quarantine = root / ".simpleoffice-meta" / "webdav-upload-quarantine" if scan_enabled else None
                    if quarantine is not None and (quarantine.is_symlink() or quarantine.parent.is_symlink()):
                        raise StagingError("storage")
                    with stage._file(upload_id) as handle:
                        _verify_full(handle, row)
                        # Reserve phase-peak on each actual volume under global finalize lease.
                        copies, shared_free = volume_plan(stage.root, root, destination.parent, quarantine, total)
                        with stage._tx() as db:
                            db.execute("UPDATE staging SET copies=0 WHERE id=?", (upload_id,))
                            stage._check_space(db, copies * total, free_override=shared_free)
                            db.execute("UPDATE staging SET copies=? WHERE id=?", (copies, upload_id))
                        item = SimpleNamespace(filename=filename, stream=handle,
                                               mimetype=mimetypes.guess_type(filename)[0] or "")
                        inbox = begin_web_inbox_upload(config, item, actor, key)
                        if (inbox["error"] or (scan_enabled and inbox["malware_status"] != "clean")
                                or (inbox["item"] is not None and inbox["item"].status == "accepted")):
                            raise StagingError("scan")
                        malware_status = inbox["malware_status"]
                        authorize("write", target)
                        if load_cutover_state(root).mode != "v1" or destination.exists() or destination.is_symlink():
                            raise StagingError("conflict")
                        store._safe_managed_relative_path(target, require_name=True)
                        enforce_current_cap(config, total)
                        require_private_destination(stage.root, destination.parent)
                        copies, shared_free = volume_plan(stage.root, root, destination.parent, None, total)
                        defaults = {**defaults, "inbox_enabled": inbox_enabled, "scan_enabled": scan_enabled}
                        with stage._tx() as db:
                            row = stage._row(db, upload_id, account, owner, purpose, binding)
                            db.execute("UPDATE staging SET copies=0 WHERE id=?", (upload_id,))
                            stage._check_space(db, copies * total, free_override=shared_free)
                            db.execute("UPDATE staging SET copies=? WHERE id=?", (copies, upload_id))
                            ledger.intent(db, row, target, defaults, malware_status)
                        # Once intent is durable no automatic second import is allowed.
                        handle.seek(0)
                        def publication_guard():
                            authorize("write", target)
                            enforce_current_cap(config, total)
                            if (load_cutover_state(root).mode != "v1"
                                    or enabled("v3.inbox", root=root) is not inbox_enabled
                                    or bool(config.get("WEBDAV_UPLOAD_SCAN", False)) is not scan_enabled):
                                raise StagingError("scan_policy")
                        source = VerifiedSource(handle, total, sha256, publication_guard)
                        result = storage.import_stream_at(
                            StorageLocation(target), source, max_bytes=total,
                            private_staging_directory=stage.root,
                            private_staging_id=upload_id, expected_sha256=sha256,
                            private_publish_check=publication_guard,
                        )
                        if not result.ok:
                            raise _ambiguous("import_stream", result)
                        if (not source.verified or result.value.version != sha256
                                or result.value.location.relative_path != target
                                or type(result.value.size) is not int or result.value.size != total):
                            raise _ambiguous("import_result")
                        document_id = result.value.object_id.value
                else:
                    # An intent is an ambiguous outcome: only verified read-back, never import.
                    sha256, total = receipt["sha"], receipt["total"]
                    defaults = json.loads(receipt["defaults_json"])
                    malware_status = receipt["malware_status"]
                    if (defaults.get("inbox_enabled") is not inbox_enabled
                            or defaults.get("scan_enabled") is not scan_enabled
                            or (scan_enabled and malware_status != "clean")):
                        raise StagingError("scan_policy")
                    document_id = target
                metadata = verify_document(store, storage, document_id, target, sha256, total, authorize)
                if folder is None:
                    confirm_origin(store, metadata, actor=actor, upload_source=key, filename=filename,
                                   sha256=sha256, total=total, defaults=defaults, fresh=fresh, authorize=authorize)
                else:
                    import logging
                    folder.confirm_origin(store, metadata, actor=actor, sha256=sha256, total=total,
                                          defaults=defaults, fresh=fresh, authorize=authorize,
                                          logger=logging.getLogger(__name__))
                    verified = folder.check_receipt(store,storage,sha256,total,authorize)
                    if verified['document_id'] != metadata['document_id']:
                        raise StagingError("ambiguous")
                metadata = verify_document(store, storage, metadata["document_id"], target, sha256, total, authorize)
                if inbox_enabled:
                    item = InboxStore(root).begin("web", key, filename, actor)
                    if item.status == "accepted":
                        if (item.document_id != metadata["document_id"] or item.sha256 != sha256
                                or item.size != total or item.malware_status != malware_status):
                            raise _ambiguous("inbox_existing")
                    else:
                        complete_web_inbox_upload(str(root), {"malware_status": malware_status},
                            source_key=key, original_name=filename, actor=actor,
                            document_id=metadata["document_id"], imported_metadata=metadata,
                            imported_size=total, mime_type=mimetypes.guess_type(filename)[0] or "")
                        item = InboxStore(root).get(item.item_id)
                        if (item.status != "accepted" or item.document_id != metadata["document_id"]
                                or item.sha256 != sha256 or item.size != total
                                or item.malware_status != malware_status):
                            raise _ambiguous("inbox_confirmation")
                authorize("read", target)
                # Receipt commit precedes staged byte cleanup. A cleanup failure
                # cannot erase the known document result or invite re-import.
                with stage._tx() as db:
                    ledger.finish(db, upload_id, metadata["document_id"])
                with stage._tx() as db:
                    stage._remove(db, upload_id)
                return {"document_id": metadata["document_id"], "replayed": not fresh}
            finally:
                # The intent/receipt persists independently of physical staging.
                with stage._tx() as db:
                    db.execute("UPDATE staging SET copies=0 WHERE id=?", (upload_id,))


def cancel_document_stage(stage, upload_id, account, owner, binding, *, purpose=PURPOSE):
    """Only abort before commit intent; never delete a managed document."""
    ledger = DocumentReceipt(stage)
    stage._path(upload_id)
    with stage._stripe(upload_id), stage._tx() as db:
        if ledger.get(db, upload_id, account, owner, binding) is not None:
            raise StagingError("committing")
        stage._row(db, upload_id, account, owner, purpose, binding)
        stage._remove(db, upload_id)


def document_stage_status(stage, upload_id, account, owner, binding, *, purpose=PURPOSE):
    """Read-only receipt status; final POST rechecks the actual document."""
    stage._path(upload_id)
    ledger = DocumentReceipt(stage)
    with stage._read_tx() as db:
        receipt = ledger.get(db, upload_id, account, owner, binding)
        if receipt is not None:
            return {"upload_id": upload_id, "total_bytes": receipt["total"],
                    "offset": receipt["total"], "state": "committed" if receipt["phase"] == "done" else "confirmation_required"}
    return stage.status(upload_id, account, owner, purpose, binding)
