"""Synthetic intercom integration: one durable active-call receipt per device.

Use a separate, local test database. Store authentication and real archive/media
are not implemented here. A device identity must come from its trusted pairing.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import secrets
import sqlite3

from device_event_codec import MAX_COUNTER
from floor_access import ButtonBinding, create_ring

_SCHEMA = """
CREATE TABLE IF NOT EXISTS device_receipts (
    device TEXT PRIMARY KEY NOT NULL,
    counter INTEGER NOT NULL,
    event TEXT UNIQUE NOT NULL,
    installation TEXT NOT NULL,
    floor TEXT NOT NULL,
    binding_revision INTEGER NOT NULL,
    received INTEGER NOT NULL,
    local_input TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS retired_counters (
    device TEXT PRIMARY KEY NOT NULL,
    counter INTEGER NOT NULL
)
"""


@dataclass(frozen=True)
class Receipt:
    event: str
    received: int
    created: bool


@dataclass(frozen=True)
class Reconciliation:
    receipt: Receipt | None


class RingLedger:
    def __init__(self, path: Path):
        self.path = path
        with self._connect() as conn:
            conn.executescript(_SCHEMA)

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.path, timeout=3)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def accept(self, binding: ButtonBinding, authenticated_device: str, counter: int, now: int) -> Receipt | None:
        if type(counter) is not int or not 1 <= counter <= MAX_COUNTER:
            return None
        ring = create_ring(binding, authenticated_device, secrets.token_hex(16), now)
        if ring is None:
            return None
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._last_receipt(conn, authenticated_device)
            if row:
                if counter < row[0] or now < row[5]:
                    return None
                if counter == row[0]:
                    if (binding.scope.installation, binding.scope.floor, binding.revision, binding.local_input) != (*row[2:5], row[6]):
                        return None
                    return Receipt(row[1], row[5], False)
            retired = conn.execute(
                "SELECT counter FROM retired_counters WHERE device = ?", (authenticated_device,),
            ).fetchone()
            if retired is not None and counter <= retired[0]:
                return None
            conn.execute(
                "INSERT INTO device_receipts VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(device) DO UPDATE SET counter=excluded.counter, event=excluded.event, "
                "installation=excluded.installation, floor=excluded.floor, "
                "binding_revision=excluded.binding_revision, received=excluded.received, local_input=excluded.local_input",
                (authenticated_device, counter, ring.event, binding.scope.installation,
                 binding.scope.floor, binding.revision, now, binding.local_input),
            )
            return Receipt(ring.event, now, True)


    @staticmethod
    def _last_receipt(conn, device):
        return conn.execute(
            "SELECT counter, event, installation, floor, binding_revision, received, local_input "
            "FROM device_receipts WHERE device = ?", (device,),
        ).fetchone()

    def active_event_time(self, binding: ButtonBinding, event: str, now: int, lifetime: int) -> int | None:
        """Read the newest receipt only; never create one from a media request."""
        if binding.enabled:
            with self._connect() as conn:
                row = self._last_receipt(conn, binding.device)
            if row and (
                event, binding.scope.installation, binding.scope.floor, binding.revision, binding.local_input
            ) == (row[1], *row[2:5], row[6]) and row[5] <= now < row[5] + lifetime:
                return row[5]
        return None

    def active_event(self, binding: ButtonBinding, event: str, now: int, lifetime: int) -> bool:
        return self.active_event_time(binding, event, now, lifetime) is not None

    def reconcile_after_disconnect(
        self, binding: ButtonBinding, authenticated_device: str, counter: int,
    ) -> Reconciliation | None:
        """Resolve a pending counter without ever creating a ring.

        Already accepted returns the prior receipt for the same binding.
        Otherwise retire the unseen counter atomically. None means denied.
        """
        if (type(counter) is not int or not 1 <= counter <= MAX_COUNTER
                or not binding.enabled or binding.device != authenticated_device):
            return None
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._last_receipt(conn, authenticated_device)
            if row is not None:
                if counter == row[0]:
                    if (binding.scope.installation, binding.scope.floor, binding.revision, binding.local_input) != (*row[2:5], row[6]):
                        return None
                    return Reconciliation(Receipt(row[1], row[5], False))
                if counter < row[0]:
                    return Reconciliation(None)
            conn.execute(
                "INSERT INTO retired_counters VALUES (?, ?) ON CONFLICT(device) "
                "DO UPDATE SET counter=max(retired_counters.counter, excluded.counter)",
                (authenticated_device, counter),
            )
            return Reconciliation(None)
