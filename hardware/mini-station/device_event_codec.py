"""Portable, bounded event framing for a future paired device client.

This module does not authenticate, route, sign, connect, store or trigger anything.
Use only after an approved transport identifies the device; the client never
chooses a destination. Counter values are persisted by the caller.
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
