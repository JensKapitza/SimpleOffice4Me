"""Authorize the native APK's local, read-only device-source overview."""

import hashlib
import time

from flask import Blueprint, abort, current_app, g, jsonify, make_response, render_template, request

from .access_control import has_feature
from .auth import login_required
from .calendar_collections import CalendarCollections
from .android_managed_snapshot import (
    BIRTHDAYS, BIRTHDAYS_LABEL, MAX_CALENDAR_SELECTION, SnapshotChanged, calendar_page, calendar_rows,
    calendar_picker_choices, contact_page, contact_rows, principal_id,
)
from .google_drive_admin import ANDROID_USER_AGENT_TOKEN
from .android_sync_calendar_export import (
    acknowledge_calendar_export, authorize_calendar_export, review_calendar_export,
)
from .android_sync_calendar_import import apply_new_calendar_events
from .android_sync_calendar_update import apply_calendar_update, review_calendar_update
from .android_sync_contact_details_export import (
    acknowledge_contact_details, authorize_contact_details, review_contact_details,
)
from .android_sync_contact_export import (
    acknowledge_contact_export, authorize_contact_export, review_contact_export,
)
from .android_sync_common_review import apply_common, review_common
from .android_sync_contact_import import apply_new_contacts
from .android_sync_contact_update import apply_contact_update, review_contact_update
from .android_sync_preview import compare_linked
from .android_sync_review import MAX_PAYLOAD_BYTES, issue_review, prepare_batch
from .android_sync_targets import inspect_target, owned_calendar_import_targets
from .security_controls import csrf_token

bp = Blueprint("android_device_sources", __name__, url_prefix="/android/device-sources")
SOURCES = ("calendar", "contacts")


def _local_apk_request() -> bool:
    return (
        request.remote_addr == "127.0.0.1"
        and request.host == "127.0.0.1:8765"
        and not request.headers.get("Forwarded")
        and not request.headers.get("X-Forwarded-For")
        and not request.headers.get("X-Forwarded-Host")
        and not request.headers.get("X-Forwarded-Proto")
        and not request.headers.get("X-Forwarded-Prefix")
        and not request.headers.get("X-Real-IP")
        and ANDROID_USER_AGENT_TOKEN in request.user_agent.string
    )


@bp.app_context_processor
def _source_context():
    user = getattr(g, "user", None)
    return {"show_android_device_sources": (
        user is not None
        and _local_apk_request()
        and any(has_feature(user, source) for source in SOURCES)
    )}


@bp.get("/")
@login_required
def index():
    local_apk = _local_apk_request()
    allowed = [source for source in SOURCES if has_feature(g.user, source)] if local_apk else []
    if local_apk and not allowed:
        abort(403)
    choices = []
    if "calendar" in allowed:
        choices = CalendarCollections(current_app.config["DOCUMENT_ROOT"]).calendars(str(g.user["username"]))
        if "contacts" in allowed:
            choices.append({"calendar_id": BIRTHDAYS, "name": BIRTHDAYS_LABEL})
    response = make_response(render_template(
        "android/device_sources.html", sources=allowed, calendars=calendar_picker_choices(choices),
        max_calendars=MAX_CALENDAR_SELECTION,
    ))
    response.headers["Cache-Control"] = "no-store"
    return response


@bp.post("/authorize/<source>")
@login_required
def authorize(source):
    # The normal app-wide browser mutation guard checks the current session's
    # CSRF token before this handler. No source record is accepted or returned.
    if not _local_apk_request() or source not in SOURCES:
        abort(404)
    if not has_feature(g.user, source):
        abort(403)
    if (request.content_length or 0) != 0 or request.headers.get("Transfer-Encoding"):
        abort(400)
    response = make_response("", 204)
    response.headers["Cache-Control"] = "no-store"
    return response


@bp.post("/managed/<source>")
@login_required
def managed_snapshot(source):
    if not _local_apk_request() or source not in SOURCES:
        abort(404)
    if not has_feature(g.user, source):
        abort(403)
    if request.headers.get("Transfer-Encoding") or (request.content_length or 0) > 4096:
        abort(413)
    if not request.is_json or not request.content_length:
        abort(400)
    data = request.get_json(silent=True)
    if type(data) is not dict or type(data.get("calendar_ids")) is not list:
        abort(400)
    paged = set(data) == {"calendar_ids", "offset", "revision"}
    if not paged and set(data) != {"calendar_ids"}:
        abort(400)
    selected = data["calendar_ids"]
    if len(selected) > MAX_CALENDAR_SELECTION or any(type(i) is not str or len(i) > 63 for i in selected) or (source == "contacts" and selected):
        abort(400)
    root = current_app.config["DOCUMENT_ROOT"]
    actor = str(g.user["username"])
    principal = principal_id(g.user)
    try:
        if paged and source == "contacts":
            result = contact_page(root, actor, principal, data["offset"], data["revision"])
        elif paged:
            result = calendar_page(root, actor, principal, selected, has_feature(g.user, "contacts"),
                                   data["offset"], data["revision"])
        else:
            rows = (contact_rows(root, actor) if source == "contacts" else
                    calendar_rows(root, actor, selected, has_feature(g.user, "contacts")))
            result = {"principal": principal, "rows": rows}
    except SnapshotChanged:
        abort(409)
    except OverflowError:
        abort(413)
    except (ValueError, KeyError):
        abort(422)
    response = jsonify(result)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@bp.post("/import-targets/calendar")
@login_required
def calendar_import_targets():
    """Native chooser: metadata only, for the current authenticated owner."""
    if not _local_apk_request():
        abort(404)
    if not has_feature(g.user, "calendar"):
        abort(403)
    if (request.content_length or 0) != 0 or request.headers.get("Transfer-Encoding"):
        abort(400)
    try:
        targets = owned_calendar_import_targets(current_app.config["DOCUMENT_ROOT"], str(g.user["username"]))
    except OverflowError:
        abort(413)
    except ValueError:
        abort(409)
    response = jsonify(calendars=targets)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@bp.post("/import-review/<source>")
@login_required
def import_review(source):
    """Preview a bounded foreground import, without returning or saving record data."""
    if not _local_apk_request() or source not in SOURCES:
        abort(404)
    if not has_feature(g.user, source):
        abort(403)
    length = request.content_length
    if request.headers.get("Transfer-Encoding") or (length or 0) > MAX_PAYLOAD_BYTES:
        abort(413)
    if not request.is_json or not length:
        abort(400)
    try:
        batch = prepare_batch(source, request.get_json(silent=True), allow_series=True)
    except (ValueError, TypeError, RecursionError):
        abort(422)
    actor = str(g.user["username"])
    principal = principal_id(g.user)
    try:
        label, linked, revision = inspect_target(current_app.config["DOCUMENT_ROOT"], actor, principal, batch)
    except PermissionError:
        abort(403)
    except (KeyError, ValueError):
        abort(409)
    key, session = _review_session()
    token = issue_review(key, batch, actor=principal, session=session, target_revision=revision, now=int(time.time()))
    response = jsonify(review=token, target=label, linked=linked, new=len(batch.rows) - linked)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@bp.post("/compare/<source>")
@login_required
def compare_import(source):
    """Native two-way comparison preview, without consent tokens or writes."""
    if not _local_apk_request() or source not in SOURCES:
        abort(404)
    if not has_feature(g.user, source):
        abort(403)
    length = request.content_length
    if request.headers.get("Transfer-Encoding") or (length or 0) > MAX_PAYLOAD_BYTES:
        abort(413)
    if not request.is_json or not length:
        abort(400)
    try:
        batch = prepare_batch(source, request.get_json(silent=True), allow_series=True)
    except (ValueError, TypeError, RecursionError):
        abort(422)
    key, _ = _review_session()
    try:
        rows = compare_linked(current_app.config["DOCUMENT_ROOT"], str(g.user["username"]), principal_id(g.user), key, batch)
    except PermissionError:
        abort(403)
    except (KeyError, ValueError):
        abort(409)
    response = jsonify(rows=rows)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _review_session():
    key = current_app.secret_key
    return (key.encode() if isinstance(key, str) else key,
            hashlib.sha256(csrf_token().encode()).hexdigest())


@bp.post("/import-commit/<source>")
@login_required
def import_commit(source):
    """Commit a confirmed new-only batch; never consumes an implicit preview."""
    if not _local_apk_request() or source not in SOURCES:
        abort(404)
    if not has_feature(g.user, source):
        abort(403)
    length = request.content_length
    if request.headers.get("Transfer-Encoding") or (length or 0) > MAX_PAYLOAD_BYTES:
        abort(413)
    if not request.is_json or not length:
        abort(400)
    try:
        submitted = request.get_json(silent=True)
        if type(submitted) is not dict or set(submitted) != {"review", "batch"}:
            abort(400)
        batch = prepare_batch(source, submitted["batch"], allow_series=True)
    except (ValueError, TypeError, RecursionError):
        abort(422)
    key, session = _review_session()
    try:
        apply = apply_new_contacts if source == "contacts" else apply_new_calendar_events
        created = apply(
            current_app.config["DOCUMENT_ROOT"], str(g.user["username"]), principal_id(g.user),
            session, key, batch, submitted["review"],
        )
    except PermissionError:
        abort(403)
    except (KeyError, ValueError):
        abort(409)
    except OSError:
        abort(503)
    response = jsonify(created=created, unchanged=len(batch.rows) - created)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


_UPDATE_SOURCE = {"contact": "contacts", "calendar": "calendar"}


def _device_update_request(source, *, commit, observed=False):
    if not _local_apk_request() or source not in _UPDATE_SOURCE:
        abort(404)
    source = _UPDATE_SOURCE[source]
    if not has_feature(g.user, source):
        abort(403)
    length = request.content_length
    if request.headers.get("Transfer-Encoding") or (length or 0) > MAX_PAYLOAD_BYTES:
        abort(413)
    if not request.is_json or not length:
        abort(400)
    try:
        submitted = request.get_json(silent=True)
        keys = {"review", "batch", "observed"} if observed else {"review", "batch"}
        if commit and (type(submitted) is not dict or set(submitted) != keys):
            abort(400)
        batch = prepare_batch(source, submitted["batch"] if commit else submitted)
        if len(batch.rows) != 1:
            abort(422)
        receipt = prepare_batch(source, {**submitted["batch"], "rows": [submitted["observed"]]}).rows[0] if observed else None
    except (ValueError, TypeError, RecursionError):
        abort(422)
    key, session = _review_session()
    args = (current_app.config["DOCUMENT_ROOT"], str(g.user["username"]), principal_id(g.user), session, key, batch)
    return args, submitted["review"] if commit else None, receipt


def _device_update_response(**value):
    response = jsonify(**value)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@bp.post("/<source>-update-review")
@login_required
def device_update_review(source):
    args, _, _ = _device_update_request(source, commit=False)
    review = review_contact_update if source == "contact" else review_calendar_update
    try:
        token, fields = review(*args)
    except PermissionError:
        abort(403)
    except (KeyError, ValueError):
        abort(409)
    return _device_update_response(review=token, fields=fields)


@bp.post("/<source>-update-commit")
@login_required
def device_update_commit(source):
    args, token, _ = _device_update_request(source, commit=True)
    apply = apply_contact_update if source == "contact" else apply_calendar_update
    try:
        fields = apply(*args, token)
    except PermissionError:
        abort(403)
    except (KeyError, ValueError):
        abort(409)
    except OSError:
        abort(503)
    return _device_update_response(updated=1, fields=fields)


@bp.post("/contact-birthday-export/<step>", defaults={"resolve": False})
@bp.post("/contact-birthday-conflict-export/<step>", defaults={"resolve": True})
@login_required
def device_contact_birthday_export(step, resolve):
    if step not in ("review", "authorize", "acknowledge"):
        abort(404)
    args, token, receipt = _device_update_request("contact", commit=step != "review", observed=step == "acknowledge")
    try:
        if step == "review":
            token, birthday = review_contact_export(*args, resolve=resolve)
            return _device_update_response(review=token, birthday=birthday)
        if step == "authorize":
            return _device_update_response(birthday=authorize_contact_export(*args, token, resolve=resolve))
        acknowledge_contact_export(*args, token, receipt, resolve=resolve)
    except PermissionError:
        abort(403)
    except (KeyError, ValueError):
        abort(409)
    except OSError:
        abort(503)
    return _device_update_response(acknowledged=1)



@bp.post("/contact-details-export/<step>")
@login_required
def device_contact_details_export(step):
    if step not in ("review", "authorize", "acknowledge"):
        abort(404)
    args, token, receipt = _device_update_request("contact", commit=step != "review", observed=step == "acknowledge")
    try:
        if step == "review":
            token, additions = review_contact_details(*args)
            return _device_update_response(review=token, additions=additions)
        if step == "authorize":
            return _device_update_response(additions=authorize_contact_details(*args, token))
        acknowledge_contact_details(*args, token, receipt)
    except PermissionError:
        abort(403)
    except (KeyError, ValueError):
        abort(409)
    except OSError:
        abort(503)
    return _device_update_response(acknowledged=1)


@bp.post("/contact-birthday-conflict-import/<step>")
@login_required
def device_contact_birthday_conflict_import(step):
    if step not in ("review", "commit"):
        abort(404)
    args, token, _ = _device_update_request("contact", commit=step == "commit")
    try:
        if step == "review":
            token, fields, birthday = review_contact_update(*args, resolve=True)
            return _device_update_response(review=token, fields=fields, birthday=birthday)
        fields = apply_contact_update(*args, token, resolve=True)
    except PermissionError:
        abort(403)
    except (KeyError, ValueError):
        abort(409)
    except OSError:
        abort(503)
    return _device_update_response(updated=1, fields=fields)


@bp.post("/calendar-local-export/<step>")
@login_required
def device_calendar_local_export(step):
    if step not in ("review", "authorize", "acknowledge"):
        abort(404)
    args, token, receipt = _device_update_request("calendar", commit=step != "review", observed=step == "acknowledge")
    try:
        if step == "review":
            token, fields = review_calendar_export(*args)
            return _device_update_response(review=token, changes=fields)
        if step == "authorize":
            return _device_update_response(changes=authorize_calendar_export(*args, token))
        acknowledge_calendar_export(*args, token, receipt)
    except PermissionError:
        abort(403)
    except (KeyError, ValueError):
        abort(409)
    except OSError:
        abort(503)
    return _device_update_response(acknowledged=1)


@bp.post("/<source>-common/<step>")
@login_required
def device_confirm_common(source, step):
    if step not in ("review", "commit"):
        abort(404)
    args, token, _ = _device_update_request(source, commit=step == "commit")
    try:
        if step == "review":
            return _device_update_response(review=review_common(*args))
        apply_common(*args, token)
    except PermissionError:
        abort(403)
    except (KeyError, ValueError):
        abort(409)
    except OSError:
        abort(503)
    return _device_update_response(acknowledged=1)
