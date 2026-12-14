"""Fetch one read-only clock value from an opted-in, directly verified peer."""
from __future__ import annotations

import http.client
import json
import socket
import time
from contextlib import contextmanager
from datetime import datetime
from threading import BoundedSemaphore, Timer
from urllib.parse import urlsplit

from .federation_discovery_endpoint import _connection_for, host_header, normalize_endpoint, resolve_pinned_endpoint
from .federation_local_profile import local_peer_id
from .federation_peer_auth import headers
from .federation_store import FederationStore, sanitize_peer_id
from .federation_trust_store import FederationTrustStore
from .v2.federation_policy import FederationPolicyStore

_PATH = "/federation/v1/remote/clock"
_MAX_RESPONSE = 1024
_TIMEOUT_SECONDS = 4
_REQUEST_SLOTS = BoundedSemaphore(4)
_OBJECT_REF = "service:remote-clock"


def _validated_reply(raw: bytes) -> dict:
    if len(raw) > _MAX_RESPONSE:
        raise ValueError("invalid clock response")

    def unique_fields(pairs):
        fields = {}
        for key, value in pairs:
            if key in fields:
                raise ValueError("invalid clock response")
            fields[key] = value
        return fields

    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)
    except (UnicodeError, RecursionError) as exc:
        raise ValueError("invalid clock response") from exc
    if (not isinstance(value, dict) or set(value) != {"version", "kind", "time", "timezone"}
            or type(value["version"]) is not int or value["version"] != 1 or value["kind"] != "clock"):
        raise ValueError("invalid clock response")
    stamp = value["time"]
    zone = value["timezone"]
    if (not isinstance(stamp, str) or len(stamp) > 40
            or not isinstance(zone, str) or not zone or len(zone) > 64 or not zone.isprintable()):
        raise ValueError("invalid clock response")
    instant = datetime.fromisoformat(stamp)
    if instant.utcoffset() is None or instant.isoformat(timespec="seconds") != stamp:
        raise ValueError("invalid clock response")
    return value


def authorized_clock_peer(root, selected_peer_id: str) -> dict:
    """Return one explicitly enabled peer without performing any network I/O."""
    peer_id = sanitize_peer_id(selected_peer_id)
    if peer_id != selected_peer_id:
        raise ValueError("invalid peer selection")
    store = FederationStore(root)
    peer = store.get_peer(peer_id)
    trust = FederationTrustStore(root).get_trust(peer_id)
    if (not peer or peer.get("enabled") is not True
            or not trust or trust.get("trust_level") not in {"NORMAL", "HIGH"}
            or trust.get("verification_state") not in {"VERIFIED_MUTUAL", "VERIFIED_IN_PERSON", "VERIFIED_ADMIN"}):
        raise PermissionError("clock peer not permitted")
    policy = peer.get("policy")
    clock = policy.get("remote_clock") if isinstance(policy, dict) else None
    if not isinstance(clock, dict) or clock.get("receive") is not True:
        raise PermissionError("clock peer not permitted")
    if not FederationPolicyStore(root).decision(
        [peer_id], scope="metadata", target_peer=peer_id, object_refs=(_OBJECT_REF,),
    ).allowed:
        raise PermissionError("clock peer not permitted")

    return peer


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("peer clock deadline exceeded")
    return remaining


@contextmanager
def _clock_request_slot():
    if not _REQUEST_SLOTS.acquire(blocking=False):
        raise ConnectionError("peer clock client busy")
    try:
        yield
    finally:
        _REQUEST_SLOTS.release()


def _interrupt_io(sock):
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


class _ClockNotShared(PermissionError):
    """The peer explicitly denied or does not expose the requested service."""


def _validate_framing(reply: http.client.HTTPResponse) -> None:
    # http.client can silently fall back to EOF framing for malformed lengths
    # or unsupported transfer codings. Reject ambiguous framing before reading.
    # The email-based HTTP parser can ignore malformed fields and interpret
    # leading whitespace as a continuation of an unrelated header.
    if reply.headers.defects or any("\r" in value or "\n" in value for _, value in reply.headers.raw_items()):
        raise ValueError("invalid clock response")
    if len(reply.headers.get_all("Content-Type", [])) != 1:
        raise ValueError("invalid clock response")
    lengths = reply.headers.get_all("Content-Length", [])
    encodings = reply.headers.get_all("Transfer-Encoding", [])
    if len(lengths) > 1 or len(encodings) > 1 or (lengths and encodings):
        raise ValueError("invalid clock response")
    if lengths:
        length = lengths[0].strip(" \t")
        if (not length.isascii() or not length.isdecimal()
                or reply.length is None or reply.length > _MAX_RESPONSE):
            raise ValueError("invalid clock response")
    if encodings and (encodings[0].lower() != "chunked" or not reply.chunked):
        raise ValueError("invalid clock response")


def _read_clock(origin: str, auth_headers: dict) -> bytes:
    deadline = time.monotonic() + _TIMEOUT_SECONDS
    connection = None
    timer = None
    try:
        _, parsed, port, addresses = resolve_pinned_endpoint(origin, timeout=_remaining(deadline))
        connection = _connection_for("https", addresses[0].compressed, port, parsed.hostname, _remaining(deadline))
        connection.connect()
        remaining = _remaining(deadline)
        # HTTPResponse may detach the socket from the connection on Connection: close.
        # Keep the actual socket so the deadline also covers blocked headers/body reads.
        sock = connection.sock
        sock.settimeout(remaining)
        timer = Timer(remaining, _interrupt_io, args=(sock,))
        timer.daemon = True
        timer.start()
        connection.request("GET", _PATH, headers={
            **auth_headers,
            "Accept": "application/json",
            "Host": host_header(parsed.hostname, port, "https"),
        })
        with connection.getresponse() as reply:
            _remaining(deadline)
            if reply.status in {401, 403, 404}:
                raise _ClockNotShared("clock not shared or unsupported")
            if reply.status != 200 or reply.headers.get_content_type() != "application/json":
                raise ValueError("invalid clock response")
            _validate_framing(reply)
            raw = reply.read(_MAX_RESPONSE + 1)
            _remaining(deadline)
            # Bounded HTTPResponse.read() can return early at EOF without
            # raising IncompleteRead for a declared Content-Length.
            if reply.length not in (None, 0):
                raise ValueError("invalid clock response")
            return raw
    except _ClockNotShared:
        raise
    except (OSError, http.client.HTTPException) as exc:
        raise ConnectionError("clock peer unavailable") from exc
    finally:
        if timer is not None:
            timer.cancel()
        if connection is not None:
            connection.close()


def _authorized_clock_target(root, selected_peer_id: str) -> tuple[str, str]:
    peer = authorized_clock_peer(root, selected_peer_id)
    origin = normalize_endpoint(peer["base_url"])
    address = urlsplit(origin)
    if address.scheme != "https" or address.path:
        raise ValueError("a direct HTTPS peer origin is required")
    token = FederationStore(root).peer_token(peer["peer_id"])
    if not token:
        raise PermissionError("clock peer credential missing")
    return origin, token


def fetch_peer_clock(root, selected_peer_id: str) -> dict:
    """No fallback to local data or another endpoint."""
    origin, token = _authorized_clock_target(root, selected_peer_id)
    with _clock_request_slot():
        raw = _read_clock(origin, headers(local_peer_id(), token, "GET", _PATH))
    value = _validated_reply(raw)
    # The request may have been in flight while an administrator revoked
    # trust or replaced the peer configuration. Do not display that result.
    try:
        current = _authorized_clock_target(root, selected_peer_id)
    except ValueError:
        raise PermissionError("clock peer configuration changed") from None
    if current != (origin, token):
        raise PermissionError("clock peer configuration changed")
    return value
