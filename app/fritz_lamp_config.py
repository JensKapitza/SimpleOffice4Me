"""Installation-local, explicitly enabled configuration for exactly one bulb."""
from __future__ import annotations

import ipaddress
import json
import re
import ssl
import uuid
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from typing import ContextManager, Protocol

from .fritz_lamp_contract import valid_unit_uid
from .fritz_lamp_job import LampGrant, SOURCES
from .v3_automation_timing import utc_instant, validate_timing

SECTION = "workflow_local_lamp"
KEY = "profile"
_METADATA = frozenset({"enabled", "owner_account_id", "hostname", "address", "unit_uid",
                      "username", "trust_pem", "trigger", "active", "timeout_seconds", "origin_timezone"})
_INPUT = _METADATA - {"enabled"}
_STORED = _METADATA | {"password", "revision", "active_since"}
_LOCAL = tuple(ipaddress.ip_network(value) for value in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
_HOSTNAME = re.compile(r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", re.ASCII)
_REV = re.compile(r"[a-f0-9]{32}", re.ASCII)


class ConfigBackend(Protocol):
    def secret(self, section_name: str, key: str) -> str: ...
    def put_secret(self, section_name: str, key: str, value: str) -> None: ...


@dataclass(frozen=True)
class LampProfile:
    enabled: bool
    owner_account_id: int
    hostname: str
    address: str
    unit_uid: str
    username: str
    trust_pem: str
    trigger: str
    active: bool
    timeout_seconds: int
    origin_timezone: str
    password: str = field(repr=False)
    revision: str
    active_since: str
    required_off_countdown: int | None = None

    def grant_for(self, account_id: int) -> LampGrant | None:
        if not self.enabled or type(account_id) is not int or account_id != self.owner_account_id:
            return None
        return LampGrant(self.revision, self.active_since, self.trigger, self.active,
                         self.timeout_seconds, self.origin_timezone, self.required_off_countdown)


def _text(value, length, *, empty=False):
    return (isinstance(value, str) and (0 if empty else 1) <= len(value) <= length
            and not any(ord(c) < 32 or ord(c) == 127 for c in value))


def _load_profile(data: dict) -> LampProfile:
    if type(data) is not dict or set(data) not in (_STORED, _STORED | {"required_off_countdown"}):
        raise ValueError("invalid local lamp configuration fields")
    p = LampProfile(**data)
    if (type(p.enabled) is not bool or type(p.active) is not bool
        or type(p.owner_account_id) is not int or p.owner_account_id <= 0
        or not _text(p.hostname, 253) or not _HOSTNAME.fullmatch(p.hostname)
        or not _text(p.address, 15) or not any(ipaddress.IPv4Address(p.address) in net for net in _LOCAL)
        or (not valid_unit_uid(p.unit_uid) and not (p.unit_uid == "" and not p.enabled))
        or not _text(p.username, 128) or not _text(p.password, 256)
        or not isinstance(p.trust_pem, str) or len(p.trust_pem) > 3000
        or not isinstance(p.trigger, str) or p.trigger not in SOURCES
        or type(p.timeout_seconds) is not int or not 10 <= p.timeout_seconds <= 600
        or not _text(p.revision, 32) or not _REV.fullmatch(p.revision)):
        raise ValueError("invalid local lamp configuration")
    minutes = p.required_off_countdown
    if minutes is not None and (not p.active or type(minutes) is not int or not 1 <= minutes <= 1440):
        raise ValueError("invalid required switch-off countdown")
    if p.trust_pem and (
        p.trust_pem.count("-----BEGIN CERTIFICATE-----") != 1
        or not p.trust_pem.startswith("-----BEGIN CERTIFICATE-----")
        or not p.trust_pem.strip().endswith("-----END CERTIFICATE-----")
    ):
        raise ValueError("invalid gateway certificate")
    validate_timing({"within_seconds": p.timeout_seconds, "timezone": p.origin_timezone})
    utc_instant(p.active_since)
    return p


def _now():
    return datetime.now(timezone.utc)


class LampSettings:
    """Reads and writes a single encrypted revision, never mixed old/new fields."""

    def __init__(self, backend: ConfigBackend, lock: Callable[[], ContextManager], *, clock=_now):
        self._backend = backend
        self._clock = clock
        self._lock = lock

    def load(self) -> LampProfile | None:
        try:
            raw = self._backend.secret(SECTION, KEY)
            return _load_profile(json.loads(raw)) if raw else None
        except (ValueError, OSError, TypeError):
            return None

    def configure(self, values: Mapping, password: str, *, expected_revision: str) -> None:
        if set(values) not in (_INPUT, _INPUT | {"required_off_countdown"}):
            raise ValueError("invalid local lamp configuration fields")
        with self._lock():
            current = self.load()
            if (current.revision if current else "") != expected_revision:
                raise ValueError("local lamp configuration changed")
            if current and current.owner_account_id != values["owner_account_id"]:
                raise PermissionError("local lamp configuration belongs to another account")
            # Blank credentials may only be reused for the unchanged gateway and lamp.
            # Check this under the same lock as the revision and the encrypted write.
            if not values["username"] and not password:
                scope = ("hostname", "address", "unit_uid", "trust_pem")
                if current is None or any(values[key] != getattr(current, key) for key in scope):
                    raise ValueError("credentials required for a changed connection")
                values = {**values, "username": current.username}
                password = current.password
            # Updating credentials, target or timing always disarms the rule.
            profile = _load_profile({
                "required_off_countdown": current.required_off_countdown if current else None,
                **values, "enabled": False, "password": password, "revision": uuid.uuid4().hex,
                "active_since": utc_instant(self._clock()).isoformat(),
            })
            if profile.trust_pem:
                ssl.create_default_context(cadata=profile.trust_pem)
            self._save(profile)

    def set_enabled(self, enabled: bool, *, expected_revision: str) -> None:
        if type(enabled) is not bool:
            raise ValueError("invalid lamp enabled state")
        with self._lock():
            current = self.load()
            if current is None or current.revision != expected_revision:
                raise ValueError("local lamp configuration changed")
            if enabled and not current.unit_uid:
                raise ValueError("choose a lamp before enabling")
            if enabled == current.enabled:
                return
            self._save(replace(current, enabled=enabled, revision=uuid.uuid4().hex,
                               active_since=utc_instant(self._clock()).isoformat()))

    def select_unit(self, unit_uid: str, *, account_id: int, expected_revision: str) -> None:
        if not valid_unit_uid(unit_uid):
            raise ValueError("invalid lamp identifier")
        with self._lock():
            current = self.load()
            if not current or current.revision != expected_revision or current.enabled:
                raise ValueError("pause or reload before selecting a lamp")
            if current.owner_account_id != account_id:
                raise PermissionError("local lamp configuration belongs to another account")
            self._save(replace(current, unit_uid=unit_uid, revision=uuid.uuid4().hex))

    def _save(self, profile: LampProfile) -> None:
        data = json.dumps(asdict(profile), ensure_ascii=True, separators=(",", ":"))
        if len(data) > 4096:
            raise ValueError("local lamp configuration too large")
        self._backend.put_secret(SECTION, KEY, data)
