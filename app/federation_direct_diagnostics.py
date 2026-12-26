"""Neutral, localized messages for a direct discovery attempt only."""
import ssl

from flask import current_app, g

from .federation_discovery_endpoint import _DNSCapacityError, _DNSResolutionTimeout, _TLSContextError
from .translations import translate


_DIRECT_DISCOVERY_VALUES = {
    "peer endpoint cannot be resolved": "dns_unavailable",
    "peer endpoint has no usable network address": "dns_unavailable",
    "DNS resolver worker unavailable": "dns_unavailable",
    "peer discovery returned an unexpected HTTP status": "status",
    "peer discovery response headers timed out": "response",
    "peer discovery returned an invalid HTTP response": "response",
    "peer discovery response headers could not be read": "response",
    "peer discovery response has invalid HTTP framing": "response",
    "peer discovery response is incomplete": "response",
    "peer discovery response could not be read": "response",
    "peer discovery response is not valid JSON": "response",
    "peer discovery response must be a JSON object": "response",
    "peer discovery response is nested too deeply": "response",
    "peer discovery response contains a non-finite number": "response",
    "peer discovery response contains invalid Unicode": "response",
    "duplicate peer discovery field": "response",
    "peer discovery response is too large": "size",
    "peer fingerprint does not match public key": "fingerprint",
    "invalid peer endpoint host": "input",
    "invalid peer endpoint base path": "input",
    "invalid whitespace or control character in peer endpoint": "input",
    "invalid peer endpoint": "input",
    "credentials are not allowed in peer endpoint": "input",
    "peer endpoint must not contain query or fragment": "input",
    "invalid peer endpoint IPv6 authority": "input",
    "invalid peer endpoint port": "input",
    "loopback federation discovery is disabled": "policy",
    "peer endpoint resolves to a forbidden network address": "policy",
    "shared/private federation discovery requires explicit local-target permission": "policy",
    "private federation discovery requires the admin opt-in (peer discovery, network settings)": "policy",
    "peer endpoint resolves to a non-public network address": "policy",
}


def safe_direct_discovery_error(exc):
    """Classify known failures; never put raw resolver or peer data into a flash."""
    message = str(exc)
    if isinstance(exc, _DNSCapacityError):
        key = "dns_busy"
    elif isinstance(exc, _DNSResolutionTimeout):
        key = "dns_timeout"
    elif (isinstance(exc, ssl.SSLCertVerificationError)
          or isinstance(exc.__cause__, ssl.SSLCertVerificationError)
          or (isinstance(exc, ConnectionError) and message == "TLS certificate verification failed")):
        key = "tls_cert"
    elif (isinstance(exc, _TLSContextError)
          or isinstance(exc.__cause__, _TLSContextError)
          or (isinstance(exc, ConnectionError) and message == "TLS context initialization failed")):
        key = "tls_setup"
    elif isinstance(exc, ValueError):
        key = _DIRECT_DISCOVERY_VALUES.get(message, "unknown")
    elif isinstance(exc, (ConnectionError, TimeoutError, OSError)):
        key = "connection"
    else:
        key = "unknown"
    if key == "unknown":
        current_app.logger.warning("Direct federation discovery failed (%s)", type(exc).__name__)
    return translate(g.language, "fedpeer.direct.error." + key)
