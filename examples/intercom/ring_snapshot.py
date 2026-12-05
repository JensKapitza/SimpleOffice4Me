"""Private in-memory delivery of one snapshot for an already answered ring.

Run on a separate TLS listener, never on the ring/chime connection.
"""
import hashlib
import hmac
from io import BytesIO
import re
import socket
import ssl
import struct
from threading import Lock
import time

from floor_access import CALL_SECONDS
from station_receiver import valid_fingerprint

_MAX_IMAGE = 384 * 1024
_MAX_DIMENSION = 640
_ACCEPT_SECONDS = 20
_TIMEOUT = 2
_HEADER = struct.Struct("!4s16sI")
_MARKER = b"SOJ1"


def _event_bytes(event):
    if not isinstance(event, str) or re.fullmatch(r"[a-f0-9]{32}", event) is None:
        raise ValueError("invalid event")
    return bytes.fromhex(event)


def _timeout(channel, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("snapshot deadline exceeded")
    channel.settimeout(remaining)


def _read(channel, size, deadline):
    data = bytearray()
    while len(data) < size:
        _timeout(channel, deadline)
        chunk = channel.recv(min(size - len(data), 16 * 1024))
        if not chunk:
            raise OSError("incomplete snapshot")
        data.extend(chunk)
    return bytes(data)


def _jpeg(image):
    # Load only a bounded, single JPEG with modest dimensions, then discard
    # camera metadata and any trailing bytes by re-encoding the decoded pixels.
    from PIL import Image

    if not (image.startswith(b"\xff\xd8") and image.endswith(b"\xff\xd9")):
        raise ValueError("invalid snapshot")
    try:
        with Image.open(BytesIO(image), formats=["JPEG"]) as preview:
            if (min(preview.size) < 1 or max(preview.size) > _MAX_DIMENSION
                    or preview.width * preview.height > 640 * 480):
                raise ValueError("oversized snapshot dimensions")
            preview.load()
            saved = BytesIO()
            pixels = preview.convert("RGB")
            pixels.info.clear()
            pixels.save(saved, format="JPEG", quality=80)
    except Image.DecompressionBombError:
        raise ValueError("oversized snapshot dimensions") from None
    result = saved.getvalue()
    if len(result) > _MAX_IMAGE:
        raise ValueError("oversized normalized snapshot")
    return result


def _peer_is(channel, fingerprint):
    certificate = channel.getpeercert(binary_form=True)
    return (channel.version() == "TLSv1.3" and bool(certificate)
            and hmac.compare_digest(hashlib.sha256(certificate).hexdigest(), fingerprint))


def send_snapshot(endpoint, context, server_name, floor_pin, event, jpeg):
    """Send only to the same locally enrolled floor; no retries or fallback."""
    if (context.verify_mode != ssl.CERT_REQUIRED or not context.check_hostname
            or not valid_fingerprint(floor_pin) or type(jpeg) is not bytes
            or not 1 <= len(jpeg) <= _MAX_IMAGE):
        raise ValueError("invalid snapshot delivery setup")
    from run_station import local_endpoint

    endpoint = local_endpoint(*endpoint)
    header = _HEADER.pack(_MARKER, _event_bytes(event), len(jpeg))
    deadline = time.monotonic() + _TIMEOUT
    with socket.create_connection(endpoint, timeout=_TIMEOUT) as raw:
        _timeout(raw, deadline)
        with context.wrap_socket(raw, server_hostname=server_name) as channel:
            if not _peer_is(channel, floor_pin):
                return False
            _timeout(channel, deadline)
            channel.sendall(header)
            _timeout(channel, deadline)
            channel.sendall(jpeg)
            return _read(channel, 1, deadline) == b"K"


class RingSnapshotReceiver:
    def __init__(self, ledger, binding, door_pin, *, clock=time.time):
        if not valid_fingerprint(door_pin):
            raise ValueError("invalid local snapshot pairing")
        self._ledger, self._binding, self._pin = ledger, binding, door_pin
        self._clock = clock
        self._latest = None
        self._lock = Lock()

    def _active(self, event, seconds):
        return self._ledger.active_event(self._binding, event, int(self._clock()), seconds)

    def exchange(self, channel, _received=None):
        """Accept only the enrolled door for this floor's recent current ring."""
        if (not isinstance(channel, ssl.SSLSocket) or not channel.server_side
                or channel.context.verify_mode != ssl.CERT_REQUIRED or not _peer_is(channel, self._pin)):
            return False
        deadline = time.monotonic() + _TIMEOUT
        try:
            kind, key, size = _HEADER.unpack(_read(channel, _HEADER.size, deadline))
            event = key.hex()
            if kind != _MARKER or not 1 <= size <= _MAX_IMAGE or not self._active(event, _ACCEPT_SECONDS):
                return False
            image = _jpeg(_read(channel, size, deadline))
            with self._lock:
                _timeout(channel, deadline)
                if (not self._active(event, _ACCEPT_SECONDS)
                        or (self._latest is not None and self._latest[0] == event)):
                    return False
                self._latest = (event, image)
                channel.sendall(b"K")
            return True
        except (OSError, ValueError):
            return False

    def clear(self):
        with self._lock:
            self._latest = None

    def display_lease(self, viewer, event=None):
        """Read only for the already authenticated and enrolled floor display."""
        if (viewer.configuration_admin or not viewer.content_role or not viewer.floor_key_confirmed
                or viewer.scope != self._binding.scope):
            return None
        with self._lock:
            if self._latest is None:
                return None
            event_id, image = self._latest
            now = self._clock()
            received = self._ledger.active_event_time(self._binding, event_id, int(now), CALL_SECONDS)
            if received is None:
                self._latest = None
                return None
            if event is not None and event != event_id:
                return None
            lease = min(2000, int((received + CALL_SECONDS - now) * 1000))
            return (image, lease) if lease > 0 else None

    def snapshot(self, viewer, event):
        approved = self.display_lease(viewer, event)
        return approved[0] if approved is not None else None
