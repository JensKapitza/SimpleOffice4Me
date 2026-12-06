"""Glue from trusted local copy events to one explicitly authorized lamp."""
from __future__ import annotations

import hashlib
import logging
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from cryptography.exceptions import InvalidTag
from flask import current_app, has_app_context

from . import app_config_store
from .db import get_db
from .file_lock import exclusive_file_lock
from .fritz_lamp_attempts import LampAttempts, dispatch_lamp
from .fritz_lamp_config import LampSettings
from .fritz_lamp_contract import check_actuator, list_actuators, reported_off_countdown
from .fritz_lamp_job import KIND, eligibility, enqueue_copy_lamp, valid_countdown_requirement
from .fritz_lamp_tls import (
    DispatchCancelled, GatewayCertificateError, GatewayError, GatewayLoginCooldown, GatewayLoginDenied,
    GatewaySessionRejected, LampGateway,
)
from .security_controls import unprotect_value
from .v3_activity import ActivityStore
from .v3_capabilities import enabled
from .v3_automation_timing import received_window_status, utc_instant
from .v3_jobs import JobStore, PermanentJobError

_LOG = logging.getLogger(__name__)
_SESSION_LOCK = threading.Lock()
_SESSION = ("", "", 0.0)


def _clock():
    return datetime.now(timezone.utc)


class _RootSecrets:
    """Isolate profiles by document root even in shared operator config."""

    def __init__(self, root):
        self.suffix = hashlib.sha256(str(Path(root).resolve()).encode()).hexdigest()

    def _section(self, name):
        return f"{name}-{self.suffix}"

    def secret(self, section, key):
        name = self._section(section)
        value = app_config_store.section(name).get(key + "_enc")
        if not isinstance(value, str) or not value.startswith("enc:v1:"):
            return ""
        try:
            return unprotect_value(value, f"appconfig-{name}-{key}")
        except (InvalidTag, ValueError, TypeError):
            return ""

    def put_secret(self, section, key, value):
        app_config_store.put_secret(self._section(section), key, value)


def settings(root):
    return LampSettings(
        _RootSecrets(root),
        lambda: exclusive_file_lock(app_config_store.settings_path().with_name(".workflow-local-lamp.lock")),
    )


def available(root):
    return (
        has_app_context() and Path(current_app.config["DOCUMENT_ROOT"]).resolve() == Path(root).resolve()
        and all(enabled(key, root=root) for key in ("v3.jobs", "v3.activity", "v3.automation"))
    )


def _account(principal):
    row = get_db().execute(
        """SELECT id, auth_version FROM user
           WHERE username = ? COLLATE BINARY AND COALESCE(is_disabled, 0) = 0 AND COALESCE(is_admin, 0) = 1""", (principal,),
    ).fetchone()
    return tuple(row) if row else None


def dispatch(root, event, principal):
    """Copy request and CLI run only enqueue; they never contact the gateway."""
    try:
        if not available(root) or not (account := _account(principal)):
            return
        profile = settings(root).load()
        grant = profile.grant_for(account[0]) if profile else None
        if grant is not None:
            enqueue_copy_lamp(JobStore(root), event, principal, account, grant, _clock())
    except (OSError, ValueError, sqlite3.Error) as exc:
        _LOG.warning("local lamp queue unavailable: %s", type(exc).__name__)


def _use_session(profile, gateway, gate):
    """Use one short-lived session and avoid repeated failed logins in this worker."""
    global _SESSION
    with _SESSION_LOCK:
        if not gate():
            raise DispatchCancelled("lamp action is no longer eligible")
        now = time.monotonic()
        revision, sid, until = _SESSION
        if revision == profile.revision and now < until:
            if sid:
                return sid
            raise GatewayLoginCooldown("gateway login cooldown")
        try:
            sid = gateway.open_session(profile.username, profile.password, may_dispatch=gate)
        except DispatchCancelled:
            raise
        except GatewayError:
            _SESSION = (profile.revision, "", time.monotonic() + 60)
            raise
        _SESSION = (profile.revision, sid, time.monotonic() + 600)
        return sid


class _SessionGateway:
    """Evict explicitly rejected sessions without retrying the current request."""

    def __init__(self, gateway, revision):
        self.gateway = gateway
        self.revision = revision

    def _request(self, method, *args, **kwargs):
        global _SESSION
        try:
            return method(*args, **kwargs)
        except GatewaySessionRejected:
            with _SESSION_LOCK:
                if _SESSION[:2] == (self.revision, kwargs["session"]):
                    _SESSION = ("", "", 0.0)
            raise

    def read_unit(self, *args, **kwargs):
        return self._request(self.gateway.read_unit, *args, **kwargs)

    def read_units(self, **kwargs):
        return self._request(self.gateway.read_units, **kwargs)

    def read_unit_configuration(self, *args, **kwargs):
        return self._request(self.gateway.read_unit_configuration, *args, **kwargs)

    def write_state(self, *args, **kwargs):
        return self._request(self.gateway.write_state, *args, **kwargs)


def deliver(root, job):
    data, principal = job.payload, job.principal
    required = {"event_id", "actor", "account", "revision", "window"}
    if not available(root) or set(data) not in (
        required, required | {"active"}, required | {"active", "required_off_countdown"},
    ):
        raise PermanentJobError("lamp_denied")
    event = ActivityStore(root).find_for_actor(data["event_id"], data["actor"])
    cfg = settings(root)

    def eligible(profile):
        if not available(root):
            return "denied"
        account = _account(principal)
        grant = profile.grant_for(account[0]) if profile and account else None
        return eligibility(event, principal, data, account, grant, _clock())

    profile = cfg.load()
    state = eligible(profile)
    if state != "ready":
        raise PermanentJobError("lamp_" + state)
    account_id = data["account"][0]
    attempts = LampAttempts(Path(root) / ".simpleoffice-meta" / "v3-local-lamp.sqlite3")

    def gate():
        return eligible(cfg.load()) == "ready"

    state = attempts.status(account_id, event.event_id)
    if state is None:
        try:
            gateway = LampGateway(profile.hostname, profile.address, trust_pem=profile.trust_pem or None)
            session = _use_session(profile, gateway, gate)
            state = dispatch_lamp(attempts, account_id, event.event_id, profile.unit_uid,
                                  profile.active, gateway=_SessionGateway(gateway, profile.revision),
                                  session=session, may_dispatch=gate,
                                  required_off_countdown=profile.required_off_countdown)
        except DispatchCancelled:
            state = "not_dispatched"
        except (GatewayError, OSError, ValueError):
            state = "unavailable"
        if state == "not_dispatched":
            state = eligible(cfg.load())
            if state == "ready":
                state = "not_dispatched"
    if state != "accepted":
        raise PermanentJobError("lamp_" + state)


def job_handler(root):
    def run(job):
        from . import app

        with app.app_context():
            deliver(root, job)

    return run


def _setup_access(root, principal, account_id, revision):
    cfg = settings(root)
    original_account = _account(principal) if available(root) else None
    profile = cfg.load()
    if (not original_account or original_account[0] != account_id or not profile
            or profile.owner_account_id != account_id or profile.revision != revision):
        raise DispatchCancelled("lamp settings changed")

    def gate():
        if not available(root) or _account(principal) != original_account:
            return False
        target = cfg.load()
        return bool(target and target.owner_account_id == account_id and target.revision == revision)

    return profile, gate


def _setup_transport(profile, gate):
    gateway = LampGateway(profile.hostname, profile.address, trust_pem=profile.trust_pem or None)
    sid = _use_session(profile, gateway, gate)
    return _SessionGateway(gateway, profile.revision), sid


def check_connection(root, principal, account_id, revision):
    """Return a short setup status; never switch or expose transport details."""
    try:
        profile, gate = _setup_access(root, principal, account_id, revision)
        if not profile.unit_uid:
            return "select_lamp"
        transport, sid = _setup_transport(profile, gate)
        detected = check_actuator(profile.unit_uid, lambda path: transport.read_unit(path, session=sid, may_dispatch=gate))
        if not gate():
            return "settings_changed"
        return "ready" if detected else "lamp_unavailable"
    except DispatchCancelled:
        return "settings_changed"
    except GatewayCertificateError:
        return "certificate"
    except (GatewayLoginDenied, GatewaySessionRejected):
        return "account"
    except GatewayLoginCooldown:
        return "cooldown"
    except (GatewayError, OSError, ValueError):
        return "connection"


def inspect_countdown(root, principal, account_id, revision):
    """Read optional countdown metadata without arming, switching or storing it."""
    try:
        profile, gate = _setup_access(root, principal, account_id, revision)
        if not profile.unit_uid:
            return None
        gateway, sid = _setup_transport(profile, gate)
        unit = gateway.read_unit_configuration(profile.unit_uid, session=sid, may_dispatch=gate)
        return reported_off_countdown(unit, profile.unit_uid) if gate() else None
    except (GatewayError, OSError, ValueError):
        return None


def discover_actuators(root, principal, account_id, revision):
    """Read compatible units from the saved gateway while the rule is paused."""
    profile, gate = _setup_access(root, principal, account_id, revision)
    if profile.enabled:
        raise ValueError("pause before looking for actuators")
    transport, sid = _setup_transport(profile, gate)
    actuators = list_actuators(transport.read_units(session=sid, may_dispatch=gate))
    if not gate():
        raise DispatchCancelled("lamp settings changed")
    return actuators


def _receipt_time_label(value):
    local = value.isoformat(sep=" ", timespec="seconds")
    return f"{local[:19]} (UTC{local[19:]})"


def management_view(root, principal, account_id):
    """Only the owning admin may see target information or private receipts."""
    profile = settings(root).load()
    if profile and profile.owner_account_id != account_id:
        return None
    info = {"configured": False, "revision": "", "enabled": False, "receipts": []}
    if profile:
        info.update(configured=True, revision=profile.revision, enabled=profile.enabled,
                    address=profile.address, hostname=profile.hostname, unit_uid=profile.unit_uid,
                    trigger=profile.trigger, active=profile.active, timeout_seconds=profile.timeout_seconds,
                    origin_timezone=profile.origin_timezone, trust_configured=bool(profile.trust_pem),
                    required_off_countdown=profile.required_off_countdown)
        for job in JobStore(root).recent_for_principal(principal, KIND, limit=12):
            account = job.payload.get("account")
            if not isinstance(account, list) or not account or account[0] != account_id:
                continue
            window = job.payload.get("window")
            try:
                window_status = received_window_status(window, _clock())
            except ValueError:
                continue
            if job.state == "succeeded":
                state = "accepted"
            elif job.state == "queued" and job.payload.get("revision") != profile.revision:
                state = "blocked"
            elif job.last_error == "lamp_window_missed" or (job.state == "queued" and window_status == "window_missed"):
                state = "missed"
            elif job.last_error == "lamp_countdown_unverified":
                state = "countdown_unverified"
            elif job.last_error == "lamp_already_on":
                state = "already_on"
            elif job.last_error == "lamp_unconfirmed":
                state = "unconfirmed"
            elif job.last_error in {"lamp_denied", "lamp_not_dispatched"}:
                state = "blocked"
            elif job.state in {"queued", "running"}:
                state = job.state
            else:
                state = "unavailable"
            zone = ZoneInfo(window["origin_timezone"])
            active = job.payload.get("active")
            triggered = utc_instant(window["requested_at"]).astimezone(zone)
            deadline = utc_instant(window["expires_at"]).astimezone(zone)
            finished = (datetime.fromtimestamp(job.finished_at, timezone.utc).astimezone(zone)
                        if job.finished_at > 0 else None)
            minutes = job.payload.get("required_off_countdown")
            info["receipts"].append({
                "state": state, "zone": zone.key,
                "required_off_countdown": minutes if valid_countdown_requirement(minutes, active) else None,
                "action": "on" if active is True else "off" if active is False else "unknown",
                "when": triggered.isoformat(), "when_label": _receipt_time_label(triggered),
                "expires": deadline.isoformat(), "expires_label": _receipt_time_label(deadline),
                "finished": finished.isoformat() if finished else None,
                "finished_label": _receipt_time_label(finished) if finished else None,
            })
    return info
