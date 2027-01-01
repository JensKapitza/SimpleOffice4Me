"""Contact-authorized UI for the independent monthly service-time account."""
from datetime import date
from pathlib import Path

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for

from .access_control import has_feature
from .auth import login_required
from .contact_store import ContactStore
from .customer_time_account import CADENCES, CustomerTimeAccountStore, TimeAccountError, format_duration, next_month
from .customer_time_work_sources import import_work_source, work_candidates

bp = Blueprint("customer_time", __name__, url_prefix="/documents/business/contacts")

ERRORS = {
    "duration": ("Zeit als Stunden:Minuten eingeben (z. B. 0:15).", "Enter time as hours:minutes (e.g. 0:15)."),
    "month": ("Gültigen Monat wählen.", "Select a valid month."),
    "cadence": ("Gültigen Zeittakt wählen.", "Select a valid time increment."),
    "period_order": ("Nur der direkte Folgemonat kann eröffnet werden.", "Only the immediately following month can be opened."),
    "stale": ("Das Zeitkonto wurde zwischenzeitlich geändert. Bitte erneut prüfen.", "The account has changed. Please review it again."),
    "rollover": ("Übertrag oder Verfall ausdrücklich wählen.", "Explicitly choose carryover or expiry."),
    "closed": ("Die Periode ist nicht offen.", "The period is not open."),
    "date": ("Das Leistungsdatum muss in der offenen Periode liegen.", "The service date must be in the open period."),
    "kind": ("Leistung oder Fahrtzeit auswählen.", "Choose service or travel time."),
    "reference": ("Eindeutigen Belegbezug (max. 200 Zeichen) eingeben.", "Enter a unique reference (max. 200 characters)."),
    "description": ("Beschreibung oder Korrekturgrund (max. 1000 Zeichen) eingeben.", "Enter a description or correction reason (max. 1000 characters)."),
    "duplicate": ("Dieser Belegbezug wurde bereits gebucht (auch in einer früheren Periode).", "This reference has already been booked (including earlier periods)."),
    "reversal": ("Die Buchung ist nicht vorhanden oder wurde bereits storniert.", "The booking is missing or already reversed."),
    "unavailable": ("Zeitkonto nicht verfügbar. Keine erneute Buchung ohne Prüfung.", "Time account unavailable. Verify before attempting another booking."),
    "source": ("Die Work-Buchung ist nicht verfügbar, hat sich geändert oder wurde bereits zugeordnet. Bitte neu auswählen.", "The Work entry is unavailable, changed or already assigned. Select again."),
    "reserved_reference": ("Work-UUIDs und Bezüge mit work: sind für geprüfte Work-Übernahmen reserviert.", "Work UUIDs and references starting with work: are reserved for verified Work imports."),
    "action": ("Ungültige Aktion.", "Invalid action."),
}


def _localized(pair):
    return pair[1] if g.language == "en" else pair[0]


def limit_request():
    """Called before the global CSRF handler parses the form."""
    if request.endpoint != "contact_audit.customer_time.account" or request.method != "POST":
        return
    if request.mimetype != "application/x-www-form-urlencoded":
        abort(415)
    if request.content_length is None or request.content_length > 16384:
        abort(413)
    request.max_content_length = min(request.max_content_length or 16384, 16384)


def _apply(ledger, contact_id, actor, root):
    form = request.form
    action = form.get("action", "")
    month = form.get("month", "")
    if action == "open":
        ledger.open_period(contact_id, month=month, allocation=form.get("allocation", ""),
                           cadence=form.get("cadence", ""), rollover=form.get("rollover", ""),
                           expected_entry_count=form.get("expected_entry_count", ""), actor=actor)
    elif action == "book":
        ledger.book(contact_id, month=month, service_date=form.get("service_date", ""),
                    duration=form.get("duration", ""), kind=form.get("kind", ""),
                    reference=form.get("reference", ""), description=form.get("description", ""), actor=actor)
    elif action == "import_work":
        if not has_feature(g.user, "projects"):
            abort(403)
        import_work_source(root, contact_id, month, form.get("work_selection", ""),
                           form.get("work_description", ""), actor)
    elif action == "reverse":
        ledger.reverse(contact_id, month=month, entry_id=form.get("entry_id", ""),
                       reason=form.get("reason", ""), actor=actor)
    else:
        raise TimeAccountError("action")


@bp.route("/<contact_id>/time-account", methods=["GET", "POST"])
@login_required
def account(contact_id: str):
    root = Path(current_app.config["DOCUMENT_ROOT"])
    actor = str(g.user["username"])
    contacts = ContactStore(root)
    try:
        contact = contacts.get(contact_id, actor)
    except ValueError:
        abort(404)
    if not contacts.can_manage_contact(contact, actor):
        abort(403)
    ledger = CustomerTimeAccountStore(root)
    error, status = "", 200
    if request.method == "POST":
        try:
            _apply(ledger, contact_id, actor, root)
        except TimeAccountError as exc:
            error = _localized(ERRORS.get(str(exc), ERRORS["unavailable"]))
            status = 503 if str(exc) == "unavailable" else 400
        except (OSError, KeyError, TypeError, AttributeError):
            error, status = _localized(ERRORS["unavailable"]), 503
        else:
            flash(_localized(("Zeitkonto gespeichert.", "Time account saved.")))
            return redirect(url_for(".account", contact_id=contact_id), code=303)
    try:
        periods = ledger.periods(contact_id)
    except TimeAccountError:
        periods, error, status = [], _localized(ERRORS["unavailable"]), 503
    active = periods[-1] if periods else None
    selected_month = request.args.get("period", active["month"] if active else "")
    selected = next((period for period in periods if period["month"] == selected_month), None)
    if periods and selected is None:
        abort(404)
    work_enabled = has_feature(g.user, "projects")
    work_rows, work_error = [], ""
    if work_enabled and selected and not selected["closed"]:
        try:
            work_rows = work_candidates(root, contact_id, selected["month"], actor)
        except (TimeAccountError, OSError, KeyError, TypeError, AttributeError):
            work_error = _localized(ERRORS["unavailable"])
    return render_template(
        "documents/customer_time_account.html", contact=contact, periods=periods, active=active,
        selected=selected, cadence_options=CADENCES, fmt=format_duration, error=error,
        form=request.form if request.method == "POST" else {}, unavailable=status == 503,
        suggested_month=next_month(active["month"]) if active else date.today().strftime("%Y-%m"),
        today=date.today().isoformat(), work_enabled=work_enabled, work_rows=work_rows, work_error=work_error,
    ), status, {"Cache-Control": "private, no-store"}
