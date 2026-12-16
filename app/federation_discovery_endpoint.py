"""Validation and pinned HTTP access for federation discovery targets.

Direct discovery deliberately accepts an administrator supplied host, but it must
never turn into an unrestricted server-side URL fetch. DNS is resolved once per
candidate, every returned address is checked, and the actual HTTP connection is
pinned to one of those checked addresses to avoid DNS-rebinding between
validation and connect.
"""
import http.client
import ipaddress
import json
import math
import re
import socket
import ssl
import time
import threading
from itertools import chain
from urllib.parse import urlsplit, urlunsplit

from . import federation_network as _network

_DISCOVERY_PATH = "/.well-known/simpleoffice-federation"
_MAX_DISCOVERY_RESPONSE = 1024 * 1024
_USER_AGENT = "SimpleOffice4Me-Federation-Discovery/1"
_SHARED_IPV4 = ipaddress.ip_network("100.64.0.0/10")
_BASE_PATH_SEGMENT = re.compile(r"^[A-Za-z0-9._~-]{1,80}$")
_DNS_LOOKUP_SLOTS = threading.BoundedSemaphore(16)


def _hostname(value):
    host = str(value or "").strip().rstrip(".")
    if not host or "%" in host:
        raise ValueError("invalid peer endpoint host")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        try:
            host = host.encode("idna").decode("ascii").lower()
        except UnicodeError as exc:
            raise ValueError("invalid peer endpoint host") from exc
        labels = host.split(".")
        if len(host) > 253 or any(
            not label
            or len(label) > 63
            or label.startswith("-")
            or label.endswith("-")
            or any(not (char.isalnum() or char == "-") for char in label)
            for label in labels
        ):
            raise ValueError("invalid peer endpoint host")
        return host
    return address.compressed


def _base_path(value):
    path = str(value or "")
    if path in {"", "/"}:
        return ""
    if len(path) > 256 or not path.startswith("/") or "\\" in path or "%" in path:
        raise ValueError("invalid peer endpoint base path")
    parts = path.strip("/").split("/")
    if any(part in {"", ".", ".."} or not _BASE_PATH_SEGMENT.fullmatch(part) for part in parts):
        raise ValueError("invalid peer endpoint base path")
    return "/" + "/".join(parts)


def normalize_endpoint(value):
    """Return a canonical federation server base URL, optionally with base path."""
    value = str(value or "").strip()
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError("invalid whitespace or control character in peer endpoint")
    if "://" not in value:
        value = "https://" + value
    parsed = urlsplit(value)
    if parsed.scheme not in {"https", "http"} or not parsed.hostname:
        raise ValueError("invalid peer endpoint")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("credentials are not allowed in peer endpoint")
    if parsed.query or parsed.fragment:
        raise ValueError("peer endpoint must not contain query or fragment")
    # urlsplit is a parser, not an authority validator. In particular older
    # runtimes accept text after a closing bracket and IPvFuture host literals.
    if "[" in parsed.netloc or "]" in parsed.netloc:
        if not re.fullmatch(r"\[[0-9A-Fa-f:.]+\](?::[0-9]+)?", parsed.netloc):
            raise ValueError("invalid peer endpoint IPv6 authority")
    if parsed.netloc.endswith(":"):
        raise ValueError("invalid peer endpoint port")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("invalid peer endpoint port") from exc
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("invalid peer endpoint port")
    host = _hostname(parsed.hostname)
    netloc = _format_host(host)
    if port is not None:
        netloc = f"{netloc}:{port}"
    return urlunsplit((parsed.scheme, netloc, _base_path(parsed.path), "", ""))


def _format_host(host):
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return host
    return f"[{address.compressed}]" if address.version == 6 else address.compressed


class _DNSResolutionTimeout(TimeoutError):
    """DNS did not complete; no HTTP transport has been attempted."""


class _DNSCapacityError(_DNSResolutionTimeout):
    """Local resolver saturation, not a failure of either transport."""


def _getaddrinfo_bounded(host, port, timeout):
    if not _DNS_LOOKUP_SLOTS.acquire(blocking=False):
        raise _DNSCapacityError("DNS lookup capacity exhausted")
    result = {}
    completed = threading.Event()

    def resolve():
        try:
            result["rows"] = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            result["error"] = exc
        finally:
            _DNS_LOOKUP_SLOTS.release()
            completed.set()

    try:
        worker = threading.Thread(target=resolve, name="federation-diagnostic-dns", daemon=True)
        worker.start()
    except (RuntimeError, OSError) as exc:
        _DNS_LOOKUP_SLOTS.release()
        # A local worker failure is not a reason to retry over HTTP.
        raise ValueError("DNS resolver worker unavailable") from exc
    if not completed.wait(max(0.1, min(float(timeout), 30.0))):
        raise _DNSResolutionTimeout("DNS resolution timed out")
    if "error" in result:
        raise result["error"]
    return result.get("rows", [])


def _resolve_addresses(host, port, timeout=None):
    try:
        return [ipaddress.ip_address(host)]
    except ValueError:
        pass
    try:
        rows = (
            _getaddrinfo_bounded(host, port, timeout)
            if timeout is not None
            else socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        )
    except _DNSResolutionTimeout:
        raise
    except TimeoutError as exc:
        raise _DNSResolutionTimeout("DNS resolution timed out") from exc
    except OSError as exc:
        raise ValueError("peer endpoint cannot be resolved") from exc
    addresses = []
    for row in rows:
        try:
            address = ipaddress.ip_address(row[4][0].split("%", 1)[0])
        except (ValueError, IndexError, TypeError):
            continue
        if address not in addresses:
            addresses.append(address)
    if not addresses:
        raise ValueError("peer endpoint has no usable network address")
    return addresses


def _validate_address(address, allow_private, allow_loopback):
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    if address.is_loopback:
        if allow_loopback:
            return
        raise ValueError("loopback federation discovery is disabled")
    if address.is_link_local or address.is_multicast or address.is_unspecified or address.is_reserved:
        raise ValueError("peer endpoint resolves to a forbidden network address")
    if address.version == 4 and address in _SHARED_IPV4:
        if allow_private:
            return
        raise ValueError("shared/private federation discovery requires explicit local-target permission")
    if address.is_private and not allow_private:
        raise ValueError("private federation discovery requires the admin opt-in (peer discovery, network settings)")
    if not address.is_global and not address.is_private:
        raise ValueError("peer endpoint resolves to a non-public network address")


def _validated_target(value, *, allow_private=None, allow_loopback=None, dns_timeout=None):
    base_url = normalize_endpoint(value)
    parsed = urlsplit(base_url)
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if allow_private is None:
        allow_private = _network.allow_private_targets()
    if allow_loopback is None:
        allow_loopback = _network.allow_loopback()
    addresses = _resolve_addresses(parsed.hostname, port, timeout=dns_timeout)
    for address in addresses:
        _validate_address(address, bool(allow_private), bool(allow_loopback))
    return base_url, parsed, port, addresses


def validate_discovery_endpoint(value):
    """Validate a direct-discovery destination without opening a connection."""
    base_url, _parsed, _port, _addresses = _validated_target(value)
    return base_url


def resolve_pinned_endpoint(value, *, timeout=5):
    """Resolve and validate an explicitly configured peer target for a pinned request."""
    return _validated_target(value, dns_timeout=timeout)


class _TLSContextError(OSError):
    """Local TLS setup failure, before any connection was attempted."""


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS connection to a checked IP while verifying TLS for the original host."""

    def __init__(self, connect_host, port, server_hostname, timeout):
        self._server_hostname = server_hostname
        try:
            context = ssl.create_default_context()
        except OSError as exc:
            raise _TLSContextError("TLS context initialization failed") from exc
        super().__init__(
            connect_host,
            port=port,
            timeout=timeout,
            context=context,
        )

    def connect(self):
        deadline = time.monotonic() + self.timeout if self.timeout is not None else None
        self.sock = self._create_connection(
            (self.host, self.port), self.timeout, self.source_address
        )
        try:
            if self._tunnel_host:
                self._tunnel()
            # TCP and TLS must share the caller's connection budget. Otherwise
            # a slow TCP connect grants the TLS handshake a second full timeout.
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("HTTPS connection deadline exceeded")
                self.sock.settimeout(remaining)
            self.sock = self._context.wrap_socket(
                self.sock, server_hostname=self._server_hostname
            )
            if deadline is not None:
                # Preserve the existing per-operation timeout for HTTP callers.
                self.sock.settimeout(self.timeout)
        except BaseException:
            self.close()
            raise


def _connection_for(scheme, connect_host, port, server_hostname, timeout):
    if scheme == "https":
        return _PinnedHTTPSConnection(connect_host, port, server_hostname, timeout)
    return http.client.HTTPConnection(connect_host, port=port, timeout=timeout)


def _host_header(host, port, scheme):
    default_port = 443 if scheme == "https" else 80
    rendered = _format_host(host)
    return rendered if port == default_port else f"{rendered}:{port}"


def host_header(host, port, scheme):
    """Build a Host header from the validated logical host and port."""
    return _host_header(host, port, scheme)


def _request_path(parsed):
    base = str(parsed.path or "").rstrip("/")
    return base + _DISCOVERY_PATH


def _unique_profile_keys(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate peer discovery field")
        result[key] = value
    return result


def _validate_profile(profile):
    """Bound nesting and require UTF-8 strings and finite numbers."""
    stack = [chain(profile, profile.values())]
    while stack:
        try:
            child = next(stack[-1])
        except StopIteration:
            stack.pop()
            continue
        if isinstance(child, (dict, list)):
            if len(stack) >= 64:
                raise ValueError("peer discovery response is nested too deeply")
            stack.append(chain(child, child.values()) if isinstance(child, dict) else iter(child))
        elif isinstance(child, float) and not math.isfinite(child):
            raise ValueError("peer discovery response contains a non-finite number")
        elif isinstance(child, str):
            # json.loads accepts escaped lone surrogates, which SQLite and
            # UTF-8 output cannot encode. Reject before any profile is saved.
            try:
                child.encode("utf-8")
            except UnicodeEncodeError:
                raise ValueError("peer discovery response contains invalid Unicode") from None


def _validate_response_framing(response):
    """Reject ambiguous or unsupported HTTP message framing before reading."""
    # The standard header parser may stop at a malformed field and silently
    # ignore a subsequent framing header. Do not treat that as EOF framing.
    if response.headers.defects:
        raise ValueError("peer discovery response has invalid HTTP framing")
    length = response.getheader("Content-Length")
    transfer = response.getheader("Transfer-Encoding")
    if transfer is not None:
        if length is not None or transfer.lower() != "chunked" or not response.chunked:
            raise ValueError("peer discovery response has invalid HTTP framing")
    elif length is not None and (
        not re.fullmatch(r"[0-9]+", length.strip(" \t"))
        or response.length is None
    ):
        raise ValueError("peer discovery response has invalid HTTP framing")


def fetch_discovery_profile(value, timeout=8, *, allow_private=None, allow_loopback=None):
    """Fetch the fixed discovery document through an IP-pinned connection."""
    _base_url, parsed, port, addresses = _validated_target(
        value, allow_private=allow_private, allow_loopback=allow_loopback, dns_timeout=timeout
    )
    connect_host = addresses[0].compressed
    connection = _connection_for(parsed.scheme, connect_host, port, parsed.hostname, timeout)
    try:
        connection.request(
            "GET",
            _request_path(parsed),
            headers={
                "Accept": "application/json",
                "Host": _host_header(parsed.hostname, port, parsed.scheme),
                "User-Agent": _USER_AGENT,
            },
        )
        try:
            response = connection.getresponse()
        except http.client.RemoteDisconnected:
            # An empty connection is still a transport failure.
            raise
        except TimeoutError as exc:
            # The request was sent; a stalled response is not a connect failure.
            raise ValueError("peer discovery response headers timed out") from exc
        except http.client.HTTPException as exc:
            # A malformed HTTP response is not a reason to downgrade HTTPS.
            raise ValueError("peer discovery returned an invalid HTTP response") from exc
        except ssl.SSLCertVerificationError:
            raise
        except OSError as exc:
            # A read failure after request() is not a connection setup failure.
            raise ValueError("peer discovery response headers could not be read") from exc
        try:
            if response.status != 200:
                raise ValueError("peer discovery returned an unexpected HTTP status")
            _validate_response_framing(response)
            if isinstance(response.length, int) and response.length > _MAX_DISCOVERY_RESPONSE:
                raise ValueError("peer discovery response is too large")
            try:
                raw = response.read(_MAX_DISCOVERY_RESPONSE + 1)
            except http.client.IncompleteRead as exc:
                raise ValueError("peer discovery response is incomplete") from exc
            except (OSError, http.client.HTTPException) as exc:
                # A response has already arrived on this transport. Do not retry
                # over HTTP just because its body could not be read.
                raise ValueError("peer discovery response could not be read") from exc
            if len(raw) > _MAX_DISCOVERY_RESPONSE:
                raise ValueError("peer discovery response is too large")
            # A bounded HTTPResponse.read can return at EOF without raising
            # IncompleteRead even when a declared Content-Length is unmet.
            if isinstance(response.length, int) and response.length > 0:
                raise ValueError("peer discovery response is incomplete")
        finally:
            # Connection: close can detach the response from HTTPConnection.
            # Close its stream even when the response body was not consumed.
            response.close()
    finally:
        connection.close()
    try:
        profile = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_profile_keys)
    except (ValueError, RecursionError) as exc:
        raise ValueError("peer discovery response is not valid JSON") from exc
    if not isinstance(profile, dict):
        raise ValueError("peer discovery response must be a JSON object")
    _validate_profile(profile)
    return profile


def fetch_discovery_profile_auto(value, timeout=8, *, allow_private=None, allow_loopback=None):
    """Probe HTTPS then HTTP only when the administrator omitted the scheme.

    Explicit HTTPS never downgrades. TLS certificate verification remains active.
    The fallback is discovery-only and sends no credentials.
    """
    raw = str(value or "").strip()
    candidates = [raw] if "://" in raw else [f"https://{raw}", f"http://{raw}"]
    last_transport_error = None
    for candidate in candidates:
        try:
            profile = fetch_discovery_profile(
                candidate,
                timeout=timeout,
                allow_private=allow_private,
                allow_loopback=allow_loopback,
            )
            result = dict(profile)
            # A direct administrator-supplied base address is the endpoint just
            # proven reachable, including the selected HTTP(S) transport and
            # optional reverse-proxy base path.
            result["base_url"] = normalize_endpoint(candidate)
            return result
        except _DNSResolutionTimeout:
            # DNS failure is independent of the selected HTTP transport.
            raise
        except _TLSContextError as exc:
            raise ConnectionError("TLS context initialization failed") from exc
        except ssl.SSLCertVerificationError as exc:
            raise ConnectionError("TLS certificate verification failed") from exc
        except (OSError, http.client.HTTPException) as exc:
            last_transport_error = exc
            continue
    if last_transport_error is not None:
        raise ConnectionError("peer endpoint is not reachable via the requested transport") from last_transport_error
    raise ValueError("peer discovery failed")
