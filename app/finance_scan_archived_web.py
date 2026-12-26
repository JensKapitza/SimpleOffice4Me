"""Authorized read-only preview of an already saved statement PDF."""
from pathlib import Path
import re

from flask import abort, current_app, g, make_response, render_template, request

from werkzeug.exceptions import NotFound

from .finance_web_response import finance_access_denied_response, finance_session_is_current
from .documents_routes_transfer import _transfer_document
from .finance_scan_archived_source import ScanSource, render_archived_statement_sample
from .finance_scan_balance_display import shown_balance
from .finance_scan_group_rules import apply_group_examples
from .finance_scan_layout import crop_rows
from .finance_scan_rows import parse_statement_rows
from .finance_statement_scan import read_folio
from .finance_scan_profiles import FolderScanProfiles
from .finance_scan_sample import SCAN_SAMPLE_LIMIT_BYTES, SCAN_SAMPLE_SLOT
from .private_read_aloud import ReadAloudError
from .v2.storage_runtime import storage_for


_PROFILE_SELECTION = re.compile(r"[0-9a-f]{32}:[1-9][0-9]?:[0-9a-f]{64}", re.ASCII)


def _matched_text(rows, groups, physical_page):
    """Bound the private HTML excerpt; do not alter OCR or stored templates."""
    wanted = {number for group, _ in groups for number in group.row_numbers}
    excerpts = {}
    remaining = 4096
    for number, row in enumerate(rows, 1):
        if number not in wanted or row.page != physical_page:
            continue
        allowance = min(512, remaining)
        value = row.text
        short = value[:allowance]
        excerpts[number] = (short, len(value) > len(short))
        remaining -= len(short)
    return excerpts


def _review_columns(rows, statement):
    """Bound the read-only preview; never infer or persist booked rows."""
    top, bottom = statement["booking_band"]
    parsed = parse_statement_rows(rows, statement["columns"], top=top, bottom=bottom)
    rendered = []
    previous_balance = None
    previous_line = None
    for row in parsed[:60]:
        cells = {}
        for name, value in row.cells.items():
            cells[name] = value[:160] + ("…" if len(value) > 160 else "")
        source = row.evidence[0].source
        warnings = row.warnings
        if source == "local_ocr" and (row.amount_cents is not None or row.balance_cents is not None):
            warnings = (*warnings, "check_ocr_numbers")
        # A copied OCR value or a gap is never proof of a running balance.
        if (source == "pdf_text" and not row.warnings and row.balance_cents is not None
                and row.amount_cents is not None):
            if (previous_balance is not None and row.evidence[0].row_number == previous_line + 1
                    and previous_balance + row.amount_cents != row.balance_cents):
                warnings = (*warnings, "balance_change_mismatch")
            previous_balance = row.balance_cents
            previous_line = row.evidence[-1].row_number
        else:
            previous_balance = None
            previous_line = None
        rendered.append({"date": row.booking_date, "amount": row.amount_cents,
                         "balance": row.balance_cents, "cells": cells, "warnings": warnings,
                         "source": source, "page": row.evidence[0].page,
                         "lines": tuple(item.row_number for item in row.evidence)})
    left, top, right, bottom = statement["folio"]
    region = crop_rows(rows, left=left, top=top, right=right, bottom=bottom)
    folio_conflict = False
    try:
        folio = read_folio(tuple(row.text for row in region))
    except ValueError:
        folio = None
        folio_conflict = True
    balances = {role: shown_balance(rows, statement[role], role)
                for role in ("opening", "closing") if role in statement}
    return {"rows": rendered, "balances": balances, "total_rows": len(parsed), "folio": folio, "folio_conflict": folio_conflict,
            "shows_balance": "balance" in statement["columns"]}


def _profile_options(store: FolderScanProfiles, owner: str):
    choices = []
    for target in store.targets(owner):
        revision = store.read(owner, target.folder_id, target.folder_id)
        if revision is not None:
            selection = f"{target.folder_id}:{revision.version}:{revision.digest}"
            choices.append((selection, target, revision))
    return choices


def preview_archived_statement(document_id: str, maximum: int, private_response):
    """Preview an explicitly selected archived statement without another upload."""
    def check_actor():
        if not finance_session_is_current(documents=True):
            abort(private_response(finance_access_denied_response()))

    def no_archive(status):
        message = ""
        if status == 409:
            message = "Document changed. Open it again." if g.language == "en" else "Dokument geändert. Bitte erneut öffnen."
        abort(private_response(make_response(message, status)))

    def authorized_document():
        check_actor()
        try:
            record, stat = _transfer_document(document_id)
        except NotFound:
            no_archive(404)
        check_actor()
        return record, stat

    document, stored = authorized_document()
    if document.get("document_id") != document_id or Path(document.get("last_path") or "").suffix.casefold() != ".pdf":
        no_archive(404)
    digest = str(document.get("sha256") or "")
    try:
        version = ScanSource(document_id, digest, 1)
    except ValueError:
        no_archive(404)
    archive = {"document_id": document_id, "name": Path(document["last_path"]).name, "sha256": version.revision_sha256}

    def check_document():
        current, current_stored = authorized_document()
        if (current.get("document_id") != document_id or current.get("sha256") != digest
                or current.get("last_path") != document.get("last_path") or current_stored != stored):
            no_archive(409)

    profile_store = FolderScanProfiles(Path(current_app.config["DOCUMENT_ROOT"]))
    owner = f"user:{int(g.user['id'])}"
    archive_profiles = []

    def show(*, result=None, error="", status=200, applied=None, selected_profile="", matched_rows=None,
             structured=None):
        check_document()
        response = private_response(make_response(render_template(
            "finance/scan_sample.html", result=result, error=error, folders=(), applied=applied,
            archive=archive, archive_profiles=archive_profiles, selected_archive_profile=selected_profile,
            archive_match_rows=matched_rows or {}, archive_structured=structured,
        ), status))
        check_document()
        return response

    if stored.size > min(maximum, SCAN_SAMPLE_LIMIT_BYTES):
        return show(error="large", status=413)
    try:
        archive_profiles = _profile_options(profile_store, owner)
    except (OSError, ValueError):
        return show(error="profiles", status=503)
    if request.method == "GET":
        return show()
    required_fields = {"page", "source_sha256", "_csrf_token"}
    if (request.mimetype != "application/x-www-form-urlencoded"
            or not required_fields <= set(request.form) <= required_fields | {"archive_profile"}):
        return show(error="invalid", status=400)
    if any(len(request.form.getlist(key)) != 1 for key in request.form):
        return show(error="invalid", status=400)
    if request.form["source_sha256"] != digest:
        return show(error="changed", status=409)
    page = request.form["page"]
    if not page.isascii() or not page.isdecimal() or len(page) > 3 or not 1 <= int(page) <= 100:
        return show(error="invalid", status=400)
    selected = request.form.get("archive_profile", "")
    comparison = None
    if selected:
        if not _PROFILE_SELECTION.fullmatch(selected):
            return show(error="invalid", status=400)
        comparison = next((choice for choice in archive_profiles if choice[0] == selected), None)
        if comparison is None:
            folder_id = selected.split(":", 1)[0]
            is_known = any(choice[1].folder_id == folder_id for choice in archive_profiles)
            return show(error="profile_changed" if is_known else "unknown_profile", status=409 if is_known else 404)

    applied = None
    matched_rows = {}
    structured = None
    if not SCAN_SAMPLE_SLOT.acquire(blocking=False):
        return show(error="busy", status=503)
    try:
        source = ScanSource(document_id, digest, int(page))
        sample = render_archived_statement_sample(storage_for(current_app.config["DOCUMENT_ROOT"], str(g.user["username"])), document, source, language=g.language)
        check_document()
        if comparison:
            _, target, revision = comparison
            try:
                current_revision = profile_store.read(owner, target.folder_id, target.folder_id)
            except (OSError, ValueError):
                return show(error="profiles", status=503)
            if current_revision != revision:
                return show(error="profile_changed", status=409)
            groups = apply_group_examples(revision.layout, sample.regions)
            applied = (target.label, revision.version, groups)
            matched_rows = _matched_text(sample.recognized_rows, groups, source.physical_page)
            if revision.layout["version"] == 2:
                structured = _review_columns(sample.recognized_rows, revision.layout["statement"])
    except ReadAloudError as exc:
        labels = {409: "changed", 413: "large", 503: "busy"}
        return show(error=labels.get(exc.status, "unreadable"), status=exc.status)
    except (OSError, ValueError):
        return show(error="unreadable", status=422)
    finally:
        SCAN_SAMPLE_SLOT.release()
    return show(result=sample, applied=applied, selected_profile=selected if applied is not None else "",
                matched_rows=matched_rows, structured=structured)
