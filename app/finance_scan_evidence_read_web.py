"""Read confirmed statement evidence from the existing canonical booking.

Local V1, bounded verified single-page originals only. No OCR, new booking,
assignment allocation, source modification or automatic matching.
"""
from dataclasses import dataclass
from pathlib import Path
from threading import BoundedSemaphore
from time import monotonic
import tempfile
import sqlite3

from flask import current_app, g, make_response, render_template, send_file
from werkzeug.exceptions import NotFound

from .auth import login_required
from .documents_routes_transfer import _transfer_document
from .finance_booking_view import booking_origins
from .finance_scan_evidence_links import EvidenceLink, ScanEvidenceLinks, _hash
from .finance_scan_sample import SCAN_SAMPLE_LIMIT_BYTES
from .finance_store import FinanceStore
from .finance_web_response import finance_session_is_current, private_finance_response
from .private_read_aloud import ReadAloudError
from .reader_speech_text import copy_verified_reader_source
from .v2.adapters.document_store import DocumentStoreStorageAdapter
from .v2.cutover import load_cutover_state
from .v2.storage_runtime import storage_for

_SLOT = BoundedSemaphore(1)


class _Discard:
    def write(self, data):
        return len(data)


@dataclass(frozen=True)
class _VisibleEvidence:
    link: EvidenceLink
    filename: str
    size: int


def _identity(*, documents=False):
    if not finance_session_is_current(documents=documents):
        raise PermissionError("evidence unavailable")
    return f"user:{int(g.user['id'])}", str(g.user["username"])


def _store():
    return FinanceStore(current_app.config["DOCUMENT_ROOT"])


def _neutral(status=404):
    text = "Evidence unavailable." if g.language == "en" else "Beleg nicht verfügbar."
    return private_finance_response(make_response(text, status))


def _base(store, transaction_id):
    owner, actor = _identity()
    snapshot = ScanEvidenceLinks(store).read_booking(owner, actor, transaction_id)
    if snapshot is None:
        raise PermissionError("booking unavailable")
    transaction = store.bank_transaction(transaction_id, actor)
    if _hash(transaction) != snapshot.transaction_digest:
        raise PermissionError("booking changed")
    origin = booking_origins(store, actor, transaction["account_id"], (transaction,)).get(transaction_id)
    return owner, actor, snapshot, transaction, origin


def _checked_source(store, owner, actor, link, expected, target, maximum, deadline):
    """Verify source and authorization immediately before any metadata/byte handoff."""
    root = Path(current_app.config["DOCUMENT_ROOT"])
    if (_identity(documents=True) != (owner, actor) or load_cutover_state(root).mode != "v1"
            or monotonic() >= deadline):
        raise PermissionError("evidence unavailable")
    document, stored = _transfer_document(link.source.document_id)
    if (str(document.get("sha256", "")) != link.source.revision_sha256
            or stored.version != link.source.revision_sha256 or stored.size > maximum
            or Path(str(document.get("last_path", ""))).suffix.casefold() != ".pdf"):
        raise PermissionError("evidence unavailable")
    storage = storage_for(root, actor)
    if type(storage) is not DocumentStoreStorageAdapter:
        raise PermissionError("evidence unavailable")
    copy_verified_reader_source(storage, document, target, maximum, deadline=deadline)
    latest_doc, latest = _transfer_document(link.source.document_id)
    current = ScanEvidenceLinks(store).read_booking(owner, actor, link.transaction_id, evidence_id=link.evidence_id)
    if (latest != stored or latest_doc.get("sha256") != link.source.revision_sha256
            or latest_doc.get("last_path") != document.get("last_path") or current is None
            or current.links != (link,) or current.account_digest != expected.account_digest
            or current.transaction_digest != expected.transaction_digest
            or _identity(documents=True) != (owner, actor) or load_cutover_state(root).mode != "v1"
            or monotonic() >= deadline):
        raise PermissionError("evidence unavailable")
    return _VisibleEvidence(link, Path(str(document["last_path"])).name, stored.size)


_DENIED = (PermissionError, NotFound, ReadAloudError, OSError, ValueError, KeyError, TypeError, RuntimeError, sqlite3.Error)


def _visible(store, owner, actor, snapshot):
    visible = []
    unavailable = snapshot.unavailable
    maximum = SCAN_SAMPLE_LIMIT_BYTES
    deadline = monotonic() + 3.0
    for link in snapshot.links:
        try:
            item = _checked_source(store, owner, actor, link, snapshot, _Discard(), maximum, deadline)
            visible.append(item)
            maximum -= item.size
        except _DENIED:
            unavailable = True
    return tuple(visible), unavailable


@login_required
def scan_evidence_sources(transaction_id):
    if not _SLOT.acquire(blocking=False):
        return _neutral(503)
    try:
        store = _store()
        owner, actor, snapshot, transaction, origin = _base(store, transaction_id)
        visible, unavailable = _visible(store, owner, actor, snapshot)

        def render(items, denied):
            return private_finance_response(make_response(render_template(
                "finance/scan_evidence_sources.html", transaction=transaction, origin=origin,
                evidence=items, unavailable=denied, more=snapshot.more)))

        response = render(visible, unavailable)
        # Do not send already-rendered document details after a source or
        # booking/account/auth change. No persisted metadata is trusted alone.
        current_owner, current_actor, current_snapshot, current_tx, current_origin = _base(store, transaction_id)
        if (current_owner, current_actor, current_tx, current_origin) != (owner, actor, transaction, origin):
            return _neutral(404)
        if current_snapshot != snapshot:
            return _neutral(404)
        fresh_visible, fresh_unavailable = _visible(store, owner, actor, snapshot)
        if fresh_visible != visible or fresh_unavailable != unavailable:
            return _neutral(404)
        # Recheck the canonical booking snapshot even when no source was visible.
        if (_base(store, transaction_id) != (owner, actor, snapshot, transaction, origin)
                or _identity(documents=bool(visible)) != (owner, actor)):
            return _neutral(404)
        return response
    except _DENIED:
        return _neutral(404)
    finally:
        _SLOT.release()


@login_required
def scan_evidence_original(transaction_id, evidence_id):
    if not _SLOT.acquire(blocking=False):
        return _neutral(503)
    spool = None
    transferred = False

    def release():
        nonlocal transferred
        if transferred:
            transferred = False
            if spool is not None:
                spool.close()
            _SLOT.release()

    try:
        store = _store()
        owner, actor = _identity(documents=True)
        snapshot = ScanEvidenceLinks(store).read_booking(owner, actor, transaction_id, evidence_id=evidence_id)
        if snapshot is None or len(snapshot.links) != 1 or snapshot.unavailable:
            return _neutral(404)
        spool = tempfile.SpooledTemporaryFile(max_size=1024 * 1024, mode="w+b")
        item = _checked_source(store, owner, actor, snapshot.links[0], snapshot, spool,
                               SCAN_SAMPLE_LIMIT_BYTES, monotonic() + 3.0)
        spool.seek(0)
        response = private_finance_response(send_file(spool, mimetype="application/pdf", as_attachment=True,
                                                        download_name="statement-evidence.pdf", conditional=False,
                                                        etag=False, max_age=0))
        response.content_length = item.size
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.direct_passthrough = False
        # The response is still private/provisional. Recheck exact current
        # authorization and revision at handoff; the spool cannot switch to
        # a later file even if the source changes after this boundary.
        if _checked_source(store, owner, actor, item.link, snapshot, _Discard(),
                           SCAN_SAMPLE_LIMIT_BYTES, monotonic() + 3.0) != item:
            return _neutral(404)
        transferred = True
        response.call_on_close(release)
        return response
    except _DENIED:
        return _neutral(404)
    finally:
        if not transferred:
            if spool is not None:
                spool.close()
            _SLOT.release()


def register_scan_evidence_read(bp):
    bp.add_url_rule("/transactions/<transaction_id>/sources", view_func=scan_evidence_sources, methods=("GET",))
    bp.add_url_rule("/transactions/<transaction_id>/sources/<evidence_id>/original", view_func=scan_evidence_original, methods=("GET",))
