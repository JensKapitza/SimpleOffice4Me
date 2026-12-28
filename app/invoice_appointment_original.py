"""Private current stored appointment source for the existing invoice picker."""
from contextlib import ExitStack, contextmanager
from flask import g, has_request_context, jsonify, make_response

from .access_control import has_feature
from .calendar_collections import CalendarCollections
from .calendar_store import CalendarStore
from .contact_store import ContactStore
from .db import get_db
from .finance_web_response import finance_access_denied_response, finance_session_is_current, private_finance_response
from .document_store import CONTROL_DIR
from .file_lock import exclusive_file_lock


def _calendar_feature():
    actor = get_db().execute(
        "SELECT id, username, is_admin, is_disabled, auth_version FROM user WHERE id=?",
        (g.user["id"],),
    ).fetchone()
    return finance_session_is_current() and has_feature(actor, "calendar")


def _readable_collections(root, actor):
    result = {}
    if _calendar_feature():
        for calendar in CalendarCollections(root).calendars(actor):
            result.setdefault(calendar.get("calendar_id"), set()).add(calendar.get("owner"))
    return result


def _original(event, collections):
    calendar_id = event.get("calendar_id") or "default"
    owners = collections.get(calendar_id, set())
    if not owners or (calendar_id == "default" and event.get("owner") not in owners):
        return None
    # Current stored fields only. Never return raw ICS, HTML, external credentials,
    # other participants, or infer absent values from billing text.
    fields = {"title": "title", "description": "reason", "location": "location",
              "start": "start", "end": "end"}
    return {name: event.get(key) if isinstance(event.get(key), str) else None
            for name, key in fields.items()}


def _candidate_items(root, actor, contact_id, billed):
    collections = _readable_collections(root, actor)
    items = []
    for event in CalendarStore(root).events(actor):
        billing = event.get("billing", {}) if isinstance(event.get("billing"), dict) else {}
        if event.get("contact_id") != contact_id or event.get("event_id") in billed or not billing.get("billable"):
            continue
        if event.get("status", "active") in {"cancelled", "deleted", "moved"}:
            continue
        appointment_type = str(event.get("appointment_type") or "").strip()
        description = str(billing.get("description") or "").strip()
        if not description:
            prefix = f"{appointment_type}: " if appointment_type else "Termin: "
            description = f"{prefix}{event.get('title', 'Leistung')} ({str(event.get('start', ''))[:10]})"
        item = {"source_type": "calendar_event", "source_id": event["event_id"], "event_id": event["event_id"],
                "event_start": event.get("start", ""), "appointment_type": appointment_type,
                "attendance": event.get("attendance", ""), "description": description,
                "quantity": billing.get("quantity", "1"), "net_price": billing.get("net_price", "0.00"),
                "vat_rate": billing.get("vat_rate", "19"), "currency": billing.get("currency", "EUR"),
                "category": "Termin"}
        original = _original(event, collections)
        if original is not None:
            item["original"] = original
        items.append(item)
    return sorted(items, key=lambda item: item["event_start"], reverse=True)


class AppointmentAuthorityChanged(PermissionError):
    """The current HTTP caller cannot release appointment-derived data."""


def _current_authority(root, actor, contact_id):
    """Return the calendar feature decision, or None for a stale/denied caller."""
    if not getattr(g, "user", None) or g.user["username"] != actor:
        return None
    if not finance_session_is_current(documents=True) or not ContactStore(root).can_manage(contact_id, actor):
        return None
    calendar_allowed = _calendar_feature()
    # Calendar reads may span a contact revocation; finish with fresh
    # contact authority followed by the current HTTP session check.
    if not ContactStore(root).can_manage(contact_id, actor) or not finance_session_is_current(documents=True):
        return None
    return calendar_allowed


def appointment_candidates_response(root, actor, contact_id, billed_sources):
    authority = _current_authority(root, actor, contact_id)
    if authority is None:
        return finance_access_denied_response()
    items = _candidate_items(root, actor, contact_id, billed_sources(root))
    response = jsonify({"items": items})
    if _current_authority(root, actor, contact_id) is not authority:
        return finance_access_denied_response()
    current_items = _candidate_items(root, actor, contact_id, billed_sources(root))
    if _current_authority(root, actor, contact_id) is not authority:
        return finance_access_denied_response()
    if current_items != items:
        message = "Appointments changed. Reload the selection." if g.language == "en" else "Termine wurden geändert. Bitte Auswahl neu laden."
        return private_finance_response(make_response(message, 409))
    return private_finance_response(response)

@contextmanager
def appointment_publication_guard(root):
    """Lock the actual calendar writer only from recheck through publication."""
    with ExitStack() as locked:
        def recheck(row, actor, validate):
            selected = [line for line in row.get("lines", []) if line.get("source_type") == "calendar_event"]
            if selected:
                # The caller already holds the invoice and project-billing
                # locks. Calendar operations never acquire either of them.
                locked.enter_context(exclusive_file_lock(root / CONTROL_DIR / ".calendar-write.lock"))
                validate(root, {**row, "lines": selected}, actor)
                if has_request_context() and _current_authority(root, actor, row["contact_id"]) is None:
                    raise AppointmentAuthorityChanged()
        yield recheck
