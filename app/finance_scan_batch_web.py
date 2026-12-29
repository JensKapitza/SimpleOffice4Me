"""Private on-demand preview of explicitly selected saved statement pages."""
from pathlib import Path
import re
import sqlite3

from flask import abort, current_app, g, make_response, render_template, request
from werkzeug.exceptions import NotFound

from .access_control import has_feature
from .db import get_db
from .document_store import DocumentStore
from .document_transfer_access import transferable
from .documents_routes_transfer import _transfer_document
from .finance_scan_archived_source import ScanSource
from .finance_scan_archived_web import _profile_options
from .finance_scan_batch_archived import MAX_ARCHIVE_PREVIEW_PAGES, AuthorizedScanPage, preview_archived_batch
from .finance_scan_profiles import FolderScanProfiles
from .finance_scan_sample import SCAN_SAMPLE_LIMIT_BYTES, SCAN_SAMPLE_SLOT
from .private_read_aloud import ReadAloudError
from .v2.storage_runtime import storage_for
from .virtual_filesystem import VirtualFileSystem

_FIELDS = {f"{kind}_{i}" for i in range(MAX_ARCHIVE_PREVIEW_PAGES) for kind in ("source", "page")}
_REQUIRED = {"account_id", "statement", "month", "profile", "confirmed", "_csrf_token"}
_QUERY_FIELDS = {"source_query", "source_action"}
_REVIEW_FIELDS = {"review_row", "review_digest", "review_transaction"}
_MULTI_REVIEW_FIELDS = {"review_batch_digest", "review_candidates_digest"}
_MONTH = re.compile(r"[0-9]{4}-(?:0[1-9]|1[0-2])", re.ASCII)


def _check_features(actor):
    if (actor is None or actor["username"] != g.user["username"]
            or actor["is_disabled"] or not has_feature(actor, "documents") or not has_feature(actor, "contacts")):
        abort(403)


def _source_option(document):
    path = str(document.get("last_path", ""))
    if Path(path).suffix.casefold() != ".pdf":
        raise ValueError("not a PDF")
    source = ScanSource(str(document.get("document_id", "")), str(document.get("sha256", "")), 1)
    return f"{source.document_id}:{source.revision_sha256}", path


def _catalog(root, query=""):
    documents = DocumentStore(root)
    vfs = VirtualFileSystem.from_store(root)
    actor = str(g.user["username"])

    def readable_pdf(candidate):
        try:
            _, label = _source_option(candidate)
        except ValueError:
            return False
        return transferable(candidate) and vfs.allows(actor, label, "read")

    if query:
        page = documents.pdf_path_matches(query, eligible=readable_pdf)
        return dict(_source_option(candidate) for candidate in page["documents"]), page["has_next"]
    page = documents.document_page(page_size=80)
    options = {}
    for candidate in page["documents"]:
        try:
            token, label = _source_option(candidate)
        except ValueError:
            continue
        if readable_pdf(candidate):
            options[token] = label
    return options, False


def _preselected_document(document_id):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", document_id, re.ASCII):
        abort(404)
    document, _stored = _transfer_document(document_id)
    try:
        return _source_option(document)
    except ValueError:
        abort(404)


def _selected_sources(form):
    if (not _REQUIRED <= set(form) <= _REQUIRED | _FIELDS | _QUERY_FIELDS
            or any(len(form.getlist(key)) != 1 for key in form)):
        raise ValueError("invalid review form")
    result = []
    for i in range(MAX_ARCHIVE_PREVIEW_PAGES):
        token = form.get(f"source_{i}", "")
        if not token:
            continue
        identifier, digest = token.split(":", 1)
        page = form.get(f"page_{i}", "")
        if not re.fullmatch(r"[1-9][0-9]{0,2}", page, re.ASCII):
            raise ValueError("invalid physical page")
        result.append(ScanSource(identifier, digest, int(page)))
    if not result or len(set(result)) != len(result):
        raise ValueError("empty or duplicate review")
    return result


def _load_sources(sources, key, maximum):
    pages, signatures, paths = [], [], {}
    total = 0
    for source in sources:
        document, stored = _transfer_document(source.document_id)
        path = str(document.get("last_path", ""))
        if document.get("document_id") != source.document_id or Path(path).suffix.casefold() != ".pdf":
            abort(404)
        if document.get("sha256") != source.revision_sha256:
            raise ReadAloudError("document_changed", 409)
        total += stored.size
        if total > min(maximum, SCAN_SAMPLE_LIMIT_BYTES):
            raise ReadAloudError("input_too_large", 413)
        pages.append(AuthorizedScanPage(document, source, key))
        signatures.append((stored, source.revision_sha256))
        paths[source] = path
    by_name = {}
    for source, path in paths.items():
        by_name.setdefault(Path(path).name.casefold(), set()).add(source.document_id)
    labels = {source: path if len(by_name[Path(path).name.casefold()]) > 1 else Path(path).name
              for source, path in paths.items()}
    return pages, signatures, labels


def _release_multi_preview(store, maximum, private_response, root, profile_store, target, revision,
                           sources, key, account, signatures, labels, render):
    """New complete-batch review action must not survive stale response authority."""
    from .finance_scan_review_batch import verify_single_originals
    from .finance_scan_review_receipts import review_request_identity
    from .finance_scan_review_web import _neutral_release

    try:
        identity = review_request_identity()
        response = render()
        if review_request_identity() != identity:
            raise PermissionError("review unavailable")
        pages, current_signatures, current_labels = _load_sources(sources, key, maximum)
        if current_signatures != signatures or current_labels != labels:
            return _neutral_release(private_response, 409)
        verify_single_originals(storage_for(root, identity.actor), pages)
        _, current_signatures, current_labels = _load_sources(sources, key, maximum)
        if (current_signatures != signatures or current_labels != labels
                or profile_store.read(identity.owner_key, target.folder_id, target.folder_id) != revision
                or target not in profile_store.targets(identity.owner_key)
                or next((item for item in store.accounts(identity.actor)
                         if item["account_id"] == key[0]), None) != account):
            return _neutral_release(private_response, 409)
        if review_request_identity() != identity:
            raise PermissionError("review unavailable")
        return response
    except (PermissionError, NotFound):
        return _neutral_release(private_response, 403)
    except (ValueError, KeyError, ReadAloudError, OSError, sqlite3.Error):
        return _neutral_release(private_response, 409)


def preview_statement_batch(store, maximum, private_response):
    _check_features(g.user)
    root = Path(current_app.config["DOCUMENT_ROOT"])
    username = str(g.user["username"])
    owner = f"user:{int(g.user['id'])}"
    profile_store = FolderScanProfiles(root)

    def options():
        profiles = [choice for choice in _profile_options(profile_store, owner) if choice[2].layout["version"] == 2]
        accounts = [account for account in store.accounts(username) if account.get("kind") == "bank"]
        return profiles, accounts

    def show(*, status=200, error="", result=None, labels=None, pinned=None, query="", searched=False, review_batch=""):
        profiles, accounts = options()
        documents, more = _catalog(root, query)
        matching = len(documents)
        values = request.form if request.method == "POST" and status != 400 else {}
        if pinned:
            token, label = pinned
            documents = {token: label, **documents}
            values = {"source_0": token}
        if request.method == "POST" and status != 400:
            for i in range(MAX_ARCHIVE_PREVIEW_PAGES):
                token = values.get(f"source_{i}", "")
                if not token or token in documents or ":" not in token:
                    continue
                try:
                    current_token, label = _preselected_document(token.split(":", 1)[0])
                except NotFound:
                    continue
                if current_token == token:
                    documents[token] = label
        return private_response(make_response(render_template(
            "finance/scan_batch.html", profiles=profiles, accounts=accounts, documents=documents.items(),
            maximum_pages=MAX_ARCHIVE_PREVIEW_PAGES, error=error, has_documents=bool(documents),
            result=result, labels=labels or {}, values=values,
            review_available=bool(review_batch or (result and len(result.pages) == 1 and result.scan.page_status == "complete"
                                  and result.pages[0].source.physical_page == 1 and values.get("source_0"))),
            review_batch=review_batch,
            source_query=query, source_searched=searched, source_matching=matching, source_more=more,
        ), status))

    if request.method == "GET":
        pins = request.args.getlist("document")
        if len(pins) > 1:
            return show(status=400, error="invalid")
        try:
            return show(pinned=_preselected_document(pins[0]) if pins else None)
        except NotFound:
            return show(status=404, error="unavailable")
    if (request.content_length is None or request.content_length > 8192
            or request.mimetype != "application/x-www-form-urlencoded"):
        return show(status=400, error="invalid")
    form = request.form
    if form.get("source_action") == "confirm_link":
        from .finance_scan_review_web import confirm_review
        return confirm_review(store, maximum, private_response, form)
    query = form.get("source_query", "").strip()
    action = form.get("source_action", "")
    if (len(query) > 100 or any(ord(char) < 32 for char in query)
            or action not in {"", "find", "compare", "review"}):
        return show(status=400, error="invalid")
    if action == "find":
        if (not set(form) <= _REQUIRED | _FIELDS | _QUERY_FIELDS
                or any(len(form.getlist(key)) != 1 for key in form)):
            return show(status=400, error="invalid")
        return show(query=query, searched=bool(query))
    try:
        if action in {"compare", "review"}:
            required = {"review_row"} if action == "compare" else _REVIEW_FIELDS
            supplied = set(form) & (_REVIEW_FIELDS | _MULTI_REVIEW_FIELDS)
            if (not required <= supplied or any(len(form.getlist(key)) != 1 for key in form)):
                raise ValueError("invalid review selection")
            batch_fields = form.copy()
            for field in _REVIEW_FIELDS | _MULTI_REVIEW_FIELDS:
                batch_fields.pop(field, None)
            sources = _selected_sources(batch_fields)
            if len(sources) > 1:
                required = required | ({"review_batch_digest"} if action == "compare" else _MULTI_REVIEW_FIELDS)
            if supplied != required:
                raise ValueError("invalid review selection")
        else:
            sources = _selected_sources(form)
        statement, month = form["statement"].strip(), form["month"]
        if not 1 <= len(statement) <= 64 or not _MONTH.fullmatch(month) or form["confirmed"] != "1":
            raise ValueError("missing statement confirmation")
    except ValueError:
        return show(status=400, error="invalid")

    profiles, accounts = options()
    profile = next((choice for choice in profiles if choice[0] == form["profile"]), None)
    account = next((row for row in accounts if row["account_id"] == form["account_id"]), None)
    if account is None:
        return show(status=404, error="unavailable")
    if profile is None:
        return show(status=409, error="changed")
    _, target, revision = profile
    key = (account["account_id"], statement, month, account["currency"])
    layout = revision.layout["statement"]
    if not SCAN_SAMPLE_SLOT.acquire(blocking=False):
        return show(status=503, error="busy")
    try:
        pages, signatures, _ = _load_sources(sources, key, maximum)
        result = preview_archived_batch(
            storage_for(root, username), pages, columns=layout["columns"], booking_band=layout["booking_band"],
            folio_region=layout["folio"], opening_region=layout.get("opening"), closing_region=layout.get("closing"),
            language=g.language,
        )
        review_batch = ""
        if action not in {"compare", "review"} and len(sources) > 1:
            from .finance_scan_review_batch import batch_review_digest, verify_single_originals
            try:
                digest = batch_review_digest(result, sources, revision, g.language)
                verify_single_originals(storage_for(root, username), pages)
                review_batch = digest
            except ValueError:
                # The existing archived preview is still useful; no compare
                # action is offered for incomplete, conflicted or multi-page originals.
                pass
        actor = get_db().execute(
            "SELECT id, username, is_admin, is_disabled FROM user WHERE id = ?", (g.user["id"],),
        ).fetchone()
        _check_features(actor)
        _, current_signatures, labels = _load_sources(sources, key, maximum)
        current_account = next((row for row in store.accounts(username) if row["account_id"] == key[0]), None)
        current_profile = profile_store.read(owner, target.folder_id, target.folder_id)
        if current_signatures != signatures or current_profile != revision or current_account != account:
            return show(status=409, error="changed")
        if action in {"compare", "review"}:
            from .finance_scan_review_web import compare_review
            return compare_review(store, maximum, private_response, sources, key, target,
                                  revision, result, labels, form, action, account)
        if review_batch:
            # Release the new complete-batch review only after a fresh check
            # following the rendered response, while still holding the scan slot.
            return _release_multi_preview(store, maximum, private_response, root, profile_store, target,
                                          revision, sources, key, account, signatures, labels,
                                          lambda: show(result=result, labels=labels, query=query,
                                                       searched=bool(query), review_batch=review_batch))
    except NotFound:
        return show(status=404, error="unavailable")
    except ReadAloudError as exc:
        labels = {404: "unavailable", 409: "changed", 413: "large", 503: "busy"}
        return show(status=exc.status, error=labels.get(exc.status, "unreadable"))
    except (OSError, ValueError):
        return show(status=422, error="unreadable")
    finally:
        SCAN_SAMPLE_SLOT.release()
    return show(result=result, labels=labels, query=query, searched=bool(query), review_batch=review_batch)
