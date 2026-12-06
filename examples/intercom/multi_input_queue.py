"""Debian-side multi-input storage experiment, not RP2/ESP32 firmware."""
from contextlib import closing, contextmanager
import sqlite3

from device_event_codec import MAX_COUNTER, decode_ack, decode_press, encode_press


def _generation(value):
    return type(value) is str and len(value) == 32 and all(c in "0123456789abcdef" for c in value)


class QueueBusy(ValueError):
    """Press not accepted: caller should indicate busy, without ringing."""


class InputQueue:
    def __init__(self, path, *, capacity=8):
        if type(capacity) is not int or not 1 <= capacity <= 16:
            raise ValueError("invalid input queue capacity")
        self.path = path
        self.capacity = capacity

    @contextmanager
    def _transaction(self, *, write=False, create=False):
        uri = self.path.resolve().as_uri() + ("?mode=rwc" if create else "?mode=rw")
        with closing(sqlite3.connect(uri, uri=True, timeout=3)) as db:
            db.execute("PRAGMA synchronous=FULL")
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db

    def initialize(self):
        """Explicit first enrollment only; existing state cannot be reset here."""
        with self._transaction(write=True, create=True) as db:
            db.execute("CREATE TABLE state (id INTEGER PRIMARY KEY, allocated INTEGER NOT NULL)")
            db.execute("INSERT INTO state VALUES (1, 0)")
            db.execute("CREATE TABLE pending (counter INTEGER PRIMARY KEY, frame BLOB NOT NULL, generation TEXT NOT NULL)")

    @staticmethod
    def _head(db):
        state = db.execute("SELECT allocated FROM state WHERE id=1").fetchone()
        if state is None or type(state[0]) is not int or not 0 <= state[0] <= MAX_COUNTER:
            raise ValueError("invalid input queue state")
        row = db.execute("SELECT counter, frame, generation FROM pending ORDER BY counter LIMIT 1").fetchone()
        if row is not None and (not 1 <= row[0] <= state[0] or decode_press(row[1])[0] != row[0]
                                or not _generation(row[2])):
            raise ValueError("invalid input queue record")
        return row

    def queue(self, local_input, original_generation):
        if not _generation(original_generation):
            raise ValueError("invalid generation")
        with self._transaction(write=True) as db:
            self._head(db)
            last, = db.execute("SELECT allocated FROM state WHERE id=1").fetchone()
            count, = db.execute("SELECT count(*) FROM pending").fetchone()
            if count >= self.capacity:
                raise QueueBusy("input queue full")
            counter = last + 1
            frame = encode_press(counter, local_input)
            db.execute("INSERT INTO pending VALUES (?, ?, ?)", (counter, frame, original_generation))
            db.execute("UPDATE state SET allocated=? WHERE id=1", (counter,))
            return counter

    def pending(self):
        with self._transaction() as db:
            return self._head(db)

    def acknowledge(self, receipt):
        """Only for a receipt from the enrolled authenticated server."""
        with self._transaction(write=True) as db:
            head = self._head(db)
            if head is None:
                raise ValueError("no event awaiting acknowledgement")
            event_id = decode_ack(receipt, head[0])
            db.execute("DELETE FROM pending WHERE counter=?", (head[0],))
            return event_id

    def finish_retired(self, counter):
        """Only after server proves that this counter cannot ring in the future."""
        with self._transaction(write=True) as db:
            head = self._head(db)
            if type(counter) is not int or head is None or head[0] != counter:
                raise ValueError("retirement does not match pending event")
            db.execute("DELETE FROM pending WHERE counter=?", (counter,))
