"""Portable, bounded event framing for a future paired device client.

No authentication, routing, network, disk implementation or dispatch lives here.
Use only after an approved transport identifies the device; the client never
chooses a destination. The outbox below relies on the caller's durable storage.
"""
MAX_FRAME = 96
MAX_COUNTER = 0x3FFFFFFF
_EVENT_PREFIX = "SO1"
_ACK_PREFIX = "SO1-ACK"
_INPUT_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789-_"
_HEX_ALPHABET = "0123456789abcdef"


def _counter(value):
    if type(value) is not int or not 1 <= value <= MAX_COUNTER:
        raise ValueError("invalid event counter")
    return value


def _identifier(value, alphabet, low, high):
    if type(value) is not str or not low <= len(value) <= high:
        raise ValueError("invalid event identifier")
    if any(char not in alphabet for char in value):
        raise ValueError("invalid event identifier")
    return value


def _parse(frame, prefix):
    if type(frame) is not bytes or not 1 <= len(frame) <= MAX_FRAME or not frame.endswith(b"\n"):
        raise ValueError("invalid event frame")
    try:
        parts = frame[:-1].decode("ascii").split(" ")
    except (UnicodeError, ValueError):
        raise ValueError("invalid event frame")
    if len(parts) != 3 or parts[0] != prefix:
        raise ValueError("invalid event frame")
    number = parts[1]
    if (not 1 <= len(number) <= 10 or number[0] == "0"
            or any(char not in "0123456789" for char in number)):
        raise ValueError("invalid event counter")
    return _counter(int(number)), parts[2]


def encode_press(counter, input_id):
    return ("%s %d %s\n" % (_EVENT_PREFIX, _counter(counter),
                            _identifier(input_id, _INPUT_ALPHABET, 1, 24))).encode("ascii")


def decode_press(frame):
    counter, input_id = _parse(frame, _EVENT_PREFIX)
    return counter, _identifier(input_id, _INPUT_ALPHABET, 1, 24)


def encode_ack(counter, event_id):
    return ("%s %d %s\n" % (_ACK_PREFIX, _counter(counter),
                            _identifier(event_id, _HEX_ALPHABET, 32, 32))).encode("ascii")


def decode_ack(frame, pending_counter):
    counter, event_id = _parse(frame, _ACK_PREFIX)
    if counter != _counter(pending_counter):
        raise ValueError("acknowledgement does not match pending event")
    return _identifier(event_id, _HEX_ALPHABET, 32, 32)


def encode_reconcile(counter, input_id):
    return ("SO1-SYNC %d %s\n" % (_counter(counter),
                                   _identifier(input_id, _INPUT_ALPHABET, 1, 24))).encode("ascii")


def decode_station_request(frame):
    if frame.startswith(b"SO1-SYNC "):
        counter, input_id = _parse(frame, "SO1-SYNC")
        return counter, _identifier(input_id, _INPUT_ALPHABET, 1, 24), True
    counter, input_id = decode_press(frame)
    return counter, input_id, False


def encode_reconciled(counter, accepted):
    return ("SO1-SYNCED %d %s\n" % (_counter(counter), "accepted" if accepted else "missed")).encode("ascii")


# Only explicit first-time enrollment may write this to an empty store.
NEW_OUTBOX = b"SO1-IDLE 1 -\n"
_STOPPED = b"SO1-STOP\n"


class DeviceOutbox:
    """One pending event per enrolled identity, with no network or disk backend.

    The caller serializes access, scopes the store to exactly one enrollment,
    and supplies atomic durable replacement. A missing/corrupt store is not
    a new enrollment. Only pass receipts from the authenticated counterpart.
    """

    def __init__(self, load, replace):
        self._load = load
        self._replace = replace

    def _state(self):
        value = self._load()
        if type(value) is bytes and value == _STOPPED:
            return None, None
        if type(value) is bytes and value.startswith(b"SO1-IDLE "):
            counter, separator = _parse(value, "SO1-IDLE")
            if separator != "-":
                raise ValueError("invalid outbox state")
            return counter, None
        counter, _ = decode_press(value)
        return counter, value

    def pending(self):
        """Read the exact bytes to retry; an empty/exhausted outbox returns None."""
        return self._state()[1]

    def status(self):
        """Read only: distinguish an open event from ready or exhausted storage."""
        counter, pending = self._state()
        if counter is None:
            return "exhausted"
        return "pending" if pending is not None else "ready"

    def queue(self, input_id):
        """Persist before handing the frame to the sender; never replace a pending event."""
        counter, pending = self._state()
        if counter is None or pending is not None:
            raise ValueError("outbox not ready for a new event")
        frame = encode_press(counter, input_id)
        self._replace(frame)
        return frame

    def acknowledge(self, receipt):
        """Clear only this event, reserving the next number without wraparound."""
        counter, pending = self._state()
        if pending is None:
            raise ValueError("no event awaiting acknowledgement")
        event_id = decode_ack(receipt, counter)
        self._advance(counter)
        return event_id

    def reconcile(self, reply):
        """Close a pending slot silently, only after an authenticated matching reply."""
        counter, pending = self._state()
        acknowledged, outcome = _parse(reply, "SO1-SYNCED")
        if pending is None or acknowledged != counter or outcome not in ("accepted", "missed"):
            raise ValueError("reconciliation does not match pending event")
        self._advance(counter)
        return outcome

    def _advance(self, counter):
        next_state = _STOPPED if counter == MAX_COUNTER else (
            "SO1-IDLE %d -\n" % (counter + 1)).encode("ascii")
        self._replace(next_state)
