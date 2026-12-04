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


def valid_unit_uid(uid: object) -> bool:
    return isinstance(uid, str) and len(uid) <= 64 and bool(_UID.fullmatch(uid))


def _endpoint(approved_uid: str) -> str:
    if not valid_unit_uid(approved_uid):
        raise ValueError("invalid lamp action")
    return _BASE + quote(approved_uid, safe="")


def list_bulbs(units: object) -> list[tuple[str, str]]:
    """Project only eligible named units and exclude ambiguous identifiers."""
    if not isinstance(units, list):
        raise ValueError("invalid gateway unit list")
    found = {}
    seen = set()
    for unit in units:
        if not isinstance(unit, Mapping):
            continue
        uid = unit.get("UID")
        if not valid_unit_uid(uid):
            continue
        if uid in seen:
            found.pop(uid, None)
            continue
        seen.add(uid)
        if _bulb_switch_available(unit, uid):
            name = unit.get("name")
            if not isinstance(name, str) or not name.strip() or not name.isprintable():
                name = uid
            found[uid] = name.strip()[:128]
    return sorted(found.items(), key=lambda row: (row[1].casefold(), row[0]))


def check_bulb(approved_uid: str, read: Callable[[str], object]) -> bool:
    """Verify the configured bulb's switch interface without changing its state."""
    return _bulb_switch_available(read(_endpoint(approved_uid)), approved_uid)


def reported_off_countdown(unit: object, approved_uid: str) -> int | None:
    """Project a configured countdown in minutes, not proof it will run."""
    if (not valid_unit_uid(approved_uid) or not isinstance(unit, Mapping)
            or unit.get("UID") != approved_uid or unit.get("unitType") != _BULB
            or unit.get("isGroupUnit") is not False or unit.get("isConnected") is not True):
        return None
    timer = unit.get("timer")
    if not isinstance(timer, Mapping) or timer.get("timerMode") != "countdown":
        return None
    countdown = timer.get("countdown")
    if not isinstance(countdown, Mapping) or countdown.get("mode") != "turnOff":
        return None
    minutes = countdown.get("time")
    return minutes if type(minutes) is int and 1 <= minutes <= 1440 else None


def switch_bulb(
    approved_uid: str,
    active: bool,
    *,
    read: Callable[[str], object],
    write: Callable[[str, dict], None],
    may_dispatch: Callable[[], bool],
    only_if_off: bool = False,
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
    unit = read(path)
    if not _bulb_switch_available(unit, approved_uid):
        return "lamp_unavailable"
    if not may_dispatch():
        return "not_dispatched"
    if only_if_off and unit["interfaces"]["onOffInterface"]["active"]:
        return "already_on"
    write(path, {"interfaces": {"onOffInterface": {"active": active}}})
    return "accepted"
