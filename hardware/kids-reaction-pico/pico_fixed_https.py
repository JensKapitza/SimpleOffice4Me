"""Single explicitly configured HTTPS request; not a URL interpreter or a retry loop."""

_ALNUM = "abcdefghijklmnopqrstuvwxyz0123456789"
_PATH_CHARS = _ALNUM + _ALNUM.upper() + "-._~/"
_AUTH_CHARS = _ALNUM + _ALNUM.upper() + "-._~+/="
STATUS_LIMIT = 192
TIMEOUT_SECONDS = 2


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


def tls_client_context(ssl_module):
    """Check the verified TLS capability without opening a socket."""
    try:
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


def perform(target, *, clock_ready, monotonic_ms, ticks_diff, socket_module, ssl_module):
    """Return a bounded status, never raw response, credentials or exceptions."""
    if clock_ready is not True:
        return "clock_unverified"
    ip, host, port, path, method, ca_der, token = target._config
    raw = tls = None
    possibly_sent = False
    try:
        context = tls_client_context(ssl_module)
        if context is None:
            return "not_sent"
        context.load_verify_locations(cadata=ca_der)
        raw = socket_module.socket(socket_module.AF_INET, socket_module.SOCK_STREAM)
        raw.settimeout(TIMEOUT_SECONDS)
        raw.connect((ip, port))
        # codeql[py/insecure-protocol]: Every path reaching wrap_socket has set TLSv1.2 above; runtimes without a version selector return before opening a socket. The SSL module is injected for MicroPython compatibility, which CodeQL cannot model.
        tls = context.wrap_socket(raw, server_hostname=host)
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
