"""Read-only explicit review of one physical statement row against an existing booking.

Explicit confirmation consumes the receipt and saves only a nonmonetary
association. Separate single-page originals and local V1 commit are supported.
"""
from pathlib import Path
import re
import sqlite3
from time import monotonic

from flask import current_app, g, make_response, render_template
from werkzeug.exceptions import NotFound

from .finance_scan_batch_archived import MAX_ARCHIVE_PREVIEW_PAGES, preview_archived_batch
from .finance_scan_batch_web import _load_sources
from .finance_scan_evidence_links import (
    MAX_BOOKINGS_PER_DAY, ScanEvidenceLinks, candidate_set_digest, matching_day_candidates, reviewed_scan_row,
)
from .finance_scan_profiles import FolderScanProfiles
from .finance_scan_review_batch import batch_review_digest, verify_single_originals
from .finance_scan_review_receipts import (
    ReviewBatch, ScanReviewReceipts, _digest, review_request_identity, review_target,
)
from .finance_scan_sample import SCAN_SAMPLE_LIMIT_BYTES, SCAN_SAMPLE_SLOT
from .private_read_aloud import ReadAloudError
from .reader_speech_text import copy_verified_reader_source
from .v2.cutover import load_cutover_state
from .v2.storage_runtime import storage_for

_RECEIPTS = ScanReviewReceipts()
_ROW = re.compile(r"[0-9]{1,2}", re.ASCII)
_PAGE_ROW = re.compile(r"[0-3]:[0-9]{1,2}", re.ASCII)


def _batch_allows_row(batch, row):
    if batch is None or batch.language != g.language:
        return False
    if batch.snapshot_digest:
        return (2 <= len(batch.sources) <= MAX_ARCHIVE_PREVIEW_PAGES
                and row.source in batch.sources and bool(batch.candidates_digest)
                and len({source.document_id for source in batch.sources}) == len(batch.sources)
                and all(source.physical_page == 1 for source in batch.sources))
    return batch.sources == (row.source,)


def _current_target(store, maximum, expected, index=None):
    """Re-extract complete authorized source under the caller's existing scan slot."""
    identity = review_request_identity()
    root = Path(current_app.config["DOCUMENT_ROOT"])
    batch = expected.batch
    row = expected.selection.row
    if not _batch_allows_row(batch, row):
        return None
    profiles = FolderScanProfiles(root)
    revision = profiles.read(identity.owner_key, expected.profile_id, expected.profile_id)
    if revision is None or revision.version != row.profile_version or revision.digest != row.profile_digest:
        return None
    key = (row.account_id, batch.statement, batch.month, row.currency)
    pages, signatures, _ = _load_sources(batch.sources, key, maximum)
    storage = storage_for(root, identity.actor)
    verify_single_originals(storage, pages)
    layout = revision.layout["statement"]
    result = preview_archived_batch(storage, pages, columns=layout["columns"], booking_band=layout["booking_band"],
                                    folio_region=layout["folio"], opening_region=layout.get("opening"),
                                    closing_region=layout.get("closing"), language=batch.language)
    if batch.snapshot_digest and batch_review_digest(result, batch.sources, revision, batch.language) != batch.snapshot_digest:
        return None
    if index is None:
        matching_pages = [page for page in result.pages if page.source == row.source]
        if len(matching_pages) != 1:
            return None
        matches = [i for i, draft in enumerate(matching_pages[0].rows)
                   if tuple(item.row_number for item in draft.evidence) == row.row_numbers]
        if len(matches) != 1 or matches[0] >= 60:
            return None
        index = matches[0]
    current_row = reviewed_scan_row(result, row.source, index, profile_version=revision.version,
                                   profile_digest=revision.digest)
    _, final_signatures, _ = _load_sources(batch.sources, key, maximum)
    if (final_signatures != signatures
            or profiles.read(identity.owner_key, expected.profile_id, expected.profile_id) != revision
            or review_request_identity() != identity):
        return None
    return identity, review_target(store, identity, expected.profile_id, current_row,
                                  expected.selection.transaction_id, batch=batch)


def _neutral_release(private_response, status, *, saved=False):
    if saved:
        text = ("A link was saved, but its source is no longer available for display. Review the current source before trying again."
                if g.language == "en" else "Eine Zuordnung wurde gespeichert, ihre Quelle ist aber nicht mehr anzeigbar. Prüfe vor einem erneuten Versuch die aktuelle Quelle.")
    else:
        text = "Selection unavailable. Open the preview again." if g.language == "en" else "Auswahl nicht verfügbar. Öffne die Vorschau erneut."
    return private_response(make_response(text, status))


def _candidates(store, identity, row):
    items = store.bank_transactions(row.account_id, identity.actor, booking_from=row.booking_date,
                                    booking_to=row.booking_date, limit=MAX_BOOKINGS_PER_DAY + 1)
    return matching_day_candidates(items, row)


def _selection_digest(row, batch_snapshot):
    if not batch_snapshot:
        return f"{row.page_digest}:{row.row_digest}"
    # Identical recognized rows on different printed pages can have identical
    # legacy row/page digests. Bind the actual selected physical original too.
    return _digest((batch_snapshot, row.source.document_id, row.source.revision_sha256,
                    row.source.physical_page, row.page_digest, row.row_digest))


def compare_review(store, maximum, private_response, sources, key, target, revision, result, labels, form, action, account):
    """Already authorized batch; no write, no automatic match, no external access."""
    multi = len(sources) > 1
    snapshot = ""
    page_index, index = 0, 0
    def show(status=200, *, row=None, candidates=(), selected=None, token="", error="", mode=None):
        names = ("account_id", "statement", "month", "profile", "confirmed",
                 *(f"{kind}_{i}" for i in range(MAX_ARCHIVE_PREVIEW_PAGES) for kind in ("source", "page")))
        retained = {name: form[name] for name in names if name in form}
        if multi and row:
            retained["review_batch_digest"] = snapshot
            if selected is None:
                retained["review_candidates_digest"] = candidate_set_digest(candidates)

        return private_response(make_response(render_template(
            "finance/scan_review.html", row=row, label=labels.get(row.source, "") if row else "",
            candidates=candidates, selected=selected, token=token, error=error,
            retained=retained, index=form.get("review_row", ""), account=account if row else None,
            selection_digest=_selection_digest(row, snapshot) if row else "",
            draft=result.pages[page_index].rows[index] if row else None,
            review_pages=result.pages if multi and row else (), review_labels=labels if multi and row else {},
            confirmation_available=bool(selected and mode == "v1"),
        ), status))

    try:
        identity = review_request_identity()
        index_raw = form["review_row"]
        if multi:
            if not _PAGE_ROW.fullmatch(index_raw):
                raise ValueError("unsupported selection")
            page_index, index = map(int, index_raw.split(":"))
            snapshot = batch_review_digest(result, sources, revision, g.language)
            if snapshot != form.get("review_batch_digest"):
                return show(409, error="changed")
            if page_index >= len(result.pages) or index >= 60:
                raise ValueError("unsupported selection")
            selected_source = result.pages[page_index].source
        else:
            if (len(sources) != 1 or sources[0].physical_page != 1 or len(result.pages) != 1
                    or not _ROW.fullmatch(index_raw) or int(index_raw) >= 60 or not form.get("source_0")):
                raise ValueError("unsupported selection")
            index = int(index_raw)
            selected_source = sources[0]
        row = reviewed_scan_row(result, selected_source, index, profile_version=revision.version,
                                profile_digest=revision.digest)
        pages, signatures, _ = _load_sources(sources, key, maximum)
        verify_single_originals(storage_for(Path(current_app.config["DOCUMENT_ROOT"]), identity.actor), pages)
        candidates = _candidates(store, identity, row)
        if candidates is None:
            return show(422, error="many")
        _, final_signatures, _ = _load_sources(sources, key, maximum)
        profiles = FolderScanProfiles(current_app.config["DOCUMENT_ROOT"])
        if (signatures != final_signatures or review_request_identity() != identity
                or profiles.read(identity.owner_key, target.folder_id, target.folder_id) != revision
                or next((item for item in store.accounts(identity.actor)
                         if item["account_id"] == row.account_id), None) != account):
            return show(409, error="changed")
        def release(response, *, token=None, expected=None, mode=None):
            released = False
            try:
                if review_request_identity() != identity:
                    raise PermissionError("review unavailable")
                pages, current_signatures, current_labels = _load_sources(sources, key, maximum)
                if current_signatures != signatures or current_labels != labels:
                    return _neutral_release(private_response, 409)
                verify_single_originals(storage_for(Path(current_app.config["DOCUMENT_ROOT"]), identity.actor), pages)
                _, current_signatures, current_labels = _load_sources(sources, key, maximum)
                if (current_signatures != signatures or current_labels != labels
                        or profiles.read(identity.owner_key, target.folder_id, target.folder_id) != revision
                        or target not in profiles.targets(identity.owner_key)
                        or _candidates(store, identity, row) != candidates
                        or next((item for item in store.accounts(identity.actor)
                                 if item["account_id"] == row.account_id), None) != account
                        or (expected is not None and review_target(store, identity, target.folder_id, row,
                            expected.selection.transaction_id, batch=expected.batch) != expected)
                        or (mode is not None and load_cutover_state(current_app.config["DOCUMENT_ROOT"]).mode != mode)):
                    return _neutral_release(private_response, 409)
                if review_request_identity() != identity:
                    raise PermissionError("review unavailable")
                released = True
                return response
            except (PermissionError, NotFound):
                return _neutral_release(private_response, 403)
            except (ValueError, KeyError, ReadAloudError, OSError, sqlite3.Error):
                return _neutral_release(private_response, 409)
            finally:
                if not released and token is not None:
                    _RECEIPTS.discard_unreleased(token, identity, expected)

        if action == "compare":
            return release(show(row=row, candidates=candidates))
        if (form["review_digest"] != _selection_digest(row, snapshot)
                or (multi and form.get("review_candidates_digest") != candidate_set_digest(candidates))):
            return show(409, error="changed")
        selected = next((tx for tx in candidates if tx["transaction_id"] == form["review_transaction"]), None)
        if selected is None:
            return show(404, error="unavailable")
        batch = ReviewBatch(tuple(sources), key[1], key[2], g.language, snapshot,
                            candidate_set_digest(candidates) if multi else "")
        expected = review_target(store, identity, target.folder_id, row, selected["transaction_id"], batch=batch)
        if _digest(selected) != expected.transaction_digest or _digest(account) != expected.account_digest:
            return show(409, error="changed")
        token = _RECEIPTS.issue(identity, expected,
                                current=lambda value: _current_target(store, maximum, value, index))
        mode = load_cutover_state(current_app.config["DOCUMENT_ROOT"]).mode
        try:
            response = show(row=row, selected=selected, token=token, mode=mode)
        except Exception:
            _RECEIPTS.discard_unreleased(token, identity, expected)
            raise
        return release(response, token=token, expected=expected, mode=mode)
    except (PermissionError, NotFound):
        return show(403, error="unavailable")
    except (ValueError, KeyError, ReadAloudError, OSError):
        return show(422, error="unavailable")


class _Discard:
    def write(self, data):
        return len(data)


def _current_source(identity, expected, maximum):
    """No PDF parsing or finance database access under the finance write lock.

    This commit stage is deliberately limited to local V1, never shadow or V2.
    Verify actual bytes through the existing bounded StoragePort and compare
    current ACL, stat, profile and auth again. The deadline is cooperative;
    it does not claim a hard OS-I/O or cross-store transaction guarantee.
    """
    deadline = monotonic() + 1.0
    root = Path(current_app.config["DOCUMENT_ROOT"])
    batch, row = expected.batch, expected.selection.row
    if (not _batch_allows_row(batch, row)
            or review_request_identity() != identity or load_cutover_state(root).mode != "v1"):
        return False
    profiles = FolderScanProfiles(root)
    current = profiles.read(identity.owner_key, expected.profile_id, expected.profile_id)
    if (current is None or current.version != row.profile_version or current.digest != row.profile_digest
            or not any(item.folder_id == expected.profile_id for item in profiles.targets(identity.owner_key))):
        return False
    key = (row.account_id, batch.statement, batch.month, row.currency)
    pages, signatures, _ = _load_sources(batch.sources, key, maximum)
    # The V1 adapter avoids a shadow comparison, potentially expensive extra
    # encrypted copies or side effects. Exact SHA is checked in the reader.
    storage = storage_for(root, identity.actor)
    from .v2.adapters.document_store import DocumentStoreStorageAdapter
    if type(storage) is not DocumentStoreStorageAdapter:
        return False
    for page in pages:
        copy_verified_reader_source(storage, page.document, _Discard(), min(maximum, SCAN_SAMPLE_LIMIT_BYTES),
                                    deadline=deadline)
    _, final_signatures, _ = _load_sources(batch.sources, key, maximum)
    return (signatures == final_signatures
            and profiles.read(identity.owner_key, expected.profile_id, expected.profile_id) == current
            and review_request_identity() == identity and load_cutover_state(root).mode == "v1"
            and monotonic() < deadline)


def confirm_review(store, maximum, private_response, form):
    """Consume only a valid owner/session-bound receipt, never submitted row data."""
    def show(status, *, error="", link=None):
        return private_response(make_response(render_template(
            "finance/scan_review.html", error=error, link=link, row=None), status))

    if (set(form) != {"source_action", "_csrf_token", "review_token", "confirm_link"}
            or any(len(form.getlist(key)) != 1 for key in form)
            or form["confirm_link"] != "1"):
        return show(400, error="confirmation")
    if not SCAN_SAMPLE_SLOT.acquire(blocking=False):
        return show(503, error="busy")
    try:
        identity = review_request_identity()
        if load_cutover_state(current_app.config["DOCUMENT_ROOT"]).mode != "v1":
            return show(422, error="storage")
        # Complete re-extraction (including PDF page count and OCR, if needed)
        # occurs before starting the financial write transaction.
        expected = _RECEIPTS.consume(form["review_token"], identity, confirmed=True,
                                     current=lambda value: _current_target(store, maximum, value))
        links = ScanEvidenceLinks(store)
        link = links.confirm(expected.selection, confirmed=True,
                             current=lambda selection: selection == expected.selection
                             and _current_source(identity, expected, maximum),
                             expected_digests=(expected.account_digest, expected.transaction_digest),
                             expected_candidates=expected.batch.candidates_digest if expected.batch.snapshot_digest else None,
                             batch_sources=expected.batch.sources if expected.batch.snapshot_digest else ())
        # Nothing about a stale source is returned if it changed after commit.
        # The receipt remains consumed and the saved link is never compensated.
        def saved_current():
            current_link = links.get(identity.owner_key, identity.actor, link.transaction_id, link.evidence_id,
                                     source_current=lambda owner, actor, source: (owner, actor, source)
                                     == (identity.owner_key, identity.actor, expected.selection.row.source)
                                     and _current_source(identity, expected, maximum))
            return (current_link == link and review_request_identity() == identity
                    and review_target(store, identity, expected.profile_id, expected.selection.row,
                                      link.transaction_id, batch=expected.batch) == expected
                    and review_request_identity() == identity)

        try:
            if not saved_current():
                return _neutral_release(private_response, 409, saved=True)
            response = show(200, link=link)
            if not saved_current():
                return _neutral_release(private_response, 409, saved=True)
            return response
        except (PermissionError, NotFound, ValueError, KeyError, ReadAloudError, OSError, sqlite3.Error):
            return _neutral_release(private_response, 409, saved=True)
    except (PermissionError, NotFound):
        return show(403, error="confirmation_unavailable")
    except sqlite3.OperationalError:
        return show(503, error="busy")
    except (ValueError, KeyError, ReadAloudError, OSError):
        return show(409, error="link_conflict")
    finally:
        SCAN_SAMPLE_SLOT.release()
