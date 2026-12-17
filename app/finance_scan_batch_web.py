"""Private on-demand preview of explicitly selected saved statement pages."""
from pathlib import Path
import re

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


def _catalog(root):
    page = DocumentStore(root).document_page(page_size=80)
    vfs = VirtualFileSystem.from_store(root)
    options = {}
    for candidate in page["documents"]:
        try:
            token, label = _source_option(candidate)
        except ValueError:
            continue
        if transferable(candidate) and vfs.allows(str(g.user["username"]), label, "read"):
            options[token] = label
    return options


def _preselected_document(document_id):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", document_id, re.ASCII):
        abort(404)
    document, _stored = _transfer_document(document_id)
    try:
        return _source_option(document)
    except ValueError:
        abort(404)


def _selected_sources(form):
    if not _REQUIRED <= set(form) <= _REQUIRED | _FIELDS or any(len(form.getlist(key)) != 1 for key in form):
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
    pages, signatures, labels = [], [], {}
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
        labels[source] = Path(path).name
    return pages, signatures, labels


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

    def show(*, status=200, error="", result=None, labels=None, pinned=None):
        profiles, accounts = options()
        documents = _catalog(root)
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
    try:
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
        actor = get_db().execute(
            "SELECT id, username, is_admin, is_disabled FROM user WHERE id = ?", (g.user["id"],),
        ).fetchone()
        _check_features(actor)
        _, current_signatures, labels = _load_sources(sources, key, maximum)
        current_account = next((row for row in store.accounts(username) if row["account_id"] == key[0]), None)
        current_profile = profile_store.read(owner, target.folder_id, target.folder_id)
        if current_signatures != signatures or current_profile != revision or current_account != account:
            return show(status=409, error="changed")
    except NotFound:
        return show(status=404, error="unavailable")
    except ReadAloudError as exc:
        labels = {404: "unavailable", 409: "changed", 413: "large", 503: "busy"}
        return show(status=exc.status, error=labels.get(exc.status, "unreadable"))
    except (OSError, ValueError):
        return show(status=422, error="unreadable")
    finally:
        SCAN_SAMPLE_SLOT.release()
    return show(result=result, labels=labels)
