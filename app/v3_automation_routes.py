"""Browser UI for declarative V3 automation rules."""
from __future__ import annotations

import json
import hashlib
import re
import secrets
import sqlite3
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from unicodedata import category
from flask import Blueprint, abort, current_app, flash, g, jsonify, make_response, redirect, render_template, request, url_for

from .access_control import has_feature, is_admin
from .auth import login_required
from .fritz_lamp_tls import GatewayError
from .kids_reaction_pico_workflow_arm import EVENT as PICO_EVENT
from .todo_store import TodoPrivateListRequired, TodoStore
from .v3_activity import ActivityStore
from .v3_automation import AutomationEngine, AutomationStore, default_action_registry
from .v3_capabilities import enabled
from .v3_automation_timing import action_window, received_window_status, utc_instant, window_status
from .workflow_peer_notices import DEST, PEER_NOTICE, PeerNoticeGrants, feature_on, permitted_peer
from .federation_store import FederationStore
from . import workflow_local_lamp as local_lamp
from . import workflow_peer_notice_jobs as peer_jobs
from .v3_copy_notices import (
    ACTION, COPY_EVENT, JOB_EVENT_NAME, JOB_NOTICE, NOTICE_EVENTS, PRESET, TIMER_PRESETS, enable_copy_notice_preset,
    edit_copy_notice_preset_timing, is_local_copy_notice_rule, recent_copy_notices,
)


bp = Blueprint("v3_automation", __name__, url_prefix="/automation-v3")


def _lamp_check_message(status):
    notes = {
        "ready": ("Connection and actuator detected. No switching took place.",
                  "Verbindung und Aktor erkannt. Es wurde nichts geschaltet."),
        "select_lamp": ("Select and save an actuator before checking the connection.",
                        "Wähle einen Aktor und speichere ihn, bevor du die Verbindung prüfst."),
        "settings_changed": ("Reload the page and check the saved actuator settings again.",
                             "Lade die Seite neu und prüfe die gespeicherten Aktoreinstellungen erneut."),
        "certificate": ("The HTTPS certificate could not be verified. Check the certificate name and trusted CA.",
                        "Das HTTPS-Zertifikat konnte nicht geprüft werden. Prüfe Zertifikatsnamen und vertrauenswürdige CA."),
        "account": ("Gateway access denied. Check the account and its Smart Home write permission.",
                    "Das Gateway hat den Zugriff abgelehnt. Prüfe das Konto und das Smart-Home-Schreibrecht."),
        "cooldown": ("Gateway login is temporarily blocked. Wait, then check again.",
                     "Die Gateway-Anmeldung ist vorübergehend gesperrt. Warte kurz und prüfe erneut."),
        "lamp_unavailable": ("The selected actuator is offline or does not support switching. Check the saved actuator.",
                             "Der gewählte Aktor ist offline oder nicht schaltbar. Prüfe die gespeicherte Auswahl."),
        "connection": ("No usable gateway response. Check its local IP address and Smart Home REST support.",
                       "Keine verwendbare Antwort vom Gateway. Prüfe lokale IP-Adresse und Smart-Home-REST-Unterstützung."),
    }
    return notes.get(status, notes["connection"])[0 if g.language == "en" else 1]


@bp.app_context_processor
def _automation_navigation():
    user = getattr(g, "user", None)
    return {"v3_automation_nav": bool(user is not None and enabled("v3.automation"))}


@bp.after_request
def _private_response(response):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.vary.add("Cookie")
    return response


def _store() -> AutomationStore:
    return AutomationStore(current_app.config["DOCUMENT_ROOT"])


def _values() -> dict:
    try:
        trigger = json.loads(request.form.get("trigger_json", "{}"))
        conditions = json.loads(request.form.get("conditions_json", "[]"))
        actions = json.loads(request.form.get("actions_json", "[]"))
    except json.JSONDecodeError as exc:
        raise ValueError("JSON ist ungültig") from exc
    return {
        "name": request.form.get("name", ""),
        "enabled": request.form.get("enabled") == "1",
        "scope": {},
        "trigger": trigger,
        "conditions": conditions,
        "actions": actions,
    }


def _task_check_rule(rule) -> bool:
    if not (
        rule.enabled
        and str(rule.trigger.get("type", "")) == "check"
        and len(rule.actions) == 1
        and str(rule.actions[0].get("type", "")) == "task.create"
    ):
        return False
    payload = rule.actions[0].get("payload", {})
    if not isinstance(payload, dict) or set(payload) - {"title", "values"}:
        return False
    title = payload.get("title")
    values = payload.get("values", {})
    if not isinstance(title, str) or not title.strip() or len(title) > 300:
        return False
    if not isinstance(values, dict) or set(values) - {"description", "due", "priority", "list_id"}:
        return False
    if "description" in values and (not isinstance(values["description"], str) or len(values["description"]) > 10000):
        return False
    if "due" in values and (not isinstance(values["due"], str) or len(values["due"]) > 200):
        return False
    if "priority" in values and (type(values["priority"]) is not int or not 0 <= values["priority"] <= 9):
        return False
    if "list_id" in values and (
        not isinstance(values["list_id"], str)
        or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", values["list_id"])
    ):
        return False
    return True


def _peer_notice_options():
    root = current_app.config["DOCUMENT_ROOT"]
    if not feature_on(root) or not has_feature(g.user, "sync"):
        return None
    peers = {"receive": [], "send": []}
    for row in FederationStore(root).list_peers():
        for direction, items in peers.items():
            try:
                peer = permitted_peer(root, row["peer_id"], direction)
                items.append({"peer_id": peer["peer_id"], "label": peer["label"]})
            except (ValueError, PermissionError):
                continue
    return {"peers": peers["receive"], "send": peers["send"] if peer_jobs.available(root) else [],
            "grants": PeerNoticeGrants(root).for_account(g.user),
            "delays": peer_jobs.DELAYS, "deadlines": peer_jobs.DEADLINES,
            "deadline_min": peer_jobs.MIN_DEADLINE, "deadline_max": peer_jobs.MAX_DEADLINE,
            "zone": g.app_settings.get("interface", {}).get("timezone", "UTC")}


def _notice_inbox(actor, *, strict=False):
    root = current_app.config["DOCUMENT_ROOT"]
    try:
        rows = recent_copy_notices(root, actor, strict=strict)
        if not rows:
            return [], set()
        read = ActivityStore(root).notice_read_ids(g.user["id"], (row.event_id for row in rows))
        return rows, read
    except (OSError, sqlite3.Error):
        if strict:
            raise
        return [], set()


def _render_index(actor: str, *, preview=None, peer_preview=None, lamp_discovery=None):
    root = current_app.config["DOCUMENT_ROOT"]
    store = _store()
    rules = store.list(actor)
    manual_check_rule_ids = (
        {rule.rule_id for rule in rules if _task_check_rule(rule)}
        if has_feature(g.user, "projects") else set()
    )
    copy_notice_presets = {
        source: next((
            rule for rule in rules if rule.enabled and rule.scope == PRESET and is_local_copy_notice_rule(rule, event)
        ), None)
        for source, event in (("browser", COPY_EVENT), ("job", JOB_EVENT_NAME))
    }
    try:
        peer_receipts = peer_jobs.receipts(root, actor, store, rules)
    except (OSError, sqlite3.Error, ValueError) as exc:
        current_app.logger.warning("Could not read copy delivery receipts: %s", type(exc).__name__)
        peer_receipts = None
    rows, seen = _notice_inbox(actor)
    peer_options = _peer_notice_options()
    outgoing_rules = (peer_jobs.configured_rules(rules, peer_options["send"])
                      if peer_options else [])
    outgoing_ids = {row["id"] for row in outgoing_rules}
    lamp = None
    if is_admin(g.user) and local_lamp.available(root):
        try:
            lamp = local_lamp.management_view(root, actor, g.user["id"])
        except (OSError, sqlite3.Error, ValueError):
            current_app.logger.warning("Could not read local lamp settings")
    return render_template(
        "admin/v3_automation.html",
        enabled=True,
        rules=[rule for rule in rules if rule.rule_id not in outgoing_ids],
        outgoing_rules=outgoing_rules,
        local_lamp=lamp,
        lamp_discovery=lamp_discovery,
        logs=store.logs(actor, limit=50),
        preview=preview,
        peer_preview=peer_preview,
        copy_notices_enabled=enabled("v3.activity"),
        copy_notice_tasks_enabled=has_feature(g.user, "projects"),
        copy_notice_timer_enabled=enabled("v3.jobs"),
        copy_notice_presets=copy_notice_presets,
        copy_job_notice_type=JOB_NOTICE,
        peer_notice_type=PEER_NOTICE,
        peer_notice_options=peer_options,
        peer_receipts=peer_receipts,
        copy_notices=rows,
        read_notices=seen,
        manual_check_rule_ids=manual_check_rule_ids,
        pico_task_authoring=is_admin() and has_feature(g.user, "projects"),
    )


@bp.get("")
@login_required
def index():
    actor = str(g.user["username"])
    if not enabled("v3.automation"):
        return render_template("admin/v3_automation.html", enabled=False, rules=[], logs=[])
    return _render_index(actor)


def _copy_notice_row(row, now):
    kind = {JOB_NOTICE: "job", PEER_NOTICE: "peer"}.get(row.event_type, "browser")
    result = {"id": row.event_id, "kind": kind, "at": row.occurred_at}
    if kind == "peer":
        # Legacy notices have no verifiable deadline: keep them visible, not audible.
        window = row.metadata.get("delivery_window") if isinstance(row.metadata, dict) else None
        if row.source == "workflow.peer_notice" and window:
            try:
                if received_window_status(window, now, uncertainty_seconds=1) == "ready":
                    available_ms = int((utc_instant(window["expires_at"]) - now).total_seconds() * 1000) - 1000
                    if available_ms > 0:
                        result["alert_for_ms"] = min(20_000, available_ms)
            except (ValueError, KeyError, TypeError, OverflowError):
                pass
    return result


@bp.get("/copy-notices")
@login_required
def copy_notices_feed():
    if not enabled("v3.automation") or not enabled("v3.activity"):
        return jsonify({"enabled": False, "notices": []})
    try:
        rows, seen = _notice_inbox(str(g.user["username"]), strict=True)
    except (OSError, sqlite3.Error):
        abort(503)
    now = datetime.now(timezone.utc)
    return jsonify({"enabled": True, **({"seen": sorted(seen)} if seen else {}),
                    "notices": [_copy_notice_row(row, now) for row in rows]})


@bp.post("/copy-notices/read")
@login_required
def mark_copy_notices_read():
    if not enabled("v3.automation") or not enabled("v3.activity"):
        abort(404)
    if not request.is_json or not request.content_length or request.headers.get("Transfer-Encoding"):
        abort(400)
    if request.content_length > 1024:
        abort(413)
    body = request.get_json(silent=True)
    if type(body) is not dict or set(body) != {"ids"} or type(body["ids"]) is not list:
        abort(400)
    ids = body["ids"]
    if not 1 <= len(ids) <= 10 or not all(isinstance(i, str) and re.fullmatch(r"[a-f0-9]{64}", i) for i in ids):
        abort(400)
    try:
        ActivityStore(current_app.config["DOCUMENT_ROOT"]).mark_copy_notices_read(
            g.user["id"], str(g.user["username"]), ids, (*NOTICE_EVENTS.values(), PEER_NOTICE),
        )
    except LookupError:
        abort(404)
    except (OSError, sqlite3.Error):
        abort(503)
    return "", 204


@bp.post("/copy-notices/task")
@login_required
def create_copy_notice_task():
    """Create one local, private follow-up for an already delivered copy notice."""
    if not enabled("v3.automation") or not enabled("v3.activity"):
        abort(404)
    if not has_feature(g.user, "projects"):
        abort(403)
    if (request.mimetype != "application/x-www-form-urlencoded" or not request.content_length
            or request.headers.get("Transfer-Encoding")):
        abort(400)
    if request.content_length > 1024:
        abort(413)
    ids = request.form.getlist("notice_id")
    if (set(request.form) - {"_csrf_token", "notice_id"} or len(ids) != 1
            or not re.fullmatch(r"[a-f0-9]{64}", ids[0])):
        abort(400)
    root = current_app.config["DOCUMENT_ROOT"]
    actor = str(g.user["username"])
    try:
        notice = ActivityStore(root).find_for_actor(ids[0], actor)
        if not notice or not (
            (notice.event_type == PEER_NOTICE and notice.source == "workflow.peer_notice")
            or (notice.event_type in NOTICE_EVENTS.values() and notice.source == ACTION)
        ):
            abort(404)
        operation = hashlib.sha256(
            f"copy-notice-task:{g.user['id']}:{notice.event_id}".encode()
        ).hexdigest()
        task = TodoStore(root).add(
            "Kopie prüfen / Review copy", actor, {"description": notice.occurred_at},
            automation_operation_id=operation, require_private_default=True,
        )
    except TodoPrivateListRequired:
        flash("Eine private, nicht archivierte persönliche Aufgabenliste ist erforderlich."
              if g.language != "en" else "An unarchived, private personal task list is required.")
        return redirect(url_for("v3_automation.index"), code=303)
    except (OSError, sqlite3.Error, ValueError) as exc:
        current_app.logger.warning("Could not create copy follow-up: %s", type(exc).__name__)
        abort(503)
    if task.get("deleted"):
        flash("Die bereits angelegte Aufgabe wurde gelöscht und wird nicht erneut angelegt."
              if g.language != "en" else "The original task was deleted and will not be recreated.")
        return redirect(url_for("v3_automation.index"), code=303)
    return redirect(url_for("tasks.board", _anchor=f"task-{task['id']}"), code=303)


@bp.post("/local-lamp")
@login_required
def local_lamp_settings():
    root = current_app.config["DOCUMENT_ROOT"]
    if not local_lamp.available(root):
        abort(404)
    if not is_admin(g.user):
        abort(403)
    forms = {
        "save": {"revision", "hostname", "address", "unit_uid", "username", "password",
                 "trust_pem", "source", "action", "timeout_seconds", "zone"},
        "countdown": {"revision"},
        "check": {"revision"},
        "discover": {"revision"},
        "select": {"revision", "unit_uid"},
        "arm": {"revision"},
        "pause": {"revision"},
    }
    operation = request.form.get("operation", "")
    if operation not in forms:
        abort(400)
    required = forms[operation] | {"operation"}
    optional = {"clear_trust", "required_off_countdown"} if operation == "save" else set()
    supplied = set(request.form) - {"_csrf_token"}
    if (not required <= supplied or supplied - required - optional
            or any(len(request.form.getlist(key)) != 1 for key in request.form)):
        abort(400)
    current = local_lamp.settings(root)
    try:
        profile = current.load()
        if profile and profile.owner_account_id != g.user["id"]:
            abort(403)
        expected = request.form["revision"]
        if operation == "save":
            clear_trust = request.form.get("clear_trust")
            if clear_trust not in (None, "1"):
                abort(400)
            trigger = {"browser": COPY_EVENT, "job": JOB_EVENT_NAME}.get(request.form["source"])
            state = {"on": True, "off": False}.get(request.form["action"])
            seconds = request.form["timeout_seconds"]
            if trigger is None or state is None or not re.fullmatch(r"[0-9]{2,3}", seconds):
                abort(400)
            countdown = request.form.get("required_off_countdown")
            if countdown is not None and countdown != "" and not re.fullmatch(r"[1-9][0-9]{0,3}", countdown):
                abort(400)
            duration = {} if countdown is None else {"required_off_countdown": int(countdown) if countdown else None}
            current.configure({
                **duration, "owner_account_id": g.user["id"], "hostname": request.form["hostname"].strip(),
                "address": request.form["address"].strip(), "unit_uid": request.form["unit_uid"].strip(),
                "username": request.form["username"].strip(), "trigger": trigger, "active": state,
                "timeout_seconds": int(seconds), "origin_timezone": request.form["zone"].strip(),
                "trust_pem": ("" if clear_trust == "1" else
                              request.form["trust_pem"].strip() or (profile.trust_pem if profile else "")),
            }, request.form["password"], expected_revision=expected)
        elif operation in {"discover", "select"}:
            actor, account_id = g.user["username"], g.user["id"]
            found = local_lamp.discover_actuators(root, actor, account_id, expected)
            if operation == "discover":
                return _render_index(actor, lamp_discovery=(expected, found))
            selected = request.form["unit_uid"]
            if selected not in dict(found):
                raise ValueError("lamp is no longer selectable")
            current.select_unit(selected, account_id=account_id, expected_revision=expected)
            flash("Actuator selected. The rule is still paused." if g.language == "en"
                  else "Aktor ausgewählt. Die Regel bleibt pausiert.")
        elif operation == "check":
            status = local_lamp.check_connection(root, g.user["username"], g.user["id"], expected)
            flash(_lamp_check_message(status))
        elif operation == "countdown":
            minutes = local_lamp.inspect_countdown(root, g.user["username"], g.user["id"], expected)
            if minutes is None:
                flash("No configured switch-off countdown could be read for this actuator. Nothing was switched."
                      if g.language == "en"
                      else "Für diesen Aktor war kein konfigurierter Abschalt-Countdown lesbar. Es wurde nichts geschaltet.")
            else:
                flash(f"Gateway reports a configured switch-off countdown: {minutes} min. Switching was not tested."
                      if g.language == "en"
                      else f"Gateway meldet einen konfigurierten Abschalt-Countdown: {minutes} Min. Schalten nicht getestet.")
        else:
            current.set_enabled(operation == "arm", expected_revision=expected)
    except PermissionError:
        abort(403)
    except GatewayError:
        flash("Could not load actuators. Check the gateway connection and credentials." if g.language == "en"
              else "Aktoren konnten nicht geladen werden. Prüfe Verbindung und Zugangsdaten.")
    except (OSError, ValueError):
        flash("Actuator settings were not changed. Check the values or reload the page." if g.language == "en"
              else "Aktoreinstellungen nicht geändert. Prüfe die Angaben oder lade die Seite neu.")
    return redirect(url_for("v3_automation.index", _anchor="local-copy-lamp"), code=303)


@bp.post("/peer-notices")
@login_required
def peer_notices_consent():
    root = current_app.config["DOCUMENT_ROOT"]
    if not feature_on(root):
        abort(404)
    grants = PeerNoticeGrants(root)
    if request.form.get("operation") == "grant":
        if not has_feature(g.user, "sync"):
            abort(403)
        try:
            peer = permitted_peer(root, request.form.get("peer", ""), "receive")
        except (ValueError, PermissionError):
            abort(403)
        grants.grant(peer["peer_id"], g.user)
    elif request.form.get("operation") == "revoke":
        grant = request.form.get("grant", "")
        if not DEST.fullmatch(grant):
            abort(400)
        grants.revoke(grant, g.user)
    else:
        abort(400)
    return redirect(url_for("v3_automation.index"), code=303)


def _peer_timing_fields():
    delay, deadline = request.form.get("delay", ""), request.form.get("deadline", "")
    zone = request.form.get("zone", "")
    if (delay not in set(map(str, peer_jobs.DELAYS))
            or deadline not in {*map(str, peer_jobs.DEADLINES), peer_jobs.DAY_END, "custom"}):
        raise ValueError("invalid copy notice settings")
    if deadline == "custom":
        seconds = request.form.get("deadline_seconds", "")
        if not re.fullmatch(r"[0-9]{1,3}", seconds):
            raise ValueError("invalid custom deadline")
        return int(delay), int(seconds), zone
    return int(delay), peer_jobs.DAY_END if deadline == peer_jobs.DAY_END else int(deadline), zone


@bp.post("/peer-copy-rule/<rule_id>/timing")
@login_required
def edit_peer_copy_rule_timing(rule_id):
    root = current_app.config["DOCUMENT_ROOT"]
    if not peer_jobs.available(root):
        abort(404)
    if not has_feature(g.user, "sync"):
        abort(403)
    form = {"version", "delay", "deadline", "deadline_seconds", "zone"}
    if (set(request.form) - {"_csrf_token"} != form
            or any(len(request.form.getlist(key)) != 1 for key in request.form)
            or not re.fullmatch(r"[1-9][0-9]{0,17}", request.form["version"])):
        abort(400)
    en = g.language == "en"
    try:
        delay, deadline, zone = _peer_timing_fields()
        peer_jobs.edit_rule_timing(root, str(g.user["username"]), rule_id,
                                  version=int(request.form["version"]), delay=delay, deadline=deadline, zone=zone)
    except PermissionError:
        abort(403)
    except LookupError:
        abort(404)
    except ValueError:
        flash("Timing not changed. Check the values or reload the rule." if en
              else "Zeitfenster nicht geändert. Prüfe die Angaben oder lade die Regel neu.")
    except (OSError, sqlite3.Error):
        abort(503)
    else:
        flash("Timing saved. The rule's active or paused state is unchanged." if en
              else "Zeitfenster gespeichert. Aktiv oder pausiert bleibt unverändert.")
    return redirect(url_for("v3_automation.index", _anchor="outgoing-copy-title"), code=303)


@bp.post("/peer-copy-rule")
@login_required
def create_peer_copy_rule():
    root = current_app.config["DOCUMENT_ROOT"]
    if not peer_jobs.available(root):
        abort(404)
    if not has_feature(g.user, "sync"):
        abort(403)
    source = request.form.get("source")
    event_type = {"browser": COPY_EVENT, "job": JOB_EVENT_NAME}.get(source)
    mode = request.form.get("operation", "save")
    if mode not in {"preview", "save"}:
        abort(400)
    language = getattr(g, "language", "")
    kind = (("Copy job" if source == "job" else "Document copy") if language == "en"
            else ("Kopierjob" if source == "job" else "Dokumentkopie"))
    try:
        peer = permitted_peer(root, request.form.get("peer", ""), "send")
        destination = request.form.get("destination", "")
        if event_type is None or not DEST.fullmatch(destination):
            raise ValueError("invalid peer copy notice rule")
        delay_seconds, deadline_value, zone = _peer_timing_fields()
        deadline = request.form["deadline"]
        timing = peer_jobs.copy_rule_timing(delay_seconds, deadline_value, zone)
        actor = str(g.user["username"])
        if mode == "preview":
            now = datetime.now(timezone.utc).replace(microsecond=0)
            ready, expiry = action_window(timing, now)
            local_zone = ZoneInfo(zone)
            return _render_index(actor, peer_preview={
                "rule": {"peer": peer["peer_id"], "destination": destination, "source": source,
                         "delay": delay_seconds, "deadline": deadline_value, "zone": zone,
                         "deadline_choice": deadline},
                "name": f"{kind} → {peer['label']}",
                "at": now.astimezone(local_zone), "ready": ready.astimezone(local_zone),
                "expires": expiry.astimezone(local_zone), "missed": window_status(ready, expiry, now) == "window_missed",
            })
        saved = peer_jobs.save_rule(
            root, actor, peer["peer_id"], destination, event_type,
            delay=delay_seconds, deadline=deadline_value, zone=zone, name=f"{kind} → {peer['label']}",
        )
    except PermissionError:
        abort(403)
    except ValueError:
        flash("Invalid copy notification settings." if language == "en" else "Ungültige Einstellungen für Kopiermeldungen.")
    except (OSError, sqlite3.Error) as exc:
        current_app.logger.warning("Could not save peer copy rule: %s", type(exc).__name__)
        abort(503)
    else:
        if saved.enabled:
            flash("Peer copy notifications enabled." if language == "en" else "Kopiermeldungen an die Instanz aktiviert.")
        else:
            flash("Rule saved and still paused. Resume it separately." if language == "en"
                  else "Regel gespeichert und weiterhin pausiert. Setze sie separat fort.")
    return redirect(url_for("v3_automation.index"), code=303)


@bp.post("/copy-notice")
@login_required
def create_copy_notice():
    if not enabled("v3.automation") or not enabled("v3.activity"):
        abort(404)
    actor = str(g.user["username"])
    language = getattr(g, "language", "")
    source = request.form.get("source", "browser")
    item = {
        "browser": (COPY_EVENT, "Document copied", "Dokument kopiert"),
        "job": (JOB_EVENT_NAME, "Copy job completed", "Kopierjob abgeschlossen"),
    }.get(source)
    delay_value = request.form.get("delay", "0")
    if item is None or delay_value not in {str(value) for value in TIMER_PRESETS}:
        abort(400)
    delay = int(delay_value)
    if delay and not enabled("v3.jobs"):
        abort(409)
    event, name_en, name_de = item
    try:
        enable_copy_notice_preset(_store(), actor, name_en if language == "en" else name_de, event, delay=delay)
        flash("Local copy notifications enabled." if language == "en" else "Lokale Kopiermeldungen aktiviert.")
    except (OSError, sqlite3.Error) as exc:
        current_app.logger.warning("Could not save copy notification preset: %s", type(exc).__name__)
        flash("Could not save notifications." if language == "en" else "Kopiermeldungen konnten nicht gespeichert werden.")
    return redirect(url_for("v3_automation.index"))


@bp.post("/copy-notice/<rule_id>/timing")
@login_required
def edit_local_copy_notice_timing(rule_id):
    if not enabled("v3.automation") or not enabled("v3.activity"):
        abort(404)
    form = request.form
    if (set(form) - {"_csrf_token"} != {"delay", "version"}
            or any(len(form.getlist(key)) != 1 for key in form)
            or not re.fullmatch(r"[1-9][0-9]{0,17}", form["version"])
            or form["delay"] not in {str(value) for value in TIMER_PRESETS}):
        abort(400)
    delay = int(form["delay"])
    if delay and not enabled("v3.jobs"):
        abort(409)
    en = g.language == "en"
    try:
        edit_copy_notice_preset_timing(
            _store(), str(g.user["username"]), rule_id, version=int(form["version"]), delay=delay,
        )
    except LookupError:
        abort(404)
    except ValueError:
        abort(409, description="Reload the rule and try again." if en else "Regel neu laden und erneut versuchen.")
    except (OSError, sqlite3.Error):
        abort(503)
    flash("Notification timing saved." if en else "Zeitpunkt der Kopiermeldung gespeichert.")
    return redirect(url_for("v3_automation.index", _anchor="copy-notices-heading"), code=303)


@bp.post("/pico-task")
@login_required
def create_pico_task():
    """Configure a personal Pico action; never execute it from the authoring form."""
    if not enabled("v3.automation"):
        abort(404)
    if not is_admin() or not has_feature(g.user, "projects"):
        abort(403)
    if request.mimetype != "application/x-www-form-urlencoded" or not 1 <= (request.content_length or 0) <= 2048:
        abort(400)
    titles = request.form.getlist("title")
    if set(request.form) - {"_csrf_token", "title"} or len(titles) != 1:
        abort(400)
    title = titles[0].strip()
    if not 1 <= len(title) <= 160 or any(category(char).startswith("C") for char in title):
        abort(400)
    _store().create(str(g.user["username"]), {
        "name": title, "enabled": True, "trigger": PICO_EVENT,
        "actions": [{"type": "task.create", "payload": {"title": title, "values": {}}}],
    })
    flash("Pico task saved. Assign it to a button in the station profile." if g.language == "en"
          else "Pico-Aufgabe gespeichert. Ordne sie jetzt im Stationsprofil einer Taste zu.")
    return redirect(url_for("v3_automation.index", _anchor="pico-task-setup"), code=303)


@bp.post("")
@login_required
def create():
    if not enabled("v3.automation"):
        abort(404)
    actor = str(g.user["username"])
    try:
        _store().create(actor, _values())
        flash("Automation gespeichert.")
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("v3_automation.index"))


@bp.post("/<rule_id>/toggle")
@login_required
def toggle(rule_id):
    if not enabled("v3.automation"):
        abort(404)
    actor = str(g.user["username"])
    store = _store()
    try:
        desired = request.form.get("enabled")
        if desired is None:
            rule = store.get(rule_id, actor)
            store.update(rule_id, actor, {"enabled": not rule.enabled})
        elif desired in {"0", "1"}:
            store.set_enabled(rule_id, actor, desired == "1")
        else:
            abort(400)
    except (LookupError, ValueError):
        abort(404)
    return redirect(url_for("v3_automation.index"))


@bp.post("/<rule_id>/dry-run")
@login_required
def dry_run(rule_id):
    if not enabled("v3.automation"):
        abort(404)
    actor = str(g.user["username"])
    store = _store()
    try:
        rule = store.get(rule_id, actor)
        event = json.loads(request.form.get("event_json", "{}"))
        if not isinstance(event, dict):
            raise ValueError("event must be an object")
        result = AutomationEngine(
            store, default_action_registry(current_app.config["DOCUMENT_ROOT"])
        ).execute(rule, event, principal=actor, trigger_type=str(rule.trigger.get("type")), dry_run=True)
        flash(f"Dry-Run: {result.status}; Aktionen: {len(result.actions)}")
    except (LookupError, ValueError, json.JSONDecodeError) as exc:
        flash(str(exc))
    return redirect(url_for("v3_automation.index"))


@bp.post("/<rule_id>/prepare-check-run")
@login_required
def prepare_check_run(rule_id):
    if not enabled("v3.automation"):
        abort(404)
    if not has_feature(g.user, "projects"):
        abort(403)
    actor = str(g.user["username"])
    store = _store()
    try:
        rule = store.get(rule_id, actor)
        if not _task_check_rule(rule):
            abort(409)
        raw_event = request.form.get("event_json", "{}")
        if len(raw_event.encode("utf-8")) > 64 * 1024:
            raise ValueError("check context is too large")
        event = json.loads(raw_event)
        if not isinstance(event, dict):
            raise ValueError("check context must be an object")
        result = AutomationEngine(
            store, default_action_registry(current_app.config["DOCUMENT_ROOT"])
        ).execute(
            rule,
            event,
            principal=actor,
            trigger_type="check",
            dry_run=True,
        )
        if result.status != "dry_run":
            flash(f"Preview: {result.status}; no task was created.")
            return redirect(url_for("v3_automation.index"))
        token = secrets.token_urlsafe(32)
        expires_at = store.create_confirmation(rule, event, principal=actor, token=token)
        response = make_response(_render_index(actor, preview={
            "token": token,
            "rule": rule,
            "event": event,
            "actions": result.actions,
            "expires_at": expires_at,
        }))
        response.cache_control.private = True
        response.cache_control.no_store = True
        return response
    except LookupError:
        abort(404)
    except (ValueError, json.JSONDecodeError, RecursionError) as exc:
        flash(str(exc))
        return redirect(url_for("v3_automation.index"))


@bp.post("/<rule_id>/confirm-check-run")
@login_required
def confirm_check_run(rule_id):
    if not enabled("v3.automation"):
        abort(404)
    if not has_feature(g.user, "projects"):
        abort(403)
    if request.form.get("confirm_run") != "1":
        abort(400)
    actor = str(g.user["username"])
    token = request.form.get("run_token", "")
    if not token or len(token) > 128 or not re.fullmatch(r"[0-9a-f]{32}", rule_id):
        abort(400)
    store = _store()
    with store.rule_lock(rule_id):
        confirmation = store.get_confirmation(token, actor)
        if confirmation is None or confirmation["rule_id"] != rule_id:
            abort(404)
        try:
            rule = store.get(rule_id, actor)
        except LookupError:
            abort(404)
        if (
            not _task_check_rule(rule)
            or rule.version != confirmation["rule_version"]
            or confirmation["principal"] != actor
        ):
            flash("Rule changed or is no longer active. Preview it again before running.")
            return redirect(url_for("v3_automation.index"))
        event_json = json.dumps(confirmation["event"], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        event_fingerprint = hashlib.sha256(event_json.encode("utf-8")).hexdigest()
        result = AutomationEngine(
            store, default_action_registry(current_app.config["DOCUMENT_ROOT"])
        ).execute(
            rule,
            confirmation["event"],
            principal=actor,
            trigger_type="check",
            correlation_id=hashlib.sha256(token.encode("utf-8")).hexdigest(),
            idempotency_fingerprint=event_fingerprint,
        )
    flash(f"Run: {result.status}; actions: {len(result.actions)}")
    return redirect(url_for("v3_automation.index"))
