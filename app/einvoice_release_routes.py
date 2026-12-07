"""E-invoice release routes: precheck, release, protocol and XML download (AP6)."""
from __future__ import annotations

import hashlib
import io
from pathlib import Path

from flask import Blueprint, abort, flash, g, redirect, render_template, send_file, url_for

from .access_control import has_feature
from .auth import login_required
from .business_document_generation import (
    _actor,
    _root,
    _safe_filename,
)
from .einvoice_release import (
    precheck_draft,
    read_release_protocol,
    release_checklist,
    release_einvoice,
)
from .invoice_access import _managed_invoice

bp = Blueprint("einvoice_release", __name__, url_prefix="/documents/business")


def _invoice_root() -> Path:
    return Path(_root())


def _managed_or_404(root: Path, invoice_id: str, actor: str) -> dict:
    """Managed invoice loader that treats a missing store as 'not found'."""
    try:
        return _managed_invoice(root, invoice_id, actor)
    except OSError:
        abort(404)


@bp.get("/invoices/<invoice_id>/einvoice/precheck")
@login_required
def einvoice_precheck(invoice_id: str):
    """Field-level dry run (drafts) or full checklist (finalized). No writes."""
    if not has_feature(g.user, "documents"):
        abort(403)
    root, actor = _invoice_root(), _actor()
    row = _managed_or_404(root, invoice_id, actor)
    if str(row.get("status", "")) in {"draft", "finalizing", ""}:
        report = precheck_draft(row)
    else:
        report = release_checklist(root, row)
    return render_template(
        "documents/einvoice_precheck.html",
        invoice=row,
        report=report,
        released=bool((row.get("einvoice_release") or {}).get("released_at")),
    )


@bp.post("/invoices/<invoice_id>/einvoice/release")
@login_required
def einvoice_release(invoice_id: str):
    """Joint release action: gate + artifacts + protocol, then back to detail."""
    if not has_feature(g.user, "documents"):
        abort(403)
    root, actor = _invoice_root(), _actor()
    row = _managed_or_404(root, invoice_id, actor)
    detail = url_for(
        "contact_audit.business_documents.invoice_detail", invoice_id=invoice_id)
    try:
        result = release_einvoice(root, row, actor)
    except ValueError as exc:
        flash(str(exc)[:500])
        return redirect(url_for(".einvoice_precheck", invoice_id=invoice_id))
    if result.get("idempotent_replay"):
        flash("E-Rechnung war bereits freigegeben – gespeichertes Ergebnis übernommen (keine neue Nummer)."
              if g.language != "en" else
              "E-invoice was already released – stored result reused (no new number).")
    else:
        flash("E-Rechnung freigegeben: XRechnung-XML und Prüfprotokoll sind archiviert."
              if g.language != "en" else
              "E-invoice released: XRechnung XML and validation protocol are archived.")
    return redirect(detail)


@bp.get("/invoices/<invoice_id>/einvoice/protocol")
@login_required
def einvoice_protocol(invoice_id: str):
    """Read-only view of the stored validation protocol (AP5/AP6)."""
    if not has_feature(g.user, "documents"):
        abort(403)
    root, actor = _invoice_root(), _actor()
    row = _managed_or_404(root, invoice_id, actor)
    try:
        protocol = read_release_protocol(root, invoice_id)
    except ValueError:
        abort(404)
    return render_template(
        "documents/einvoice_protocol.html", invoice=row, protocol=protocol)


@bp.get("/invoices/<invoice_id>/einvoice/xml")
@login_required
def einvoice_xml_download(invoice_id: str):
    """Serve the released XRechnung XML after a hash check (T13)."""
    if not has_feature(g.user, "documents"):
        abort(403)
    root, actor = _invoice_root(), _actor()
    row = _managed_or_404(root, invoice_id, actor)
    release = row.get("einvoice_release") or {}
    if not release.get("released_at"):
        abort(404)
    try:
        protocol = read_release_protocol(root, invoice_id)
    except ValueError:
        abort(404)
    expected = str(((protocol.get("artifacts", {}) or {}).get(
        "xrechnung_xml", {}) or {}).get("sha256", ""))
    xml_file = str(release.get("xml_file", "") or "")
    if not expected or not xml_file:
        abort(404)
    from .business_document_generation import CONTROL_DIR, INVOICE_DIR
    from .safe_paths import resolve_file_under

    try:
        path = resolve_file_under(
            root, str(Path(CONTROL_DIR) / INVOICE_DIR / xml_file))
        payload = path.read_bytes()
    except (OSError, ValueError):
        abort(404)
    if hashlib.sha256(payload).hexdigest() != expected:
        flash("Archivierte XRechnung weicht vom Protokoll ab (Hash-Fehler) – Download blockiert."
              if g.language != "en" else
              "Archived XRechnung differs from the protocol (hash mismatch) – download blocked.")
        return redirect(url_for(
            "contact_audit.business_documents.invoice_detail",
            invoice_id=invoice_id))
    number = _safe_filename(str(row.get("invoice_number", invoice_id)))
    return send_file(
        io.BytesIO(payload),
        as_attachment=True,
        download_name=f"XRechnung-{number}.xml",
        mimetype="application/xml",
    )


@bp.get("/invoices/<invoice_id>/draft-exchange.json")
@login_required
def invoice_draft_exchange_download(invoice_id: str):
    return _draft_exchange_download(invoice_id, as_zip=False)


@bp.get("/invoices/<invoice_id>/draft-exchange.zip")
@login_required
def invoice_draft_package_download(invoice_id: str):
    return _draft_exchange_download(invoice_id, as_zip=True)


def _draft_exchange_download(invoice_id: str, *, as_zip: bool):
    """Offer only editable draft values, never bank data, payments or notes."""
    from .invoice_internal_package import draft_exchange_bytes, write_internal_package

    _, _, row = _managed_draft(invoice_id)
    try:
        data = write_internal_package(row) if as_zip else draft_exchange_bytes(row)
    except (ValueError, KeyError, TypeError, RecursionError):
        abort(422, "Dieser Entwurf überschreitet das Austauschformat oder enthält nicht unterstützte Werte.")
    number = _safe_filename(row["invoice_number"])
    response = send_file(io.BytesIO(data), as_attachment=True,
                         download_name=f"Intern-Rechnungsentwurf-{number}.zip" if as_zip else f"Rechnungsentwurf-{number}.json",
                         mimetype="application/zip" if as_zip else "application/json")
    response.headers["Cache-Control"] = "private, no-store"
    return response


def _managed_draft(invoice_id: str):
    if not has_feature(g.user, "documents"):
        abort(403)
    root, actor = _invoice_root(), _actor()
    row = _managed_or_404(root, invoice_id, actor)
    if row.get("status") != "draft":
        abort(409, "Nur offene Rechnungsentwürfe können bearbeitet werden.")
    return root, actor, row


def _draft_exchange_signer(actor: str):
    from flask import current_app
    from itsdangerous import URLSafeTimedSerializer
    from .security_controls import csrf_token

    return URLSafeTimedSerializer(current_app.secret_key,
                                  salt=f"invoice-draft-exchange-v1:{actor}:{csrf_token()}")


@bp.post("/invoices/<invoice_id>/draft-exchange/preview")
@login_required
def invoice_draft_exchange_preview(invoice_id: str):
    from decimal import InvalidOperation
    from flask import make_response, request
    from .einvoice_snapshot import snapshot_digest
    from .invoice_draft_exchange import export_draft, preview_exchange, reviewed_digest
    from .invoice_internal_package import MAX_UPLOAD_BYTES, read_internal_exchange

    root, actor, row = _managed_draft(invoice_id)
    upload = request.files.get("exchange")
    if upload is None:
        abort(400, "Bitte eine SimpleOffice-Entwurfsdatei auswählen.")
    try:
        proposed = read_internal_exchange(upload.stream.read(MAX_UPLOAD_BYTES + 1))
        if proposed["invoice_id"] != invoice_id or proposed["base"] != snapshot_digest(row):
            abort(409, "Die Datei gehört zu einem anderen oder inzwischen geänderten Entwurf.")
        _, candidate = preview_exchange(root, row, proposed, actor)
    except PermissionError:
        abort(403)
    except (ValueError, OverflowError, InvalidOperation, RecursionError):
        abort(422, "Die Datei enthält ungültige Werte oder die geschützten Rechnungsdaten haben sich geändert.")
    token = _draft_exchange_signer(actor).dumps({"proposed": proposed, "reviewed": reviewed_digest(candidate)})
    response = make_response(render_template(
        "documents/invoice_draft_exchange_preview.html", invoice=row, candidate=candidate,
        previous=export_draft(row), proposed=export_draft(candidate), review_token=token,
    ))
    response.headers["Cache-Control"] = "private, no-store"
    return response


@bp.post("/invoices/<invoice_id>/draft-exchange/confirm")
@login_required
def invoice_draft_exchange_confirm(invoice_id: str):
    from decimal import InvalidOperation
    from flask import request
    from itsdangerous import BadData
    from .business_documents import _v3_finance_sync, save_invoice_draft
    from .einvoice_snapshot import snapshot_digest
    from .invoice_draft_exchange import DraftExchangeGuard, MAX_BYTES, exchange_form

    root, actor, row = _managed_draft(invoice_id)
    token = request.form.get("review_token", "")
    if not token or len(token) > MAX_BYTES * 2:
        abort(400, "Bitte den Import zuerst prüfen.")
    try:
        approved = _draft_exchange_signer(actor).loads(token, max_age=900)
    except BadData:
        abort(400, "Diese Vorschau ist ungültig oder abgelaufen. Bitte erneut prüfen.")
    payload = approved["proposed"]
    if payload["invoice_id"] != invoice_id or payload["base"] != snapshot_digest(row):
        abort(409, "Die Datei gehört zu einem anderen oder inzwischen geänderten Entwurf.")
    try:
        form = exchange_form(row, payload)
        saved = save_invoice_draft(root, row["contact_id"], form, actor, invoice_id,
                                  exchange_guard=DraftExchangeGuard(payload["base"], approved["reviewed"]))
    except PermissionError:
        abort(403)
    except (ValueError, OverflowError, InvalidOperation):
        abort(422, "Die geprüften Werte konnten nicht als Entwurf übernommen werden.")
    _v3_finance_sync(root, saved, actor)
    flash("Draft updated. Generate the e-invoice separately." if g.language == "en"
          else "Entwurf aktualisiert. Die E-Rechnung wird erst beim Finalisieren erzeugt.")
    return redirect(url_for("contact_audit.business_documents.invoice_detail", invoice_id=invoice_id))


@bp.post("/invoices/<invoice_id>/draft-review")
@login_required
def invoice_draft_review_status(invoice_id: str):
    """Mark a specific editable revision for discussion, without issuing it."""
    from datetime import UTC, datetime

    from flask import request

    from .business_document_generation import _invoice_store_path
    from .document_store import atomic_json_write
    from .file_lock import exclusive_file_lock

    root, actor, _ = _managed_draft(invoice_id)
    action = request.form.get("action")
    if action not in {"prepare", "reopen"}:
        abort(400)
    path = _invoice_store_path(root, invoice_id)
    with exclusive_file_lock(path.with_suffix(".lock")):
        _, _, row = _managed_draft(invoice_id)
        if row.get("updated_at") != request.form.get("revision") or bool(row.get("draft_review")) != (action == "reopen"):
            abort(409, "Der Entwurf wurde inzwischen geändert. Bitte neu laden.")
        now = datetime.now(UTC).isoformat()
        if action == "prepare":
            row["draft_review"] = {"at": now, "actor": actor}
        else:
            row.pop("draft_review", None)
        row.update(updated_at=now, updated_by=actor)
        row["history"].append({"type": f"draft_review_{action}", "at": now, "actor": actor})
        atomic_json_write(path, row)
    return redirect(url_for("contact_audit.business_documents.invoice_detail", invoice_id=invoice_id))


@bp.get("/invoices/<invoice_id>/draft-review.pdf")
@login_required
def invoice_draft_review_download(invoice_id: str):
    """Shareable document; no JSON, embedded XML, payment data or sidecars."""
    from reportlab.platypus.doctemplate import LayoutError

    from .invoice_draft_exchange import MAX_LINES
    from .invoice_review_pdf import invoice_review_pdf

    _, _, row = _managed_draft(invoice_id)
    if not row.get("draft_review"):
        abort(409, "Diesen Entwurf zuerst zur Freigabe markieren.")
    try:
        if len(row["lines"]) > MAX_LINES:
            raise ValueError("too many lines")
        pdf = invoice_review_pdf(row)
    except (ValueError, KeyError, TypeError, LayoutError):
        abort(422, "Dieser Entwurf kann nicht als Freigabe-PDF gesetzt werden.")
    response = send_file(io.BytesIO(pdf), as_attachment=True,
                         download_name="Zur-Freigabe-keine-Rechnung.pdf", mimetype="application/pdf")
    response.headers["Cache-Control"] = "private, no-store"
    return response


@bp.get("/invoices/<invoice_id>/customer.zip")
@login_required
def invoice_customer_download(invoice_id: str):
    """The finalized customer documents only; never the internal work package."""
    from .invoice_customer_package import ISSUED_STATES, customer_invoice_zip

    if not has_feature(g.user, "documents"):
        abort(403)
    root, actor = _invoice_root(), _actor()
    row = _managed_or_404(root, invoice_id, actor)
    if row.get("status") not in ISSUED_STATES or not row.get("document_id"):
        abort(409, "Eine Kundenrechnung muss zuerst festgeschrieben werden.")
    name = _safe_filename(str(row["invoice_number"]))
    try:
        target = customer_invoice_zip(root, row, actor)
    except (KeyError, OSError, RuntimeError, TypeError, ValueError):
        abort(409, "Die archivierten Kundenformate konnten nicht vollständig geprüft werden.")
    try:
        response = send_file(target, as_attachment=True, download_name=f"Kundenrechnung-{name}.zip",
                             mimetype="application/zip", conditional=False, etag=False)
    except Exception:
        target.close()
        raise
    response.headers["Cache-Control"] = "private, no-store"
    response.call_on_close(target.close)
    return response


@bp.get("/invoices/<invoice_id>/portable-template.json")
@login_required
def invoice_portable_template_download(invoice_id: str):
    """Reuse only lines; neither a customer invoice nor a revision-bound edit."""
    from .einvoice_snapshot import read_snapshot, snapshot_digest
    from .invoice_customer_package import ISSUED_STATES
    from .invoice_portable_template import write_invoice_template

    if not has_feature(g.user, "documents"):
        abort(403)
    root, actor = _invoice_root(), _actor()
    row = _managed_or_404(root, invoice_id, actor)
    try:
        if row.get("status") in ISSUED_STATES:
            frozen = read_snapshot(root, invoice_id)
            expected = (row.get("einvoice_snapshot") or {}).get("sha256")
            if not expected or snapshot_digest(frozen) != expected:
                abort(409, "Die festgeschriebenen Rechnungsdaten konnten nicht geprüft werden.")
            source = frozen
        elif row.get("status") == "draft":
            source = row
        else:
            abort(409, "Rechnung ist nicht als Vorlage verfügbar.")
        data = write_invoice_template(source["lines"], source["currency"])
    except (ValueError, KeyError, TypeError, RecursionError):
        abort(422, "Rechnungspositionen konnten nicht als Vorlage exportiert werden.")
    response = send_file(io.BytesIO(data), as_attachment=True,
                         download_name="Intern-Rechnungsvorlage.json", mimetype="application/json")
    response.headers["Cache-Control"] = "private, no-store"
    return response
