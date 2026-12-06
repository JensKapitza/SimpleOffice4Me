"""Private headless pairing prototype; the transport authenticates both peers.

Only the master process may call connect_edge. Its principal input must be
the authenticated transport fingerprint, never metadata provided by a relay.
"""
from contextlib import closing
from dataclasses import dataclass
import re
import sqlite3
from threading import RLock
import time


@dataclass(frozen=True)
class Station:
    name: str
    floor: str
    role: str


class MasterPairing:
    MAX_SECONDS = 30

    def __init__(self, path, prepared, *, clock=time.monotonic):
        self._path, self._prepared, self._clock = path, dict(prepared), clock
        self._lock = RLock()
        self._pressed, self._deadline = False, 0
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS paired (principal TEXT PRIMARY KEY, "
                       "name TEXT NOT NULL UNIQUE, floor TEXT NOT NULL, role TEXT NOT NULL)")

    def connect_edge(self, pressed):
        """One press opens a short window; holding never refreshes it."""
        if type(pressed) is not bool:
            raise TypeError("GPIO level must be a bool")
        with self._lock:
            if pressed and not self._pressed:
                self._deadline = self._clock() + self.MAX_SECONDS
            elif not pressed:
                self._deadline = 0
            self._pressed = pressed

    def accept(self, verified_principal):
        """Return persisted pairing for its own station, or commit a new one."""
        if not isinstance(verified_principal, str) or not re.fullmatch(r"[a-f0-9]{64}", verified_principal):
            return None
        with self._lock, closing(sqlite3.connect(self._path)) as db, db:
            row = db.execute("SELECT name, floor, role FROM paired WHERE principal = ?",
                             (verified_principal,)).fetchone()
            expected = self._prepared.get(verified_principal)
            if row:
                # Read-only recovery after a lost response. No authorization if
                # an administrator removed or changed the prepared identity.
                return expected if Station(*row) == expected else None
            if (not self._pressed or self._clock() >= self._deadline
                    or expected is None):
                return None
            try:
                db.execute("INSERT INTO paired VALUES (?, ?, ?, ?)",
                           (verified_principal, expected.name, expected.floor, expected.role))
            except sqlite3.IntegrityError:
                return None
            self._deadline = 0  # one new device per press
            return expected
