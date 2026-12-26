"""Web UI for the intentionally small EÜR receipt workflow."""

from __future__ import annotations

import io
import subprocess
import tempfile
from datetime import date
from decimal import Decimal
from pathlib import Path

from flask import Blueprint, abort, current_app, flash, g, make_response, redirect, render_template, request, send_file, url_for

from itsdangerous import BadSignature, URLSafeTimedSerializer

from .access_control import has_feature
from .auth import login_required
from .document_store import CONTROL_DIR
from .eur_period_exports import (
    MAX_ORIGINALS_BYTES,
    ReceiptPeriod,
    receipt_matches_csv,
    write_archive,
    write_print_pdf,
    write_receipt_original,
)
from .eur_journal_export import journal_review, preview_digest
from .eur_original_access import receipt_original_visible
from .eur_store import EurReceiptStore, ReceiptOriginalError
from .euer_store import EuerStore
from .finance_store import FinanceStore
from .safe_paths import safe_filename
from .v2.storage_runtime import storage_for


bp = Blueprint("eur", __name__, url_prefix="/documents/accounting")


def _root() -> Path:
    if not has_feature(g.user, "documents"):
        abort(403)
    return Path(current_app.config["DOCUMENT_ROOT"]).expanduser().resolve()


def _actor() -> str:
    return str(g.user["username"])


def _is_admin() -> bool:
    try: return bool(g.user["is_admin"])
    except (KeyError, TypeError, IndexError): return False


def _period() -> ReceiptPeriod:
    try:
        return ReceiptPeriod.from_values(request.values)
    except ValueError:
        abort(400, description="Ungültiger Zeitraum. Bitte ein Jahr und entweder einen Monat oder ein Quartal wählen.")


def _receipt_matches(root: Path, rows: list[dict]) -> list[dict]:
    actor = _actor()
    if not (root / CONTROL_DIR / "finance.sqlite3").is_file():
        return []
    ids = {row["receipt_id"] for row in rows if row["owner"] == actor}
    return [match for match in FinanceStore(root).eur_receipt_matches(actor) if match["source_id"] in ids]


def _period_selection(store: EurReceiptStore, period: ReceiptPeriod, *,
                      include_matches: bool = True,
                      visible_rows: list[dict] | None = None) -> tuple[list[dict], list[dict]]:
    rows = store.list(_actor(), is_admin=_is_admin()) if visible_rows is None else visible_rows
    if period.basis != "booking":
        rows = period.select(rows)
        return rows, _receipt_matches(store.root, rows) if include_matches else []
    start, end = period.date_range()
    matches = [
        match for match in _receipt_matches(store.root, rows)
        if start <= match["booking_date"] <= end
    ]
    first_booking = {}
    for match in matches:
        receipt_id = match["source_id"]
        booked = match["booking_date"]
        first_booking[receipt_id] = min(booked, first_booking.get(receipt_id, booked))
    selected = (row for row in rows if row["receipt_id"] in first_booking)
    return sorted(selected, key=lambda row: (first_booking[row["receipt_id"]], row["receipt_id"])), matches


def _receipt_ledger_view(root: Path, period: ReceiptPeriod, rows: list[dict]) -> tuple[dict, list[dict]]:
    """Read the EÜR ledger without treating bookings as uploaded originals."""
    if period.basis == "booking":
        return {}, []  # This filter refers only to confirmed bank allocations.
    linked = {}
    standalone = []
    docs = {row["document_id"] for row in rows if row.get("document_id")}
    for row in rows:
        alternate = row.get("alternate_document") or {}
        if alternate.get("document_id"):
            docs.add(alternate["document_id"])
    start, end = period.date_range()
    date_key = "document_date" if period.basis == "receipt" else "booking_date"
    for booking in EuerStore(root).bookings(actor=_actor(), is_admin=_is_admin(), include_reversed=True):
        document_id = booking.get("document_id")
        if not document_id:
            continue
        if document_id in docs:
            linked.setdefault(document_id, []).append(booking)
        elif start <= booking.get(date_key, "") <= end:
            standalone.append(booking)
    return linked, standalone


def _bank_match_summary(rows: list[dict], matches: dict[str, list[dict]], actor: str) -> dict[str, dict]:
    summary = {}
    for row in rows:
        if row["owner"] != actor or row["payment_method"] not in {"bank", "card"}:
            continue
        gross_cents = int(Decimal(row["gross"]) * 100)
        if gross_cents <= 0:
            continue
        receipt_id = row["receipt_id"]
        matched_cents = sum(match["allocated_cents"] for match in matches.get(receipt_id, ()))
        remaining = max(gross_cents - matched_cents, 0)
        state = "unmatched" if matched_cents == 0 else "partial" if remaining else "complete"
        summary[receipt_id] = {"state": state, "remaining": f"{Decimal(remaining) / 100:.2f}"}
    return summary


def _private(response):
    response.headers["Cache-Control"] = "private, no-store"
    return response


def _return_receipts():
    return redirect(url_for("eur.receipts", **_period().query()))


@bp.get("/receipts")
@login_required
def receipts():
    from .receipt_review_hints import suggest_receipt_reviews

    root, period = _root(), _period()
    store = EurReceiptStore(root)
    visible_rows = store.list(_actor(), is_admin=_is_admin())
    rows, selected_matches = _period_selection(store, period, visible_rows=visible_rows)
    receipt_date_query = None
    if not rows and period.basis != "receipt":
        receipt_period = ReceiptPeriod(period.year, period.month, period.quarter, "receipt")
        start, end = receipt_period.date_range()
        if any(start <= row.get("receipt_date", "") <= end for row in visible_rows):
            receipt_date_query = receipt_period.query()
    matches: dict[str, list[dict]] = {}
    for match in selected_matches:
        matches.setdefault(match["source_id"], []).append(match)
    linked_bookings, ledger_only = _receipt_ledger_view(root, period, rows)
    return _private(make_response(render_template(
        "documents/eur_receipts.html", rows=rows, summary=store.summary(rows), year=period.year,
        today=date.today().isoformat(), period=period, period_query=period.query(),
        journal_period_query={**period.query(), "basis": "booking"},
        receipt_date_query=receipt_date_query,
        bank_matches=matches, bank_match_summary=(
            {} if period.basis == "booking" else _bank_match_summary(rows, matches, _actor())
        ),
        review_hints=suggest_receipt_reviews(rows), linked_bookings=linked_bookings, ledger_only=ledger_only,
    )))


@bp.post("/receipts")
@login_required
def create_receipt():
    root, period = _root(), _period()
    upload = request.files.get("receipt_file")
    if upload is None or not upload.filename:
        flash("Bitte den Originalbeleg als Datei auswählen.")
        return redirect(url_for("eur.receipts", **period.query()))
    try:
        store = EurReceiptStore(root)
        store.validate_create(request.form)
    except ValueError as exc:
        flash(str(exc))
        return redirect(url_for("eur.receipts", **period.query()))
    try:
        receipt, created = store.create_from_upload(
            request.form, upload.stream, upload.filename, _actor(),
            max_bytes=int(current_app.config["MAX_CONTENT_LENGTH"]),
        )
        if not created:
            flash((receipt["receipt_id"],
                   "This original is already recorded. The receipt and any bank matches stay unchanged."
                   if g.language == "en" else
                   "Dieses Original ist bereits erfasst. Beleg und Kontozuordnungen bleiben unverändert."),
                  "eur_original_retry")
            existing_date = date.fromisoformat(receipt["receipt_date"])
            if 2000 <= existing_date.year <= 2100:
                return redirect(url_for("eur.receipts", year=existing_date.year, month=existing_date.month))
        else:
            flash("Beleg gespeichert." if receipt["complete"] else "Beleg gespeichert; die Prüfung zeigt noch fehlende Angaben.")
    except ReceiptOriginalError as exc:
        flash(str(exc))
    except (OSError, RuntimeError, ValueError) as exc:
        current_app.logger.warning("Receipt import failed (%s)", type(exc).__name__)
        flash("Beleg konnte nicht gespeichert werden.")
    return redirect(url_for("eur.receipts", **period.query()))


@bp.post("/receipts/<receipt_id>/originals")
@login_required
def attach_receipt_original(receipt_id: str):
    root, period = _root(), _period()
    upload = request.files.get("alternate_file")
    if upload is None or not upload.filename:
        flash("Bitte das passende PDF oder XML auswählen.")
        return redirect(url_for("eur.receipts", **period.query()))
    try:
        EurReceiptStore(root).attach_original(
            receipt_id, request.form.get("revision", ""), upload.stream, upload.filename, _actor(),
            max_bytes=int(current_app.config["MAX_CONTENT_LENGTH"]),
        )
    except PermissionError:
        abort(404)
    except ReceiptOriginalError as exc:
        flash(str(exc))
    except (OSError, RuntimeError, ValueError) as exc:
        current_app.logger.warning("Receipt attachment rejected (%s)", type(exc).__name__)
        flash("Die zweite Originaldatei konnte nicht geprüft oder gespeichert werden.")
    else:
        flash("Zweite Originaldatei gespeichert. Betrag und Kontozuordnungen bleiben unverändert.")
    return redirect(url_for("eur.receipts", **period.query()))


@bp.post("/receipts/<receipt_id>/review")
@login_required
def review_receipt(receipt_id: str):
    _period()
    try:
        EurReceiptStore(_root()).set_reviewed(receipt_id, request.form.get("reviewed") == "1", _actor(), is_admin=_is_admin())
        flash("Prüfstatus aktualisiert.")
    except ValueError as exc:
        flash(str(exc))
    return _return_receipts()


@bp.post("/receipts/<receipt_id>/update")
@login_required
def update_receipt(receipt_id: str):
    _period()
    try:
        EurReceiptStore(_root()).update(receipt_id, request.form, _actor(), is_admin=_is_admin())
        flash("Belegdaten aktualisiert.")
    except ValueError as exc:
        flash(str(exc))
    return _return_receipts()


@bp.get("/receipts/export.csv")
@login_required
def export_csv():
    period, store = _period(), EurReceiptStore(_root())
    rows, matches = _period_selection(store, period, include_matches=False)
    if period.basis == "booking":
        data = receipt_matches_csv(matches)
        name = f"Kontoabgleich-{period.label}.csv"
    else:
        data = store.csv_bytes(rows)
        name = f"EÜR-Belege-{period.label}.csv"
    return _private(send_file(io.BytesIO(data), as_attachment=True,
                              download_name=name, mimetype="text/csv; charset=utf-8"))


def _send_export(target, name, mimetype, *, attachment=True):
    size = target.tell()
    target.seek(0)
    response = send_file(target, as_attachment=attachment, download_name=name,
                         mimetype=mimetype, conditional=False, etag=False)
    response.content_length = size
    response.call_on_close(target.close)
    return _private(response)


def _archive_response(store, rows, matches, period, *, record_id: str, filename: str, journal_rows: tuple = ()):
    actor = _actor()
    target = tempfile.SpooledTemporaryFile(max_size=2 * 1024 * 1024, mode="w+b")
    sent = False
    try:
        write_archive(store.root, actor, rows, matches, period, target, journal_rows=journal_rows)
        scope = period.query() if period is not None else {"scope": "single"}
        store.documents.history.record("eur_export_created", actor, "eur-export", record_id, {
            **scope, "receipt_count": len(rows), "format": "zip",
            **({"journal_count": len(journal_rows)} if journal_rows else {}),
        })
        response = _send_export(target, filename, "application/zip")
        sent = True
        return response
    except (OSError, RuntimeError, ValueError) as exc:
        current_app.logger.warning("Receipt archive rejected (%s)", type(exc).__name__)
        abort(409, description="Das ZIP konnte nicht vollständig geprüft und erstellt werden. Bitte Originale prüfen."
                               + (" Bei größeren Paketen einen kürzeren Zeitraum wählen." if period is not None else ""))
    finally:
        if not sent:
            target.close()


@bp.get("/receipts/export.zip")
@login_required
def export_zip():
    root, period = _root(), _period()
    store = EurReceiptStore(root)
    rows, matches = _period_selection(store, period)
    return _archive_response(store, rows, matches, period, record_id=period.label,
                             filename=f"EÜR-Steuerberater-{period.label}.zip")


@bp.get("/receipts/journal-export")
@bp.post("/receipts/journal-export")
@login_required
def export_journal_review():
    root, period, actor = _root(), _period(), _actor()
    if period.basis != "booking":
        abort(400, description="Journalbelege bitte nach Bankbuchungsdatum auswählen.")
    store = EurReceiptStore(root)
    rows, matches = _period_selection(store, period)
    try:
        review = journal_review(root, actor, period, rows)
    except (OSError, ValueError, RuntimeError):
        abort(409, description="Die Journalbelege konnten nicht vollständig geprüft werden.")
    scope = {"actor": actor, "period": period.query(), "digest": preview_digest(rows, matches, review)}
    signer = URLSafeTimedSerializer(current_app.secret_key, salt="eur-journal-package-preview")
    if request.method == "POST":
        token = request.form.get("review_token", "")
        if not review["items"] or len(token) > 1024:
            abort(409, description="Bitte zuerst die aktuelle Vorschau der Journalbelege öffnen.")
        try:
            expected = signer.loads(token, max_age=600)
        except BadSignature:
            abort(409, description="Die Vorschau ist nicht mehr gültig. Bitte neu öffnen.")
        if expected != scope:
            abort(409, description="Belege oder Zuordnungen haben sich geändert. Bitte Vorschau neu öffnen.")
        return _archive_response(store, rows, matches, period, record_id=period.label,
                                 filename=f"EÜR-Steuerberater-{period.label}-mit-Journal.zip",
                                 journal_rows=tuple(review["items"]))
    return _private(make_response(render_template(
        "documents/eur_journal_export_review.html", period=period, period_query=period.query(),
        review=review, receipt_count=len(rows), review_token=signer.dumps(scope),
    )))


@bp.get("/receipts/<receipt_id>/export.zip")
@login_required
def export_single_receipt(receipt_id: str):
    from .file_lock import exclusive_file_lock

    root, actor = _root(), _actor()
    store = EurReceiptStore(root)
    with exclusive_file_lock(store.lock):
        try:
            row = store.get(receipt_id, actor)
        except ValueError:
            abort(404)
        matches = (FinanceStore(root).eur_receipt_matches(actor, receipt_id)
                   if (root / CONTROL_DIR / "finance.sqlite3").is_file() else [])
    name = safe_filename(f"{row['receipt_date']}-{row.get('receipt_number') or receipt_id}", fallback="Beleg")
    return _archive_response(store, [row], matches, None, record_id=receipt_id,
                             filename=f"Intern-EÜR-Einzelbeleg-{name}.zip")


@bp.get("/receipts/print.pdf")
@login_required
def print_pdf():
    root, period = _root(), _period()
    target = tempfile.SpooledTemporaryFile(max_size=2 * 1024 * 1024, mode="w+b")
    sent = False
    try:
        rows, _ = _period_selection(EurReceiptStore(root), period, include_matches=False)
        write_print_pdf(root, _actor(), rows, target)
        response = _send_export(target, f"EÜR-Stapeldruck-{period.label}.pdf", "application/pdf", attachment=False)
        sent = True
        return response
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        current_app.logger.warning("Receipt print rejected (%s)", type(exc).__name__)
        abort(422, description="Der Stapeldruck benötigt lesbare PDF-, JPEG-, PNG- oder unterstützte XRechnungs-Belege. "
                               "Bitte einen kürzeren Zeitraum wählen oder das ZIP mit Originaldateien verwenden.")
    finally:
        if not sent:
            target.close()


@bp.get("/receipts/<receipt_id>/document")
@login_required
def receipt_document(receipt_id: str):
    root, actor = _root(), _actor()
    store = EurReceiptStore(root)
    target = tempfile.SpooledTemporaryFile(max_size=2 * 1024 * 1024, mode="w+b")
    sent = False
    try:
        row = store.get(receipt_id, actor, is_admin=_is_admin())
        variant = request.args.get("original", "primary")
        if variant == "primary":
            original = row
        elif variant == "alternate" and row.get("alternate_document"):
            original = row["alternate_document"]
        else:
            abort(404)
        if not receipt_original_visible(store.documents, original):
            abort(404)
        write_receipt_original(storage_for(root, actor), original, target, MAX_ORIGINALS_BYTES)
        if not receipt_original_visible(store.documents, original):
            abort(404)
        response = _send_export(target, safe_filename(original["document_name"], fallback="Beleg"), "application/octet-stream")
        sent = True
        return response
    except (OSError, RuntimeError, ValueError):
        abort(404)
    finally:
        if not sent:
            target.close()


def _archived_tax_signer(actor: str):
    from itsdangerous import URLSafeTimedSerializer

    from .security_controls import csrf_token

    return URLSafeTimedSerializer(current_app.secret_key, salt=f"eur-tax-preview-v1:{actor}:{csrf_token()}")


@bp.get("/receipts/<receipt_id>/xml-tax")
@login_required
def preview_receipt_xml_tax(receipt_id: str):
    root, period, actor = _root(), _period(), _actor()
    store = EurReceiptStore(root)
    try:
        row, values, revision = store.preview_archived_tax(receipt_id, actor)
    except PermissionError:
        abort(404)
    except ReceiptOriginalError as exc:
        abort(422, description=str(exc))
    except (OSError, RuntimeError, ValueError):
        abort(422, description="Das archivierte Original konnte nicht geprüft werden.")
    token = _archived_tax_signer(actor).dumps([receipt_id, revision])
    return _private(make_response(render_template("documents/eur_xml_tax_preview.html",
                                                  row=row, values=values, token=token, period_query=period.query())))


@bp.post("/receipts/<receipt_id>/xml-tax")
@login_required
def apply_receipt_xml_tax(receipt_id: str):
    from itsdangerous import BadData

    root, period, actor = _root(), _period(), _actor()
    token = request.form.get("review_token", "")
    if not token or len(token) > 1024:
        abort(400)
    try:
        selected, revision = _archived_tax_signer(actor).loads(token, max_age=900)
    except (BadData, ValueError, TypeError):
        abort(400)
    if selected != receipt_id or not isinstance(revision, str):
        abort(400)
    try:
        EurReceiptStore(root).apply_archived_tax(receipt_id, actor, revision)
    except PermissionError:
        abort(404)
    except ReceiptOriginalError as exc:
        abort(409, description=str(exc))
    except (OSError, RuntimeError, ValueError):
        abort(422, description="Das archivierte Original konnte nicht geprüft werden.")
    flash("Netto und Umsatzsteuer übernommen. Brutto und Kontozuordnungen bleiben unverändert.")
    return redirect(url_for("eur.receipts", **period.query(), _anchor=f"receipt-{receipt_id}"))
