"""Authenticated, explicit confirmation and read-only archive for invoice drafts."""
import sqlite3

from flask import abort, flash, g, redirect, render_template, request, url_for
from .auth import login_required
from .business_document_generation import _actor, _root
from .contact_store import ContactStore
from .invoice_access import _managed_invoice
from .invoice_draft_archive import draft_revision, discard_invoice_draft, discarded_drafts, read_archived_draft

PRIVATE = {"Cache-Control": "private, no-store"}


@login_required
def invoice_draft_discard(invoice_id):
    root, actor = _root(), _actor()
    row = _managed_invoice(root, invoice_id, actor)
    if row.get("status") != "draft":
        abort(409)
    if request.method == "GET":
        return render_template("documents/invoice_draft_discard.html", invoice=row, revision=draft_revision(row)), 200, PRIVATE
    if request.form.get("confirm") != "discard":
        abort(400)
    try:
        _, sync_ok = discard_invoice_draft(root, invoice_id, actor, request.form.get("revision", ""))
    except PermissionError:
        abort(403)
    except ValueError:
        flash("The draft changed or cannot safely be discarded. Reload and check its finalization state."
              if g.language == "en" else "Der Entwurf wurde geändert oder kann nicht sicher verworfen werden. Bitte neu laden und Finalisierungsstatus prüfen.")
        return redirect(url_for(".invoice_detail", invoice_id=invoice_id), code=303)
    except (OSError, RuntimeError, sqlite3.Error):
        abort(503)
    flash("Draft discarded. Its invoice reservations were released." if g.language == "en"
          else "Entwurf verworfen. Seine Rechnungsreservierungen wurden freigegeben.")
    if not sync_ok:
        flash("Archive saved; a secondary audit or Finance 3.0 projection needs checking." if g.language == "en"
              else "Archiv gespeichert; sekundäres Protokoll oder Finance-3.0-Projektion muss geprüft werden.")
    return redirect(url_for(".invoice_discarded_detail", invoice_id=invoice_id), code=303)


@login_required
def invoice_discarded_list():
    try:
        rows = discarded_drafts(_root(), _actor())
    except (ValueError, OSError):
        abort(503)
    return render_template("documents/invoice_discarded_list.html", rows=rows), 200, PRIVATE


@login_required
def invoice_discarded_detail(invoice_id):
    root, actor = _root(), _actor()
    try:
        envelope = read_archived_draft(root, invoice_id)
    except (ValueError, OSError):
        abort(404)
    if not envelope or not ContactStore(root).can_manage(envelope["original"]["contact_id"], actor):
        abort(404)
    return render_template("documents/invoice_discarded_detail.html", archive=envelope,
                           invoice=envelope["original"]), 200, PRIVATE


def register_invoice_draft_discard_routes(bp):
    bp.add_url_rule("/invoices/<invoice_id>/discard", view_func=invoice_draft_discard, methods=["GET", "POST"])
    bp.add_url_rule("/invoices/discarded", view_func=invoice_discarded_list, methods=["GET"])
    bp.add_url_rule("/invoices/discarded/<invoice_id>", view_func=invoice_discarded_detail, methods=["GET"])
