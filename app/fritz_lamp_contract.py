"""Candidate narrow FRITZ! Smart Home command for a single approved bulb.

Transport is supplied by the local connector; this module never resolves
addresses, accepts hostnames, logs payloads, or loads router credentials.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from urllib.parse import quote


_BASE = "/api/v0/smarthome/overview/units/"
_UID = re.compile(r"[A-Za-z0-9]+(?:[ :_-][A-Za-z0-9]+)*", re.ASCII)
_BULB = "dimmableColorBulb"


def _bulb_switch_available(unit: object, unit_uid: str) -> bool:
    if not isinstance(unit, Mapping):
        return False
    if (
        unit.get("UID") != unit_uid
        or unit.get("unitType") != _BULB
        or unit.get("isGroupUnit") is not False
        or unit.get("isConnected") is not True
    ):
        return False
    interfaces = unit.get("interfaces")
    if not isinstance(interfaces, Mapping):
        return False
    switch = interfaces.get("onOffInterface")
    return (
        isinstance(switch, Mapping)
        and switch.get("state") == "valid"
        and switch.get("isLockedDeviceApi") is False
        and type(switch.get("active")) is bool
    )


def _endpoint(approved_uid: str) -> str:
    if not isinstance(approved_uid, str) or len(approved_uid) > 64 or not _UID.fullmatch(approved_uid):
        raise ValueError("invalid lamp action")
    return _BASE + quote(approved_uid, safe="")


def check_bulb(approved_uid: str, read: Callable[[str], object]) -> bool:
    """Verify the configured bulb's switch interface without changing its state."""
    return _bulb_switch_available(read(_endpoint(approved_uid)), approved_uid)


def switch_bulb(
    approved_uid: str,
    active: bool,
    *,
    read: Callable[[str], object],
    write: Callable[[str, dict], None],
    may_dispatch: Callable[[], bool],
) -> str:
    """Send an explicit state, never toggle, apply templates, or retry writes.

    Caller must supply the approved UID from local configuration and recheck
    event freshness and owner consent in may_dispatch (including after GET).
    write returns only for accepted writes, not device-confirmed state changes.
    """
    if type(active) is not bool:
        raise ValueError("invalid lamp action")
    path = _endpoint(approved_uid)
    if not may_dispatch():
        return "not_dispatched"
    if not _bulb_switch_available(read(path), approved_uid):
        return "lamp_unavailable"
    if not may_dispatch():
        return "not_dispatched"
    write(path, {"interfaces": {"onOffInterface": {"active": active}}})
    return "accepted"
