"""Single explicitly configured HTTPS request; not a URL interpreter or a retry loop."""

_ALNUM = "abcdefghijklmnopqrstuvwxyz0123456789"
_PATH_CHARS = _ALNUM + _ALNUM.upper() + "-._~/"
_AUTH_CHARS = _ALNUM + _ALNUM.upper() + "-._~+/="
STATUS_LIMIT = 192
TIMEOUT_SECONDS = 2
_RP2_BOARDS = ("RPI_PICO_W", "RPI_PICO2_W")
_RP2_MICROPYTHON = (1, 29, 0, "")
_RP2_BACKEND = "Mbed TLS 3.6.6"
_TLS12_GCM_SUITES = (
    "TLS-ECDHE-ECDSA-WITH-AES-128-GCM-SHA256",
    "TLS-ECDHE-RSA-WITH-AES-128-GCM-SHA256",
)


def _only(value, allowed):
    return all(char in allowed for char in value)


def _ipv4(value):
    if not isinstance(value, str) or len(value) > 15:
        return False
    octets = value.split(".")
    return (len(octets) == 4 and all(part and _only(part, "0123456789") and
            str(int(part)) == part and int(part) <= 255 for part in octets)
            and 0 < int(octets[0]) < 224 and not value.startswith("169.254."))


def _dns_name(host):
    if not isinstance(host, str) or not 3 <= len(host) <= 253:
        return False
    labels = host.lower().split(".")
    return len(labels) > 1 and all(
        1 <= len(label) <= 63 and label[0] in _ALNUM and label[-1] in _ALNUM and _only(label, _ALNUM + "-")
        for label in labels
    )


class Target:
    """Owner-supplied endpoint and CA from local provisioning, never a scan payload."""

    def __init__(self, ip, host, port, path, method, ca_der, token=""):
        if not _ipv4(ip) or not _dns_name(host) or type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("invalid fixed host")
        if (not isinstance(path, str) or not 1 <= len(path) <= 128 or not path.startswith("/")
                or not _only(path, _PATH_CHARS) or "//" in path or {"..", "."}.intersection(path.split("/"))):
            raise ValueError("invalid fixed path")
        if method not in ("POST", "GET") or not isinstance(ca_der, bytes) or not 16 <= len(ca_der) <= 8192:
            raise ValueError("verified HTTPS required")
        if not isinstance(token, str) or len(token) > 160 or not _only(token, _AUTH_CHARS):
            raise ValueError("invalid local credential")
        # Keep this tuple private; a serial or button event cannot alter its fields.
        self._config = (ip, host.lower(), port, path, method, ca_der, token)


def _request(host, port, path, method, token):
    destination = host if port == 443 else "%s:%d" % (host, port)
    headers = [
        "%s %s HTTP/1.1" % (method, path), "Host: " + destination, "Connection: close", "Content-Length: 0",
    ]
    if token:
        headers.append("Authorization: Bearer " + token)
    return ("\r\n".join(headers) + "\r\n\r\n").encode("ascii")


def _read_status(stream, monotonic_ms, ticks_diff):
    start = monotonic_ms()
    line = bytearray()
    while len(line) < STATUS_LIMIT and ticks_diff(monotonic_ms(), start) < 2000:
        chunk = stream.read(1)
        if not chunk:
            break
        line.extend(chunk)
        if line.endswith(b"\r\n"):
            parts = bytes(line[:-2]).split(b" ", 2)
            if len(parts) >= 2 and parts[0] in (b"HTTP/1.0", b"HTTP/1.1"):
                code = parts[1]
                if len(code) == 3 and all(48 <= char <= 57 for char in code):
                    return int(code)
            break
    return None


def _native_rp2_context(runtime, native_tls):
    implementation = getattr(runtime, "implementation", None)
    if (getattr(implementation, "name", "") != "micropython"
            or getattr(implementation, "version", ()) != _RP2_MICROPYTHON
            or getattr(implementation, "_build", "") not in _RP2_BOARDS
            or getattr(native_tls, "__name__", "") != "tls"
            or getattr(native_tls, "MBEDTLS_VERSION", "") != _RP2_BACKEND):
        return None
    # The qualified backend defaults to TLS 1.2 or newer and performs hostname
    # validation with CERT_REQUIRED and the explicit server_hostname argument.
    # Restrict its TLS 1.2 negotiation to AEAD suites; no weaker suite fallback.
    context = native_tls.SSLContext(native_tls.PROTOCOL_TLS_CLIENT)
    if not all(name in context.get_ciphers() for name in _TLS12_GCM_SUITES):
        return None
    context.set_ciphers(_TLS12_GCM_SUITES)
    context.verify_mode = native_tls.CERT_REQUIRED
    return context if context.verify_mode == native_tls.CERT_REQUIRED else None


def tls_client_context(ssl_module, *, runtime=None, native_tls=None):
    """Check the verified TLS capability without opening a socket."""
    try:
        if getattr(runtime, "platform", "") == "rp2":
            return _native_rp2_context(runtime, native_tls)
        if hasattr(ssl_module, "create_default_context"):
            context = ssl_module.create_default_context()
        else:
            context = ssl_module.SSLContext(ssl_module.PROTOCOL_TLS_CLIENT)
        if not hasattr(context, "minimum_version") or not hasattr(context, "check_hostname"):
            return None
        floor = ssl_module.TLSVersion.TLSv1_2
        context.minimum_version = floor
        context.verify_mode = ssl_module.CERT_REQUIRED
        context.check_hostname = True
        if (context.minimum_version != floor or context.verify_mode != ssl_module.CERT_REQUIRED
                or context.check_hostname is not True):
            return None
        return context
    except (OSError, ValueError, AttributeError, TypeError):
        return None


def _load_verification_ca(context, ca_der, runtime):
    if getattr(runtime, "platform", "") == "rp2":
        # The native Mbed TLS binding accepts the DER CA positionally.
        context.load_verify_locations(ca_der)
    else:
        context.load_verify_locations(cadata=ca_der)


def perform(target, *, clock_ready, monotonic_ms, ticks_diff, socket_module, ssl_module, runtime=None, native_tls=None):
    """Return a bounded status, never raw response, credentials or exceptions."""
    if clock_ready is not True:
        return "clock_unverified"
    ip, host, port, path, method, ca_der, token = target._config
    raw = tls = None
    possibly_sent = False
    try:
        context = tls_client_context(ssl_module, runtime=runtime, native_tls=native_tls)
        if context is None:
            return "not_sent"
        _load_verification_ca(context, ca_der, runtime)
        raw = socket_module.socket(socket_module.AF_INET, socket_module.SOCK_STREAM)
        raw.settimeout(TIMEOUT_SECONDS)
        raw.connect((ip, port))
        # codeql[py/insecure-protocol]: Both contexts require TLS 1.2 or newer and authenticate the configured hostname: CPython sets the minimum, the exact approved Mbed TLS backend uses its verified floor plus TLS 1.2 AEAD suites.
        tls = context.wrap_socket(raw, server_hostname=host, do_handshake_on_connect=True)
        frame = _request(host, port, path, method, token)
        # A write that raises or returns short may already have sent some bytes.
        possibly_sent = True
        if tls.write(frame) != len(frame):
            return "result_unknown"
        code = _read_status(tls, monotonic_ms, ticks_diff)
        if code is None or not 200 <= code <= 599:
            return "result_unknown"
        if 200 <= code <= 299:
            return "accepted"
        if 300 <= code <= 399:
            return "redirect_not_followed"
        if 400 <= code <= 499:
            return "not_accepted"
        return "result_unknown"
    except (OSError, ValueError, AttributeError, TypeError):
        return "result_unknown" if possibly_sent else "not_sent"
    finally:
        endpoint = tls if tls is not None else raw
        if endpoint is not None:
            try:
                endpoint.close()
            except OSError:
                pass
