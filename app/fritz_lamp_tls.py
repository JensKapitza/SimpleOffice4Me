"""Candidate transport for one explicitly configured local Smart Home gateway."""
from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import re
import socket
import ssl
import threading
import time
from collections.abc import Callable
from urllib.parse import quote, urlencode

from defusedxml import ElementTree as SafeET
from defusedxml.common import DefusedXmlException

from .fritz_lamp_contract import valid_unit_uid

_PRIVATE = tuple(ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
_HOST = re.compile(r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", re.ASCII)
_UNIT_LIST = "/api/v0/smarthome/overview/units"
_UNIT_PATH = re.compile(r"/api/v0/smarthome/overview/units/(?:[A-Za-z0-9_-]|%20|%3A){1,192}", re.ASCII)
_MAX_BODY = 64 * 1024
_WIRE_BUDGET = 6.0
_LOGIN = "/login_sid.lua?version=2"
_SID = re.compile(r"[0-9a-fA-F]{16}", re.ASCII)
_CHALLENGE = re.compile(r"2\$([0-9]{1,7})\$([0-9a-fA-F]{2,128})\$([0-9]{1,7})\$([0-9a-fA-F]{2,128})", re.ASCII)
_ZERO = "0" * 16


class GatewayError(RuntimeError):
    """A redacted failure suitable for the workflow history."""


class GatewayCertificateError(GatewayError):
    """The configured HTTPS certificate or hostname could not be verified."""


class GatewayLoginDenied(GatewayError):
    """The gateway rejected login or did not return Smart Home write rights."""


class GatewayLoginCooldown(GatewayError):
    """A login is temporarily blocked; this attempt has not logged in."""


class GatewaySessionRejected(GatewayError):
    """A cached session was denied; only a later distinct action may log in again."""


class DispatchCancelled(GatewayError):
    """No HTTP request was sent after the last eligibility check."""


def _validate_response_framing(response: http.client.HTTPResponse) -> None:
    lengths = response.headers.get_all("Content-Length", [])
    encodings = response.headers.get_all("Transfer-Encoding", [])
    if lengths and (
        len(lengths) != 1 or not re.fullmatch(r"[0-9]+", lengths[0].strip(" \t")) or response.length is None
    ):
        raise GatewayError("gateway returned ambiguous response framing")
    if encodings and (
        lengths or len(encodings) != 1 or encodings[0].strip(" \t").lower() != "chunked" or not response.chunked
    ):
        raise GatewayError("gateway returned ambiguous response framing")


def _unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate gateway JSON member")
        result[key] = value
    return result


def _reject_json_constant(value):
    raise ValueError("non-finite gateway JSON value")


def _response(challenge: str, password: str) -> str:
    m = _CHALLENGE.fullmatch(challenge)
    if not m:
        raise GatewayError("gateway does not supply a supported login challenge")
    rounds_a, salt_a, rounds_b, salt_b = m.groups()
    if any(not 1 <= int(rounds) <= 1_000_000 for rounds in (rounds_a, rounds_b)):
        raise GatewayError("gateway login challenge is out of range")
    if len(salt_a) % 2 or len(salt_b) % 2:
        raise GatewayError("gateway login challenge is invalid")
    intermediate = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_a), int(rounds_a))
    result = hashlib.pbkdf2_hmac("sha256", intermediate, bytes.fromhex(salt_b), int(rounds_b))
    return f"{salt_b}${result.hex()}"


def _session_xml(raw: bytes):
    # Router login XML has a fixed UTF-8 contract and uses no DTD or entities.
    try:
        decoded = raw.decode("utf-8")
        root = SafeET.fromstring(decoded, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    except (UnicodeError, ValueError, SafeET.ParseError, DefusedXmlException):
        raise GatewayError("gateway login response is invalid") from None
    if root.tag != "SessionInfo":
        raise GatewayError("gateway login response is invalid")
    return root


def _session_text(root, tag: str) -> str:
    fields = root.findall(tag)
    if len(fields) > 1 or (fields and len(fields[0])):
        raise GatewayError("gateway login response is ambiguous")
    return (fields[0].text or "") if fields else ""


def _has_home_write_right(root) -> bool:
    containers = root.findall("Rights")
    if len(containers) != 1:
        return False
    rights = list(containers[0])
    if len(rights) % 2:
        return False
    seen = {}
    for name, access in zip(rights[::2], rights[1::2]):
        if (name.tag != "Name" or access.tag != "Access" or len(name) or len(access)
                or not name.text or name.text in seen or access.text is None):
            return False
        seen[name.text] = access.text
    return seen.get("HomeAuto") == "2"


class _StrictChunkedResponse(http.client.HTTPResponse):
    def _read_next_chunk_size(self):
        # int(..., 16) also accepts signs, prefixes, underscores and bare LF.
        line = self.fp.readline(_MAX_BODY + 1)
        if len(line) > _MAX_BODY or not line.endswith(b"\r\n"):
            raise http.client.IncompleteRead(b"")
        size, separator, _extension = line[:-2].partition(b";")
        if separator:
            size = size.rstrip(b" \t")  # RFC 9112 permits BWS before an extension.
        if not re.fullmatch(rb"[0-9A-Fa-f]+", size):
            raise http.client.IncompleteRead(b"")
        return int(size, 16)

    def _get_chunk_left(self):
        # The stdlib discards two bytes after each chunk without checking CRLF.
        chunk_left = self.chunk_left
        if not chunk_left:
            if chunk_left is not None and self._safe_read(2) != b"\r\n":
                raise http.client.IncompleteRead(b"")
            chunk_left = self._read_next_chunk_size()
            if chunk_left == 0:
                self._read_and_discard_trailer()
                self._close_conn()
                chunk_left = None
            self.chunk_left = chunk_left
        return chunk_left

    def _read_and_discard_trailer(self):
        # http.client tolerates EOF and bare LF here. An incomplete final chunk
        # must not turn a sent lamp command into an accepted receipt.
        remaining = _MAX_BODY
        while remaining:
            line = self.fp.readline(remaining + 1)
            if len(line) > remaining or not line.endswith(b"\r\n"):
                raise http.client.IncompleteRead(b"")
            if line == b"\r\n":
                return
            remaining -= len(line)
        raise http.client.IncompleteRead(b"")


class _LocalHttpsConnection(http.client.HTTPSConnection):
    response_class = _StrictChunkedResponse

    def __init__(self, hostname: str, address: str, context: ssl.SSLContext):
        super().__init__(hostname, port=443, timeout=3, context=context)
        self._approved_address = address

    def connect(self) -> None:
        sock = socket.create_connection((self._approved_address, self.port), self.timeout)
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            raise


class LampGateway:
    def __init__(self, hostname: str, address: str, *, trust_pem: str | None = None):
        """Use a configured private IP and verify the independently configured TLS name."""
        try:
            ip = ipaddress.IPv4Address(address)
        except ipaddress.AddressValueError:
            raise ValueError("gateway requires a configured local IPv4 address") from None
        if not any(ip in network for network in _PRIVATE):
            raise ValueError("gateway address is not on a private IPv4 network")
        if not isinstance(hostname, str) or len(hostname) > 253 or not _HOST.fullmatch(hostname):
            raise ValueError("invalid gateway TLS hostname")
        ctx = ssl.create_default_context(cadata=trust_pem)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        self._hostname = hostname
        self._address = str(ip)
        self._tls = ctx

    def open_session(self, username: str, password: str, *, may_dispatch: Callable[[], bool]) -> str:
        """One login attempt. Session storage/cooldown belong to the local integration."""
        if not username or not password or len(username) > 128 or len(password) > 256:
            raise ValueError("invalid gateway credentials")
        first = _session_xml(self._send("GET", _LOGIN, None, {"Accept": "application/xml"}, may_dispatch))
        if _session_text(first, "BlockTime") != "0":
            raise GatewayLoginCooldown("gateway login temporarily unavailable")
        response = _response(_session_text(first, "Challenge"), password)
        payload = urlencode({"username": username, "response": response}).encode("ascii")
        headers = {"Accept": "application/xml", "Content-Type": "application/x-www-form-urlencoded"}
        session = _session_xml(self._send("POST", _LOGIN, payload, headers, may_dispatch))
        sid = _session_text(session, "SID")
        if not _SID.fullmatch(sid) or sid == _ZERO or not _has_home_write_right(session):
            raise GatewayLoginDenied("gateway login did not grant Smart Home write access")
        return sid

    @staticmethod
    def _session_headers(session: str) -> dict[str, str]:
        if not isinstance(session, str) or not _SID.fullmatch(session) or session == _ZERO:
            raise ValueError("invalid gateway session")
        return {"Accept": "application/json", "Authorization": f"AVM-SID {session}"}

    @classmethod
    def _unit_headers(cls, path: str, session: str) -> dict[str, str]:
        if not isinstance(path, str) or not _UNIT_PATH.fullmatch(path):
            raise ValueError("invalid lamp endpoint")
        return cls._session_headers(session)

    def _read_json(self, path, headers, may_dispatch, *, max_body=_MAX_BODY):
        raw = self._send("GET", path, None, headers, may_dispatch,
                         json_response=True, max_body=max_body)
        try:
            return json.loads(raw, object_pairs_hook=_unique_json_object, parse_constant=_reject_json_constant)
        except (ValueError, RecursionError):
            raise GatewayError("gateway unit response is invalid") from None

    def read_units(self, *, session: str, may_dispatch: Callable[[], bool]) -> object:
        return self._read_json(_UNIT_LIST, self._session_headers(session), may_dispatch, max_body=512 * 1024)

    def read_unit(self, path: str, *, session: str, may_dispatch: Callable[[], bool]) -> object:
        return self._read_json(path, self._unit_headers(path, session), may_dispatch)

    def read_unit_configuration(self, uid: str, *, session: str, may_dispatch: Callable[[], bool]) -> object:
        """Read configuration of exactly the locally selected unit; no write equivalent."""
        if not valid_unit_uid(uid):
            raise ValueError("invalid lamp identifier")
        path = "/api/v0/smarthome/configuration/units/" + quote(uid, safe="")
        return self._read_json(path, self._session_headers(session), may_dispatch)

    def write_state(self, path: str, active: bool, *, session: str, may_dispatch: Callable[[], bool]) -> None:
        if type(active) is not bool:
            raise ValueError("invalid lamp state")
        headers = self._unit_headers(path, session)
        headers["Content-Type"] = "application/json"
        body = json.dumps({"interfaces": {"onOffInterface": {"active": active}}}).encode("utf-8")
        if self._send("PUT", path, body, headers, may_dispatch, max_body=0):
            raise GatewayError("gateway returned an unconfirmed lamp response")

    def _send(self, method, path, body, headers, may_dispatch, *, max_body=_MAX_BODY, json_response=False):
        if not may_dispatch():
            raise DispatchCancelled("lamp action is no longer eligible")
        deadline = time.monotonic() + _WIRE_BUDGET
        timer = None
        conn = _LocalHttpsConnection(self._hostname, self._address, self._tls)
        try:
            conn.connect()
            if not may_dispatch():
                raise DispatchCancelled("lamp action is no longer eligible")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise GatewayError("gateway request timed out")
            # Retain the socket even if http.client detaches it while reading the response.
            wire = conn.sock

            def stop_read():
                try:
                    wire.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

            timer = threading.Timer(remaining, stop_read)
            timer.daemon = True
            timer.start()
            conn.request(method, path, body=body, headers=headers)
            with conn.getresponse() as response:
                if response.status in (401, 403) and path != _LOGIN:
                    raise GatewaySessionRejected("gateway session was rejected")
                if response.status != 200:
                    raise GatewayError("gateway did not accept the lamp request")
                if json_response and response.headers.get_content_type() != "application/json":
                    raise GatewayError("gateway returned an unsupported response")
                _validate_response_framing(response)
                data = response.read(max_body + 1)
                if time.monotonic() >= deadline:
                    raise GatewayError("gateway request timed out")
                if len(data) > max_body:
                    raise GatewayError("gateway response does not match the expected size")
                # Bounded reads can return early at EOF without raising IncompleteRead.
                if response.length not in (None, 0):
                    raise GatewayError("gateway response ended before the declared size")
                return data
        except ssl.SSLCertVerificationError:
            raise GatewayCertificateError("gateway TLS verification failed") from None
        except (OSError, http.client.HTTPException, ValueError):
            raise GatewayError("gateway connection or response failed") from None
        finally:
            if timer is not None:
                timer.cancel()
            conn.close()
