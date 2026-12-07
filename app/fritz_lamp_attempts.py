"""Persistent at-most-once boundary for the trial local copy-to-lamp action."""
from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .fritz_lamp_contract import reported_off_countdown, switch_actuator
from .fritz_lamp_tls import DispatchCancelled, GatewayError


class LampAttempts:
    """Claim before the first write; a crash leaves an intentionally ambiguous receipt."""

    def __init__(self, filename: Path):
        self._path = filename

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self._path, timeout=3)
        try:
            with db:
                db.execute(
                    """CREATE TABLE IF NOT EXISTS local_lamp_attempt (
                       identity TEXT PRIMARY KEY,
                       reserved_at TEXT NOT NULL,
                       state TEXT NOT NULL CHECK(state IN ('reserved', 'accepted', 'not_sent', 'unconfirmed'))
                    )"""
                )
                yield db
        finally:
            db.close()

    @staticmethod
    def _identity(account_id: int, event_id: str) -> str:
        if (
            type(account_id) is not int or account_id <= 0
            or not isinstance(event_id, str) or not 1 <= len(event_id) <= 200
        ):
            raise ValueError("invalid lamp event identity")
        # The pilot permits only one lamp action per confirmed copy/account.
        # Config and rule revisions cannot make a prior copy eligible twice.
        return hashlib.sha256(f"local-copy-lamp\0{account_id}\0{event_id}".encode()).hexdigest()

    def claim(self, account_id: int, event_id: str) -> bool:
        key = self._identity(account_id, event_id)
        with self._connect() as db:
            result = db.execute(
                "INSERT OR IGNORE INTO local_lamp_attempt VALUES (?, ?, 'reserved')",
                (key, datetime.now(timezone.utc).isoformat()),
            )
            return result.rowcount == 1

    def finish(self, account_id: int, event_id: str, outcome: str) -> None:
        if outcome not in {"accepted", "not_sent", "unconfirmed"}:
            raise ValueError("invalid lamp outcome")
        key = self._identity(account_id, event_id)
        with self._connect() as db:
            db.execute("UPDATE local_lamp_attempt SET state=? WHERE identity=? AND state='reserved'", (outcome, key))

    def status(self, account_id: int, event_id: str) -> str | None:
        key = self._identity(account_id, event_id)
        with self._connect() as db:
            row = db.execute("SELECT state FROM local_lamp_attempt WHERE identity=?", (key,)).fetchone()
            if row is None:
                return None
            return "unconfirmed" if row[0] == "reserved" else row[0]


class _Duplicate(Exception):
    pass


def dispatch_lamp(
    attempts: LampAttempts,
    account_id: int,
    event_id: str,
    approved_uid: str,
    active: bool,
    *,
    gateway,
    session: str,
    may_dispatch: Callable[[], bool],
    required_off_countdown: int | None = None,
) -> str:
    """Caller supplies an authenticated confirmed event and its final eligibility callback."""
    if not may_dispatch():
        return "not_dispatched"
    if (previous := attempts.status(account_id, event_id)) is not None:
        return previous

    if required_off_countdown is not None and (
        active is not True or type(required_off_countdown) is not int or not 1 <= required_off_countdown <= 1440
    ):
        raise ValueError("invalid required switch-off countdown")

    def write(path, body):
        if not attempts.claim(account_id, event_id):
            raise _Duplicate()
        try:
            gateway.write_state(path, body["interfaces"]["onOffInterface"]["active"],
                                session=session, may_dispatch=may_dispatch)
        except DispatchCancelled:
            attempts.finish(account_id, event_id, "not_sent")
            raise
        except GatewayError:
            attempts.finish(account_id, event_id, "unconfirmed")
            raise
        else:
            attempts.finish(account_id, event_id, "accepted")

    try:
        if required_off_countdown is not None:
            unit = gateway.read_unit_configuration(approved_uid, session=session, may_dispatch=may_dispatch)
            if not may_dispatch():
                return "not_dispatched"
            if reported_off_countdown(unit, approved_uid) != required_off_countdown:
                return "countdown_unverified"
        return switch_actuator(
            approved_uid, active, may_dispatch=may_dispatch, only_if_off=required_off_countdown is not None,
            read=lambda path: gateway.read_unit(path, session=session, may_dispatch=may_dispatch),
            write=write,
        )
    except _Duplicate:
        return attempts.status(account_id, event_id) or "unconfirmed"
    except DispatchCancelled:
        return "not_dispatched"
    except GatewayError:
        return attempts.status(account_id, event_id) or "lamp_unavailable"
