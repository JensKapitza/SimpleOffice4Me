"""Pinned network transport for FRITZ!Box TR-064 requests."""
from __future__ import annotations

import hashlib
import hmac
import http.client
import ipaddress
import socket
import ssl
from datetime import datetime, timezone
from functools import partial
import urllib.error
import urllib.parse
import urllib.request

from cryptography import x509


class FritzBoxError(RuntimeError):
    """Actionable FRITZ!Box communication error without credentials."""


def router_addresses(hostname: str, port: int, scheme: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    try:
        rows = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise FritzBoxError("FRITZ!Box-Adresse konnte nicht sicher aufgelöst werden") from exc
    addresses = []
    for row in rows:
        try:
            address = ipaddress.ip_address(row[4][0].split("%", 1)[0])
        except (ValueError, IndexError, TypeError):
            continue
        if address not in addresses:
            addresses.append(address)
    if not addresses:
        raise FritzBoxError("FRITZ!Box-Adresse hat keine gültige Netzwerkadresse")
    for address in addresses:
        mapped = getattr(address, "ipv4_mapped", None)
        if mapped is not None:
            address = mapped
        if address.is_loopback or address.is_link_local or address.is_multicast or address.is_unspecified or address.is_reserved:
            raise FritzBoxError("FRITZ!Box-Adresse löst auf ein gesperrtes Netzwerkziel auf")
        if scheme == "http" and not address.is_private:
            raise FritzBoxError("Unverschlüsseltes TR-064 ist nur für private Router-Adressen erlaubt")
    return addresses


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Never forward router credentials to a redirect destination."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host, *, connect_host, **kwargs):
        self._connect_host = connect_host
        super().__init__(host, **kwargs)

    def connect(self):
        self.sock = socket.create_connection((self._connect_host, self.port), self.timeout)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, *, connect_host, expected_fingerprint="", **kwargs):
        self._connect_host = connect_host
        self._expected_fingerprint = expected_fingerprint
        super().__init__(host, **kwargs)

    def connect(self):
        raw_socket = socket.create_connection((self._connect_host, self.port), self.timeout)
        secured = self._context.wrap_socket(raw_socket, server_hostname=self.host)
        try:
            if self._expected_fingerprint:
                self._verify_router_certificate(secured.getpeercert(binary_form=True))
            self.sock = secured
        finally:
            # Failed verification never leaves a connected socket for HTTP.
            if self.sock is not secured:
                secured.close()

    def _verify_router_certificate(self, der):
        if not der or not hmac.compare_digest(hashlib.sha256(der).hexdigest(), self._expected_fingerprint):
            raise ssl.SSLCertVerificationError("router certificate fingerprint changed")
        try:
            certificate = x509.load_der_x509_certificate(der)
        except ValueError as exc:
            raise ssl.SSLCertVerificationError("router certificate cannot be read") from exc
        now = datetime.now(timezone.utc)
        if not certificate.not_valid_before_utc <= now <= certificate.not_valid_after_utc:
            raise ssl.SSLCertVerificationError("router certificate is outside its validity period")


class PinnedHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, hostname, port, connect_host):
        super().__init__()
        self.hostname, self.port, self.connect_host = hostname, port, connect_host

    def http_open(self, req):
        parsed = urllib.parse.urlsplit(req.full_url)
        if parsed.hostname != self.hostname or (parsed.port or 80) != self.port:
            raise urllib.error.URLError("router endpoint changed")
        return self.do_open(partial(_PinnedHTTPConnection, connect_host=self.connect_host), req)


class PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, hostname, port, connect_host, context, expected_fingerprint=""):
        super().__init__(context=context)
        self.hostname, self.port, self.connect_host = hostname, port, connect_host
        self.expected_fingerprint = expected_fingerprint

    def https_open(self, req):
        parsed = urllib.parse.urlsplit(req.full_url)
        if parsed.hostname != self.hostname or (parsed.port or 443) != self.port:
            raise urllib.error.URLError("router endpoint changed")
        return self.do_open(
            partial(
                _PinnedHTTPSConnection, connect_host=self.connect_host,
                expected_fingerprint=self.expected_fingerprint,
            ), req,
            context=self._context,
        )
