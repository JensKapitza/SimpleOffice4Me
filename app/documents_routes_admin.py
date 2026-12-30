"""Document HTTP route group extracted from app.documents."""
from __future__ import annotations

from .documents_core import *  # noqa: F401,F403
from .chat_store import ChatStore
from .translations import translate

@bp.post("/calendar/<event_id>/invite-email")
@login_required
def send_calendar_invitation(event_id: str):
    actor = str(g.user["username"])
    recipient = request.form.get("recipient", "").strip()
    try:
        event = next(item for item in _calendar().events(actor) if item.get("event_id") == event_id)
        if not _calendar()._can_edit(event, actor):
            raise PermissionError("Für diesen Termin fehlt das Bearbeitungsrecht.")
        store = _mail()
        account_id = request.form.get("account_id", "")
        account = store.smtp_account(actor, account_id, request.form.get("smtp_password", ""))
        calendar_data = _itip().export(event_id, actor, "REQUEST", recipient, "", str(g.user["email"] or account.get("smtp_from", "")))
        result = SmtpSubmission(store).send(
            actor, account, recipient, f"Termineinladung: {event.get('title', 'Termin')}",
            request.form.get("body", "Bitte den beigefügten Termin prüfen."), calendar_data,
            account_id=account_id,
        )
        flash(translate(g.language, "docadmin.invite.sent").format(recipients=result['recipients']))
    except StopIteration:
        flash(translate(g.language, "docadmin.appointment.missing"))
    except Exception as exc:
        current_app.logger.warning("Calendar invitation submission failed for %s: %s", actor, type(exc).__name__)
        flash(translate(g.language, "docadmin.invite.failed").format(exc=exc))
    return redirect(url_for("documents.calendar") + "#scheduling")


@bp.post("/calendar/google/preview")
@login_required
def preview_google_calendar_sync():
    actor = str(g.user["username"])
    try:
        status = _google_calendar().status(actor)
        _calendars().get(status["target_calendar_id"], actor, write=True)
        result = _google_calendar().synchronize(actor, apply=False)
        flash(translate(g.language, "docadmin.google.preview").format(received=result['received'], applicable=result['applicable'], conflicts=len(result['conflicts'])))
    except (GoogleCalendarError, ValueError) as exc:
        flash(translate(g.language, "docadmin.google.check.failed").format(exc=exc))
    return redirect(url_for("documents.calendar") + "#google-calendar-sync")


@bp.post("/calendar/google/sync")
@login_required
def apply_google_calendar_sync():
    actor = str(g.user["username"])
    try:
        status = _google_calendar().status(actor)
        _calendars().get(status["target_calendar_id"], actor, write=True)
        result = _google_calendar().synchronize(actor, apply=True)
        if result["conflicts"]:
            flash(translate(g.language, "docadmin.google.sync.conflicts").format(applied=result['applied'], conflicts=len(result['conflicts'])))
        else:
            flash(translate(g.language, "docadmin.google.sync.clean").format(applied=result['applied']))
    except (GoogleCalendarError, ValueError) as exc:
        flash(translate(g.language, "docadmin.google.unchanged").format(exc=exc))
    return redirect(url_for("documents.calendar") + "#google-calendar-sync")


@bp.post("/calendar/google/conflicts/<strategy>")
@login_required
def resolve_google_calendar_conflicts(strategy: str):
    actor = str(g.user["username"])
    try:
        status = _google_calendar().status(actor)
        _calendars().get(status["target_calendar_id"], actor, write=True)
        result = _google_calendar().synchronize(actor, apply=True, conflict_policy=strategy)
        flash(translate(g.language, "docadmin.google.resolved").format(applied=result['applied'], kept=result['kept_local']))
    except (GoogleCalendarError, ValueError) as exc:
        flash(translate(g.language, "docadmin.google.resolve.failed").format(exc=exc))
    return redirect(url_for("documents.calendar") + "#google-calendar-sync")


@bp.post("/calendar/google/automatic")
@login_required
def google_calendar_automatic():
    action = request.form.get("action", "")
    if action not in {"enable", "disable"}:
        abort(400)
    en = g.language == "en"
    try:
        _google_calendar().automatic.configure(str(g.user["username"]), int(g.user["id"]), action == "enable")
    except (ValueError, OSError):
        flash("Automatic Google Calendar sync could not be configured." if en else
              "Der automatische Google-Kalender-Abgleich konnte nicht eingerichtet werden.")
    else:
        flash("Automatic Google Calendar sync setting saved." if en else
              "Einstellung für den automatischen Google-Kalender-Abgleich gespeichert.")
    return redirect(url_for("documents.calendar", _anchor="google-calendar-sync"), code=303)


@bp.post("/calendar/google/reset")
@login_required
def reset_google_calendar_sync():
    try:
        _google_calendar().disable(str(g.user["username"]))
    except (GoogleCalendarError, OSError):
        flash("Google Calendar sync is running; please retry." if g.language == "en" else
              "Der Google-Kalender-Abgleich läuft gerade. Bitte erneut versuchen.")
    else:
        flash(translate(g.language, "docadmin.google.state.removed"))
    return redirect(url_for("documents.calendar") + "#google-calendar-sync")


@bp.post("/calendar/scheduling/import")
@login_required
def import_itip_message():
    uploaded = request.files.get("itip_file")
    try:
        if uploaded is None or not uploaded.filename:
            raise ValueError("Bitte eine iTIP-/ICS-Datei auswählen.")
        payload = uploaded.stream.read(MAX_MESSAGE_BYTES + 1)
        if len(payload) > MAX_MESSAGE_BYTES:
            raise ValueError("iTIP message exceeds 1 MiB")
        message = _itip().receive(payload.decode("utf-8-sig"), str(g.user["username"]), "file-import")
        flash(translate(g.language, "docadmin.msg.held").format(method=message['method']))
    except (UnicodeDecodeError, ValueError) as exc:
        flash(translate(g.language, "docadmin.msg.rejected").format(exc=exc))
    return redirect(url_for("documents.calendar") + "#scheduling")


@bp.post("/calendar/scheduling/<message_id>/apply")
@login_required
def apply_itip_message(message_id: str):
    try:
        _itip().apply(message_id, str(g.user["username"]), request.form.get("calendar_id", "default"))
        flash(translate(g.language, "docadmin.msg.applied"))
    except (ItipConflict, ValueError) as exc:
        flash(translate(g.language, "docadmin.msg.apply.failed").format(exc=exc))
    return redirect(url_for("documents.calendar") + "#scheduling")


@bp.post("/calendar/scheduling/<message_id>/reject")
@login_required
def reject_itip_message(message_id: str):
    try:
        _itip().reject(message_id, str(g.user["username"]), request.form.get("reason", ""))
        flash(translate(g.language, "docadmin.msg.declined"))
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("documents.calendar") + "#scheduling")


@bp.get("/calendar/<event_id>/scheduling.ics")
@login_required
def export_itip_message(event_id: str):
    method = request.args.get("method", "REQUEST")
    try:
        payload = _itip().export(event_id, str(g.user["username"]), method, request.args.get("attendee", ""), request.args.get("partstat", ""), str(g.user["email"] or ""))
    except ValueError:
        return Response("calendar export is not permitted", 403, {"Content-Type": "text/plain; charset=utf-8"})
    # This is an in-memory calendar payload, not a filesystem path. Avoid
    # send_file so user-derived event content never reaches a path sink; keep
    # the download header constant as well.
    response = Response(payload, content_type="text/calendar; charset=utf-8")
    response.headers["Content-Disposition"] = 'attachment; filename="termin.ics"'
    return response


@bp.post("/calendar/scheduling/access")
@login_required
def update_caldav_scheduling_access():
    actor = str(g.user["username"])
    users = {str(row["username"]) for row in get_db().execute("SELECT username FROM user").fetchall()}
    try:
        _scheduling_access().update(
            actor,
            request.form.get("enabled") == "1",
            [username for username in users if request.form.get(f"messages_{username}") == "1"],
            [username for username in users if request.form.get(f"freebusy_{username}") == "1"],
            users,
        )
        flash(translate(g.language, "docadmin.caldav.saved"))
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("documents.calendar") + "#scheduling-access")


@bp.post("/calendar/caldav")
@login_required
def activate_caldav():
    actor = str(g.user["username"])
    try:
        _calendars().activate(actor, request.form.get("password", ""), actor)
        flash(translate(g.language, "docadmin.caldav.enabled").format(url=url_for('caldav.endpoint', path='', _external=True)))
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("documents.calendar") + "#caldav")


@bp.post("/calendar/collections")
@login_required
def create_calendar_collection():
    actor = str(g.user["username"])
    try:
        _calendars().create(request.form.get("name", ""), actor, request.form.get("color", "#2563eb"), request.form.get("timezone", "Europe/Berlin"), request.form.get("description", ""))
        flash(translate(g.language, "docadmin.calendar.created"))
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("documents.calendar") + "#caldav")


@bp.post("/calendar/collections/<calendar_id>/sharing")
@login_required
def share_calendar_collection(calendar_id: str):
    actor = str(g.user["username"]); valid_users = {row["username"] for row in get_db().execute("SELECT username FROM user").fetchall()}
    try:
        _calendars().update_sharing(calendar_id, {user: request.form.get(f"access_{user}", "") for user in valid_users}, actor)
        flash(translate(g.language, "docadmin.calendar.shares.saved"))
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("documents.calendar") + "#caldav")


@bp.get("/calendar/export.ics")
@login_required
def export_calendar():
    payload = _calendar().export_ics(str(g.user["username"])).encode("utf-8")
    return send_file(io.BytesIO(payload), as_attachment=True, download_name="simpleoffice-kalender.ics", mimetype="text/calendar; charset=utf-8")


@bp.post("/calendar/import")
@login_required
def import_calendar():
    uploaded = request.files.get("calendar_file")
    if uploaded is None or not uploaded.filename:
        flash(translate(g.language, "docadmin.ics.select"))
        return redirect(url_for("documents.calendar"))
    try:
        payload = uploaded.stream.read(MAX_PREVIEW_BYTES + 1)
        if len(payload) > MAX_PREVIEW_BYTES:
            raise ValueError("calendar import exceeds 1 MiB")
        imported = _calendar().import_ics(
            payload.decode("utf-8-sig"), str(g.user["username"]),
            calendar_id=request.form.get("calendar_id", "default"),
        )
        flash(translate(g.language, "docadmin.ics.imported").format(imported=imported))
    except (UnicodeDecodeError, ValueError) as exc:
        flash(translate(g.language, "docadmin.ics.import.failed").format(exc=exc))
    return redirect(url_for("documents.calendar"))


@bp.post("/calendar/import/preview")
@login_required
def preview_calendar_import():
    uploaded = request.files.get("calendar_file")
    if uploaded is None or not uploaded.filename:
        flash(translate(g.language, "docadmin.ics.select"))
        return redirect(url_for("documents.calendar") + "#calendar-import")
    try:
        payload = uploaded.stream.read(MAX_PREVIEW_BYTES + 1)
        if len(payload) > MAX_PREVIEW_BYTES:
            raise ValueError(f"iCalendar preview is limited to {MAX_PREVIEW_BYTES // 1024} KiB")
        actor = str(g.user["username"])
        target = _calendars().get(request.form.get("calendar_id", "default"), actor, write=True)
        if target.get("owner") != actor:
            raise ValueError("calendar migration requires the target owner")
        preview = preview_ics(payload.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as exc:
        flash(translate(g.language, "docadmin.ics.preview.failed").format(exc=exc))
        return redirect(url_for("documents.calendar") + "#calendar-import")
    return render_template(
        "documents/calendar_import_preview.html",
        preview=preview,
        filename=uploaded.filename,
        target_calendar=target["name"],
    )


_SIMPLEOFFICE_VIDEO_CHAT_LABEL = "SimpleOffice Videochat"

def _has_simpleoffice_video_chat(event: dict) -> bool:
    return any(
        str(item.get("label") or "") == _SIMPLEOFFICE_VIDEO_CHAT_LABEL
        and "/chat/rooms/" in str(item.get("uri") or "")
        for item in (event.get("conferences") or [])
        if isinstance(item, dict)
    )


def _requested_video_chat_users(actor: str, owner: str = "") -> list[str]:
    active = {
        str(row["username"])
        for row in get_db().execute(
            "SELECT username FROM user WHERE is_disabled=0"
        ).fetchall()
    }
    selected = {
        str(value).strip()
        for value in request.form.getlist("video_chat_users")
        if str(value).strip()
    }
    if selected - active:
        raise ValueError("Unbekannter lokaler Videochat-Teilnehmer.")
    owner = str(owner or "").strip()
    if owner and owner in active and owner != actor:
        selected.add(owner)
    selected.discard(actor)
    if not selected:
        raise ValueError(
            "Für einen SimpleOffice-Videochat mindestens einen weiteren lokalen Benutzer auswählen."
        )
    return sorted(selected, key=str.casefold)


def _attach_simpleoffice_video_chat(event: dict, actor: str, participants: list[str]) -> dict:
    if _has_simpleoffice_video_chat(event):
        return event
    conferences = list(event.get("conferences") or [])
    if len(conferences) >= 8:
        raise ValueError("Für diesen Termin sind bereits acht Konferenzzugänge hinterlegt.")
    room = ChatStore(current_app.config["DOCUMENT_ROOT"]).create_room(
        f"Termin: {event.get('title') or 'Videochat'}"[:200],
        actor,
        participants,
    )
    conference = {
        "uri": url_for("chat.room", room_id=room["room_id"], _external=True),
        "label": _SIMPLEOFFICE_VIDEO_CHAT_LABEL,
        "features": ["audio", "chat", "video"],
    }
    return _calendar().update(
        event["event_id"],
        event["title"],
        event.get("reason", ""),
        event["start"],
        event.get("end", ""),
        event.get("contact_id") or "",
        actor,
        event.get("visibility", "private"),
        event.get("public_notice", ""),
        list(event.get("tags") or []),
        event.get("calendar_id", "default"),
        {"conferences": [*conferences, conference]},
    )


@bp.post("/calendar")
@login_required
def add_calendar_event():
    actor = str(g.user["username"])
    owner = request.form.get("owner", actor).strip() or actor
    valid_users = {row["username"] for row in get_db().execute("SELECT username FROM user").fetchall()}
    try:
        if owner not in valid_users:
            raise ValueError("unknown owner")
        calendar_id = request.form.get("calendar_id", "default")
        _calendars().get(calendar_id, actor, write=True)
        metadata = {**_calendar_metadata(), "description_html": request.form.get("description_html", ""), "description_format": request.form.get("description_format", "text")}
        create_video_chat = request.form.get("create_video_chat") == "1"
        video_chat_users = _requested_video_chat_users(actor, owner) if create_video_chat else []
        if create_video_chat and len(metadata.get("conferences") or []) >= 8:
            raise ValueError("Für diesen Termin sind bereits acht Konferenzzugänge hinterlegt.")
        event = _calendar().add(request.form.get("title", ""), request.form.get("reason", ""), request.form.get("start", ""), request.form.get("end", ""), request.form.get("contact_id", ""), actor, request.form.get("visibility", "private"), request.form.get("public_notice", ""), _calendar_tags(), owner, calendar_id, metadata)
        if request.form.get("rrule", "").strip() or request.form.get("rdates", "").strip():
            event = _calendar().set_recurrence(event["event_id"], {"rrule": request.form.get("rrule", ""), "rdates": request.form.get("rdates", "").splitlines(), "exdates": request.form.get("exdates", "").splitlines(), "timezone": request.form.get("recurrence_timezone", "Europe/Berlin")}, actor, event.get("updated_at", ""))
        if create_video_chat:
            event = _attach_simpleoffice_video_chat(event, actor, video_chat_users)
        _calendars().record_event_move(event, calendar_id, actor)
        flash(translate(g.language, "docadmin.event.saved.video") if create_video_chat else translate(g.language, "docadmin.event.saved"))
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("documents.calendar"))


@bp.post("/calendar/<event_id>")
@login_required
def update_calendar_event(event_id: str):
    try:
        actor = str(g.user["username"]); calendar_id = request.form.get("calendar_id", "")
        if calendar_id: _calendars().get(calendar_id, actor, write=True)
        previous = _calendar().get(event_id, actor)
        source_calendar_id = previous.get("calendar_id") or "default"
        metadata = {**_calendar_metadata(), "description_html": request.form.get("description_html", ""), "description_format": request.form.get("description_format", "text")}
        create_video_chat = request.form.get("create_video_chat") == "1" and not _has_simpleoffice_video_chat(previous)
        video_chat_users = _requested_video_chat_users(actor, previous.get("owner", "")) if create_video_chat else []
        if create_video_chat and len(metadata.get("conferences") or []) >= 8:
            raise ValueError("Für diesen Termin sind bereits acht Konferenzzugänge hinterlegt.")
        tags = (_calendar_tags() if any(f"{visibility}_tags" in request.form
                                       for visibility in ("private", "family", "external")) else None)
        event = _calendar().update(event_id, request.form.get("title", ""), request.form.get("reason", ""), request.form.get("start", ""), request.form.get("end", ""), request.form.get("contact_id", ""), actor, request.form.get("visibility", "private"), request.form.get("public_notice", ""), tags, calendar_id, metadata)
        if create_video_chat:
            event = _attach_simpleoffice_video_chat(event, actor, video_chat_users)
        _calendars().record_event_move(event, source_calendar_id, actor)
        flash(translate(g.language, "docadmin.event.changed.video") if create_video_chat else translate(g.language, "docadmin.event.changed"))
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("documents.calendar"))


@bp.post("/calendar/<event_id>/participants")
@login_required
def update_calendar_participants(event_id: str):
    participants = []
    try:
        for line in request.form.get("participants", "").splitlines():
            if not line.strip(): continue
            email, name, role, status, rsvp = (line.split("|") + ["", "", "", "", ""])[:5]
            participants.append({"email": email.strip(), "name": name.strip(), "role": role.strip() or "required", "status": status.strip() or "needs-action", "rsvp": rsvp.strip().lower() in {"1", "true", "ja", "yes"}})
        _calendar().set_participants(event_id, participants, str(g.user["username"]))
        flash(translate(g.language, "docadmin.attendees.saved"))
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("documents.calendar") + f"#event-{event_id}")


@bp.post("/calendar/<event_id>/recurrence")
@login_required
def update_calendar_recurrence(event_id: str):
    actor = str(g.user["username"])
    try:
        previous = _calendar().get(event_id, actor); calendar_id = previous.get("calendar_id") or "default"
        event = _calendar().set_recurrence(event_id, {"rrule": request.form.get("rrule", ""), "rdates": request.form.get("rdates", "").splitlines(), "exdates": request.form.get("exdates", "").splitlines(), "timezone": request.form.get("recurrence_timezone", "")}, actor, request.form.get("expected_updated_at", ""))
        _calendars().record_event_move(event, calendar_id, actor)
        flash(translate(g.language, "docadmin.series.saved"))
    except ValueError as exc:
        flash(translate(g.language, "docadmin.series.failed").format(exc=exc))
    return redirect(url_for("documents.calendar") + f"#event-{event_id}")


@bp.post("/calendar/<event_id>/occurrence")
@login_required
def update_calendar_occurrence(event_id: str):
    actor = str(g.user["username"])
    try:
        previous = _calendar().get(event_id, actor); calendar_id = previous.get("calendar_id") or "default"
        event = _calendar().set_occurrence_exception(event_id, request.form.get("recurrence_id", ""), actor, status=request.form.get("occurrence_status", "active"), start=request.form.get("occurrence_start", ""), end=request.form.get("occurrence_end", ""), title=request.form.get("occurrence_title", ""), reason=request.form.get("occurrence_reason", ""), expected_updated_at=request.form.get("expected_updated_at", ""))
        _calendars().record_event_move(event, calendar_id, actor)
        flash(translate(g.language, "docadmin.instance.changed"))
    except ValueError as exc:
        flash(translate(g.language, "docadmin.instance.failed").format(exc=exc))
    return redirect(url_for("documents.calendar") + f"#event-{event_id}")


@bp.post("/calendar/<event_id>/alarms")
@login_required
def add_calendar_alarm(event_id: str):
    actor = str(g.user["username"])
    try:
        previous = _calendar().get(event_id, actor)
        minutes = int(request.form.get("minutes", "15"))
        if not 0 <= minutes <= 527040:
            raise ValueError("Erinnerungsabstand muss zwischen 0 und 527040 Minuten liegen.")
        direction = request.form.get("direction", "before")
        related = request.form.get("related", "start")
        if direction not in {"before", "after"} or related not in {"start", "end"}:
            raise ValueError("Ungültiger Erinnerungsbezug.")
        alarms = list(previous.get("alarms", []))
        alarms.append({"action": "DISPLAY", "description": request.form.get("description", "").strip() or previous.get("title", "Erinnerung"), "trigger": {"kind": "relative", "seconds": minutes * 60 * (-1 if direction == "before" else 1), "related": related}})
        event = _calendar().set_alarms(event_id, alarms, actor, request.form.get("expected_updated_at", ""))
        _calendars().record_event_move(event, previous.get("calendar_id") or "default", actor)
        flash(translate(g.language, "docadmin.reminder.saved"))
    except (TypeError, ValueError) as exc:
        flash(translate(g.language, "docadmin.reminder.failed").format(exc=exc))
    return redirect(url_for("documents.calendar") + "#reminders")


@bp.post("/calendar/<event_id>/alarms/delete")
@login_required
def delete_calendar_alarm(event_id: str):
    actor = str(g.user["username"])
    try:
        previous = _calendar().get(event_id, actor); alarm_uid = request.form.get("alarm_uid", "")
        alarms = [item for item in previous.get("alarms", []) if item.get("uid") != alarm_uid]
        if len(alarms) == len(previous.get("alarms", [])):
            raise ValueError("Unbekannte Kalendererinnerung.")
        event = _calendar().set_alarms(event_id, alarms, actor, request.form.get("expected_updated_at", ""))
        _calendars().record_event_move(event, previous.get("calendar_id") or "default", actor)
        flash(translate(g.language, "docadmin.reminder.removed"))
    except ValueError as exc:
        flash(translate(g.language, "docadmin.reminder.remove.failed").format(exc=exc))
    return redirect(url_for("documents.calendar") + "#reminders")


@bp.post("/calendar/<event_id>/alarms/acknowledge")
@login_required
def acknowledge_calendar_alarm(event_id: str):
    actor = str(g.user["username"])
    try:
        previous = _calendar().get(event_id, actor)
        event = _calendar().acknowledge_alarm(event_id, request.form.get("alarm_uid", ""), actor)
        _calendars().record_event_move(event, previous.get("calendar_id") or "default", actor)
        flash(translate(g.language, "docadmin.reminder.confirmed"))
    except ValueError as exc:
        flash(translate(g.language, "docadmin.reminder.confirm.failed").format(exc=exc))
    return redirect(url_for("documents.calendar") + "#reminders")


@bp.post("/calendar/<event_id>/alarms/snooze")
@login_required
def snooze_calendar_alarm(event_id: str):
    actor = str(g.user["username"])
    try:
        previous = _calendar().get(event_id, actor)
        event = _calendar().snooze_alarm(event_id, request.form.get("alarm_uid", ""), actor, int(request.form.get("minutes", "10")))
        _calendars().record_event_move(event, previous.get("calendar_id") or "default", actor)
        flash(translate(g.language, "docadmin.reminder.moved"))
    except (TypeError, ValueError) as exc:
        flash(translate(g.language, "docadmin.reminder.move.failed").format(exc=exc))
    return redirect(url_for("documents.calendar") + "#reminders")


@bp.get("/calendar/reminders.json")
@login_required
def calendar_reminders_json():
    now = datetime.now(timezone.utc)
    try:
        lower = datetime.fromisoformat(request.args.get("from", "").replace("Z", "+00:00")) if request.args.get("from") else now - timedelta(hours=12)
        upper = datetime.fromisoformat(request.args.get("to", "").replace("Z", "+00:00")) if request.args.get("to") else now + timedelta(days=7)
        rows = _calendar().due_alarms(str(g.user["username"]), lower, upper, request.args.get("calendar_id", ""))
        return Response(json.dumps({"generated_at": now.isoformat(timespec="seconds"), "reminders": rows}, ensure_ascii=False), mimetype="application/json")
    except ValueError as exc:
        return Response(json.dumps({"error": str(exc)}, ensure_ascii=False), 400, mimetype="application/json")


@bp.post("/calendar/<event_id>/delete")
@login_required
def delete_calendar_event(event_id: str):
    try:
        actor = str(g.user["username"])
        previous = _calendar().get(event_id, actor)
        calendar_id = previous.get("calendar_id") or "default"
        _calendars().get(calendar_id, actor, write=True)
        result = _calendar().delete(event_id, actor)
        event = _calendar().get(event_id, actor)
        if result == "deleted":
            _calendars().record_event_delete(event, actor)
        else:
            _calendars().record_event_move(event, calendar_id, actor)
        flash(translate(g.language, "docadmin.series.truncated") if result == "series_truncated" else translate(g.language, "docadmin.event.deleted"))
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("documents.calendar"))


@bp.post("/calendar/<event_id>/restore")
@login_required
def restore_calendar_event(event_id: str):
    actor = str(g.user["username"])
    try:
        previous = _calendar().get(event_id, actor)
        calendar_id = previous.get("calendar_id") or "default"
        _calendars().get(calendar_id, actor, write=True)
        event = _calendar().restore_deleted(event_id, actor)
        _calendars().record_event_move(event, calendar_id, actor)
        flash(translate(g.language, "docadmin.event.restored"))
    except ValueError as exc:
        flash(translate(g.language, "docadmin.event.restore.failed").format(exc=exc))
    return redirect(url_for("documents.calendar") + "#deleted-calendar-events")


@bp.post("/calendar/<event_id>/sharing")
@login_required
def share_calendar_event(event_id: str):
    actor = str(g.user["username"])
    valid_users = {row["username"] for row in get_db().execute("SELECT username FROM user").fetchall()}
    permissions = {username: request.form.get(f"access_{username}", "") for username in valid_users}
    unknown = sorted(set(request.form.getlist("users")) - valid_users)
    try:
        if unknown:
            raise ValueError(f"unknown users: {', '.join(unknown)}")
        _calendar().share(event_id, permissions, actor)
        flash(translate(g.language, "docadmin.rights.saved"))
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("documents.calendar") + f"#event-{event_id}")


@bp.get("/calendar/published/<audience>")
def published_calendar(audience: str):
    try:
        return render_template("documents/published_calendar.html", audience=audience, events=_calendar().visible_events(audience))
    except ValueError:
        abort(404)


@bp.post("/calendar/booking-settings")
@login_required
def save_booking_settings():
    try:
        _calendar().save_booking_settings(request.form.get("enabled") == "1", int(request.form.get("duration_minutes", "60")), request.form.get("start_time", "09:00"), request.form.get("end_time", "17:00"), str(g.user["username"]), request.form.get("timezone", "Europe/Berlin"))
        flash(translate(g.language, "docadmin.booking.settings.saved"))
    except (TypeError, ValueError) as exc:
        flash(str(exc))
    return redirect(url_for("documents.calendar"))


@bp.post("/calendar/bookings/<event_id>/confirm")
@login_required
def confirm_booking(event_id: str):
    try:
        event = _calendar().confirm_booking(event_id, str(g.user["username"]))
        if event.get("confirmation_delivery", {}).get("status") == "sent":
            flash(translate(g.language, "docadmin.booking.confirmed.mail"))
        else:
            flash(translate(g.language, "docadmin.booking.confirmed.blocked"))
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("documents.calendar"))


@bp.get("/calendar/bookings/<event_id>/confirmation.ics")
@login_required
def download_booking_confirmation(event_id: str):
    try:
        payload = _calendar().booking_ics(event_id, str(g.user["username"])).encode("utf-8")
    except ValueError:
        abort(404)
    return send_file(io.BytesIO(payload), as_attachment=True, download_name=f"terminbestaetigung-{event_id}.ics", mimetype="text/calendar; charset=utf-8")


@bp.route("/calendar/book", methods=("GET", "POST"))
def book_calendar_slot():
    from datetime import date
    selected_day = request.values.get("date", date.today().isoformat())
    try:
        slots = _calendar().available_slots(date.fromisoformat(selected_day))
        if request.method == "POST":
            _calendar().request_booking(request.form.get("title", ""), request.form.get("reason", ""), request.form.get("name", ""), request.form.get("email", ""), request.form.get("start", ""), request.form.get("end", ""))
            return render_template("documents/book_calendar.html", date=selected_day, slots=slots, sent=True)
        return render_template("documents/book_calendar.html", date=selected_day, slots=slots)
    except ValueError as exc:
        return render_template("documents/book_calendar.html", date=selected_day, slots=[], error=str(exc)), 400


@bp.get("/contacts/<contact_id>.vcf")
@login_required
def download_contact_vcard(contact_id: str):
    try:
        card = _contacts().vcard(contact_id, str(g.user["username"]))
    except ValueError:
        abort(404)
    return Response(card, mimetype="text/vcard", headers={"Content-Disposition": f'attachment; filename="contact-{contact_id}.vcf"'})
