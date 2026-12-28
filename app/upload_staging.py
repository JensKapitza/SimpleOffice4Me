"""Private, resource-reserved resumable upload staging (not document storage)."""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import shutil
import sqlite3
import stat
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from threading import BoundedSemaphore, Event, Thread
import logging

from .file_lock import exclusive_file_lock
from .safe_paths import PRIVATE_STAGE_SEGMENT

MIB = 1024 * 1024
MAX_CHUNK = 8 * MIB
RESERVE = 256 * MIB
TTL = 24 * 60 * 60
MAX_ACTIVE = 32
MAX_ACCOUNT = 4
ORPHAN_SWEEP_LIMIT = 128
PRUNE_INTERVAL = 5 * 60
_LOG = logging.getLogger(__name__)
# Protocol representation limit, not a practical file or quota cap.
MAX_SAFE_INTEGER = (1 << 53) - 1
# Resource reservation is on the private staging volume, shared by this instance.
PURPOSE_COPIES = {"amazon-zip": 0, "document-file": 0, "folder-file": 0}
_READ_SLOTS = BoundedSemaphore(4)
_HEX = re.compile(r"[0-9a-f]{64}")
_ID = re.compile(r"[0-9a-f]{32}")


class StagingError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _digest(value):
    if not isinstance(value, str) or not _HEX.fullmatch(value):
        raise StagingError("invalid")
    return value


def _size(value, minimum=1, maximum=MAX_SAFE_INTEGER):
    if type(value) is not int or not minimum <= value <= maximum:
        raise StagingError("invalid")
    return value


def _read_chunk(source, length, expected):
    _size(length, 1, MAX_CHUNK)
    _digest(expected)
    result = bytearray()
    sha = hashlib.sha256()
    while len(result) < length:
        need = min(MIB, length - len(result))
        block = source.read(need)
        if not isinstance(block, bytes) or not block or len(block) > need:
            raise StagingError("length")
        result.extend(block)
        sha.update(block)
    if source.read(1) != b"":
        raise StagingError("length")
    if not hmac.compare_digest(sha.hexdigest(), expected):
        raise StagingError("hash")
    return result


def _check_range(row, offset, length):
    _size(offset, 0)
    _size(length, 1, MAX_CHUNK)
    if (offset >= row["total"] or offset % row["chunk"] or offset > row["offset"]
            or length != min(row["chunk"], row["total"] - offset)
            or (offset < row["offset"] and offset + length > row["offset"])):
        raise StagingError("offset")
    return offset < row["offset"]


def _commit_chunk(handle, committed, offset, payload, expected, duplicate):
    handle.seek(0, os.SEEK_END)
    if handle.tell() < committed:
        raise StagingError("integrity")
    # Recover a crash between file fsync and ledger commit; do not trust a tail.
    if handle.tell() > committed:
        handle.truncate(committed)
        handle.flush()
        os.fsync(handle.fileno())
    handle.seek(offset)
    if duplicate:
        existing = handle.read(len(payload))
        if (len(existing) != len(payload)
                or not hmac.compare_digest(hashlib.sha256(existing).hexdigest(), expected)):
            raise StagingError("offset")
        return committed
    try:
        if handle.write(payload) != len(payload):
            raise OSError("short staging write")
        handle.flush()
        os.fsync(handle.fileno())
    except BaseException:
        handle.truncate(committed)
        handle.flush()
        os.fsync(handle.fileno())
        raise
    return committed + len(payload)


def _verify_full(handle, row):
    handle.seek(0)
    digest, size = hashlib.sha256(), 0
    while block := handle.read(MIB):
        size += len(block)
        if size > row["total"]:
            raise StagingError("integrity")
        digest.update(block)
    if size != row["total"] or not hmac.compare_digest(digest.hexdigest(), row["sha"]):
        raise StagingError("integrity")
    handle.seek(0)


def _private_directory(path):
    if path.is_symlink():
        raise StagingError("storage")
    path.mkdir(mode=0o700, exist_ok=True)
    if not path.is_dir() or path.is_symlink():
        raise StagingError("storage")
    if os.name == "posix":
        path.chmod(0o700)


class ChunkStaging:
    """Call only after auth, CSRF, feature and source authorization.

    account, owner and binding are 64-char server-generated HMACs, scoped to
    the configured document root. Never accept
    these fields from a client. Same upload ID is not a bearer credential.
    A verified stream is borrowed only while its fixed stripe lock is held.
    """
    def __init__(self, document_root, private_root, *, create=False):
        root = Path(document_root).resolve(strict=True)
        private = Path(private_root).resolve(strict=True)
        self.root = private / PRIVATE_STAGE_SEGMENT
        resolved = self.root.resolve(strict=False)
        if (self.root.is_symlink() or resolved != self.root
                or resolved.is_relative_to(root) or root.is_relative_to(resolved)):
            raise StagingError("storage")
        self.db_path = self.root / "staging.sqlite3"
        if create:
            _private_directory(self.root)
        elif not self.root.is_dir():
            raise StagingError("not_found")
        if self.db_path.is_symlink() or (self.db_path.exists() and not self.db_path.is_file()):
            raise StagingError("storage")
        if create:
            self._init_schema()
            if os.name == "posix":
                self.db_path.chmod(0o600)
        elif not self.db_path.is_file():
            raise StagingError("not_found")

    def _init_schema(self):
        with self._tx() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS staging (
                id TEXT PRIMARY KEY, account TEXT NOT NULL, owner TEXT NOT NULL,
                purpose TEXT NOT NULL, binding TEXT NOT NULL, sha TEXT NOT NULL,
                total INTEGER NOT NULL CHECK(total > 0),
                chunk INTEGER NOT NULL CHECK(chunk BETWEEN 1 AND 8388608),
                offset INTEGER NOT NULL CHECK(offset BETWEEN 0 AND total),
                copies INTEGER NOT NULL CHECK(copies >= 0),
                updated INTEGER NOT NULL)""")

    @contextmanager
    def _tx(self):
        db = sqlite3.connect(self.db_path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @contextmanager
    def _read_tx(self):
        # GET never creates a directory, ledger, journal or stripe lock.
        db = sqlite3.connect(self.db_path.as_uri() + "?mode=ro", uri=True, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            yield db
        finally:
            db.close()

    @staticmethod
    def _now():
        return int(time.time())

    @contextmanager
    def _stripe(self, upload_id):
        if not isinstance(upload_id, str) or not _ID.fullmatch(upload_id):
            raise StagingError("not_found")
        path = self.root / f".stripe-{int(upload_id[:2], 16) % MAX_ACTIVE:02d}.lock"
        if path.is_symlink():
            raise StagingError("storage")
        with exclusive_file_lock(path, blocking=False) as acquired:
            if not acquired:
                raise StagingError("busy")
            yield

    def _path(self, upload_id):
        if not isinstance(upload_id, str) or not _ID.fullmatch(upload_id):
            raise StagingError("not_found")
        return self.root / (upload_id + ".part")

    @contextmanager
    def _file(self, upload_id, writable=False):
        path = self._path(upload_id)
        if path.is_symlink() or not path.is_file():
            raise StagingError("storage")
        fd = os.open(path, (os.O_RDWR if writable else os.O_RDONLY)
                     | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
        with os.fdopen(fd, "r+b" if writable else "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise StagingError("storage")
            yield handle

    def _create_file(self, upload_id):
        fd = os.open(self._path(upload_id), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)

    def _unlink_file(self, upload_id):
        path = self._path(upload_id)
        if path.is_symlink():
            raise StagingError("storage")
        path.unlink(missing_ok=True)

    def _publish_path(self, upload_id):
        self._path(upload_id)
        return self.root / (".publish-" + upload_id + ".tmp")

    def _unlink_publish(self, upload_id):
        path = self._publish_path(upload_id)
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise StagingError("storage")
        path.unlink(missing_ok=True)

    def _free_space(self):
        return shutil.disk_usage(self.root).free

    def _row(self, db, upload_id, account, owner, purpose, binding):
        row = db.execute("SELECT * FROM staging WHERE id=?", (upload_id,)).fetchone()
        if (row is None or row["updated"] <= self._now() - TTL
                or not hmac.compare_digest(row["account"], _digest(account))
                or not hmac.compare_digest(row["owner"], _digest(owner))
                or row["purpose"] != purpose
                or not hmac.compare_digest(row["binding"], _digest(binding))):
            raise StagingError("not_found")
        return row

    def _precheck(self, upload_id, account, owner, purpose, binding):
        self._path(upload_id)
        with self._read_tx() as db:
            self._row(db, upload_id, account, owner, purpose, binding)

    @staticmethod
    def _require_upload_open(db, row):
        if row["purpose"] in {"document-file", "folder-file"} and db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_finalize'"
        ).fetchone() is not None and db.execute(
            "SELECT 1 FROM document_finalize WHERE id=?", (row["id"],)
        ).fetchone() is not None:
            raise StagingError("committing")

    @staticmethod
    def _public(row):
        return {"upload_id": row["id"], "offset": row["offset"], "total_bytes": row["total"],
                "chunk_bytes": row["chunk"], "state": "ready" if row["offset"] == row["total"] else "open"}

    def _check_space(self, db, additional=0, *, free_override=None):
        # Python integer arithmetic avoids SQLite INTEGER SUM overflow.
        reserved = sum((1 + row["copies"]) * row["total"] - row["offset"]
                       for row in db.execute("SELECT copies,total,offset FROM staging"))
        available = self._free_space()
        if free_override is not None:
            available = min(available, free_override)
        if reserved + additional > max(0, available - RESERVE):
            raise StagingError("space")

    def start(self, account, owner, purpose, binding, total, sha256, *, chunk_bytes=MAX_CHUNK):
        _digest(account); _digest(owner); _digest(binding); _digest(sha256)
        _size(total); _size(chunk_bytes, 1, MAX_CHUNK)
        if not isinstance(purpose, str) or purpose not in PURPOSE_COPIES:
            raise StagingError("invalid")
        self.expire()
        upload_id, copies = uuid.uuid4().hex, PURPOSE_COPIES[purpose]
        created = False
        try:
            with self._tx() as db:
                if (db.execute("SELECT COUNT(*) FROM staging").fetchone()[0] >= MAX_ACTIVE
                        or db.execute("SELECT COUNT(*) FROM staging WHERE account=?", (account,)).fetchone()[0] >= MAX_ACCOUNT):
                    raise StagingError("busy")
                self._check_space(db, (copies + 1) * total)
                self._create_file(upload_id)
                created = True
                db.execute("INSERT INTO staging VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                           (upload_id, account, owner, purpose, binding, sha256, total, chunk_bytes, 0, copies, self._now()))
                result = self._public(self._row(db, upload_id, account, owner, purpose, binding))
            return result
        except BaseException:
            if created:
                self._unlink_file(upload_id)
            raise

    def status(self, upload_id, account, owner, purpose, binding):
        self._path(upload_id)
        with self._read_tx() as db:
            row = self._row(db, upload_id, account, owner, purpose, binding)
            # A concurrent append can only grow the file beyond the committed
            # offset; a concurrent cancel may make this snapshot unavailable.
            with self._file(upload_id) as handle:
                if os.fstat(handle.fileno()).st_size < row["offset"]:
                    raise StagingError("integrity")
            return self._public(row)

    def put(self, upload_id, account, owner, purpose, binding, offset, length, sha256, source):
        _digest(sha256)
        self._precheck(upload_id, account, owner, purpose, binding)
        if not _READ_SLOTS.acquire(blocking=False):
            raise StagingError("busy")
        try:
            with self._stripe(upload_id):
                with self._tx() as db:
                    row = self._row(db, upload_id, account, owner, purpose, binding)
                    self._require_upload_open(db, row)
                    _check_range(row, offset, length)
                payload = _read_chunk(source, length, sha256)
                with self._tx() as db:
                    row = self._row(db, upload_id, account, owner, purpose, binding)
                    self._require_upload_open(db, row)
                    duplicate = _check_range(row, offset, length)
                    if not duplicate:
                        self._check_space(db)
                    with self._file(upload_id, writable=True) as handle:
                        next_offset = _commit_chunk(handle, row["offset"], offset, payload, sha256, duplicate)
                    db.execute("UPDATE staging SET offset=?,updated=? WHERE id=?",
                               (next_offset, self._now(), upload_id))
                    return self._public(self._row(db, upload_id, account, owner, purpose, binding))
        finally:
            _READ_SLOTS.release()

    @contextmanager
    def open_verified(self, upload_id, account, owner, purpose, binding):
        self._precheck(upload_id, account, owner, purpose, binding)
        with self._stripe(upload_id):
            with self._tx() as db:
                row = self._row(db, upload_id, account, owner, purpose, binding)
                if row["offset"] != row["total"]:
                    raise StagingError("incomplete")
                self._check_space(db)
            with self._file(upload_id) as handle:
                _verify_full(handle, row)
                yield handle
        # The authorized caller removes only after a successful operation.
        # Durable document finalization must be idempotent by upload_id.

    def cancel(self, upload_id, account, owner, purpose, binding):
        self._precheck(upload_id, account, owner, purpose, binding)
        with self._stripe(upload_id), self._tx() as db:
            self._row(db, upload_id, account, owner, purpose, binding)
            self._remove(db, upload_id)

    def _remove(self, db, upload_id):
        # Caller holds the upload stripe; active private publication cannot
        # be cleaned up while the V1 adapter writes its verified copy.
        self._unlink_publish(upload_id)
        self._unlink_file(upload_id)
        db.execute("DELETE FROM staging WHERE id=?", (upload_id,))

    def expire(self):
        cutoff = self._now() - TTL
        with self._tx() as db:
            expired = [row["id"] for row in db.execute(
                "SELECT id FROM staging WHERE updated<=? ORDER BY updated LIMIT ?", (cutoff, MAX_ACTIVE))]
        for upload_id in expired:
            try:
                with self._stripe(upload_id), self._tx() as db:
                    row = db.execute("SELECT updated FROM staging WHERE id=?", (upload_id,)).fetchone()
                    if row is not None and row["updated"] <= cutoff:
                        self._remove(db, upload_id)
            except StagingError as exc:
                if exc.code != "busy":
                    raise
        # A crash during initialization can leave an orphan before DB commit.
        # Transaction serializes this sweep with any new file creation.
        self._cleanup_orphans(cutoff)
        self._expire_document_receipts()

    def _expire_document_receipts(self):
        # Receipts outlive staged bytes; never touch a managed user document.
        cutoff = self._now() - 7 * TTL
        with self._tx() as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_finalize'").fetchone() is None:
                return
            expired = [row["id"] for row in db.execute(
                "SELECT id FROM document_finalize WHERE updated<=? ORDER BY updated LIMIT ?", (cutoff, MAX_ACTIVE))]
        for upload_id in expired:
            try:
                with self._stripe(upload_id), self._tx() as db:
                    row = db.execute("SELECT updated FROM document_finalize WHERE id=?", (upload_id,)).fetchone()
                    if row is not None and row["updated"] <= cutoff:
                        # Never leave an old staged payload reusable after the
                        # deduplication tombstone expires.
                        self._remove(db, upload_id)
                        db.execute("DELETE FROM document_finalize WHERE id=?", (upload_id,))
            except StagingError as exc:
                if exc.code != "busy":
                    raise

    def _cleanup_orphans(self, cutoff):
        with self._tx() as db, os.scandir(self.root) as entries:
            for index, entry in enumerate(entries):
                if index >= ORPHAN_SWEEP_LIMIT:
                    break
                path = Path(entry.path)
                publish = re.fullmatch(r"\.publish-([0-9a-f]{32})\.tmp", path.name)
                upload_id = publish.group(1) if publish else path.stem
                if ((not publish and not path.name.endswith(".part")) or not _ID.fullmatch(upload_id)
                        or entry.is_symlink() or not entry.is_file(follow_symlinks=False)):
                    continue
                if (entry.stat(follow_symlinks=False).st_mtime > cutoff
                        or db.execute("SELECT 1 FROM staging WHERE id=?", (upload_id,)).fetchone() is not None):
                    continue
                try:
                    # Even an orphan publish temp is protected by the same
                    # nonblocking stripe; never remove a live finalizer copy.
                    with self._stripe(upload_id):
                        if publish:
                            self._unlink_publish(upload_id)
                        else:
                            self._unlink_file(upload_id)
                except StagingError as exc:
                    if exc.code != "busy":
                        raise


def start_staging_maintenance(document_root, private_root):
    """Prune at service startup and periodically; never initialize staging."""
    stop = Event()

    def maintain():
        while not stop.is_set():
            try:
                ChunkStaging(document_root, private_root).expire()
            except StagingError as exc:
                if exc.code != "not_found":
                    _LOG.warning("Upload staging cleanup failed (%s); will retry", exc.code)
            except (OSError, sqlite3.Error) as exc:
                _LOG.warning("Upload staging cleanup failed (%s); will retry", type(exc).__name__)
            stop.wait(PRUNE_INTERVAL)

    Thread(target=maintain, name="upload-staging-cleanup", daemon=True).start()
    return stop
