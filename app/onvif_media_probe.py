"""Read-only Media 1 profile query for an explicitly prepared camera.

Not a Flask route. Callers must acquire device-specific authorization; this
primitive never discovers cameras, follows redirects or downloads streams.
"""
from http.client import HTTPException, HTTPSConnection
from ipaddress import IPv4Address, IPv4Network
import re
import socket
import ssl
from threading import Timer
from time import monotonic

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

SOAP = "http://www.w3.org/2003/05/soap-envelope"
MEDIA = "http://www.onvif.org/ver10/media/wsdl"
SCHEMA = "http://www.onvif.org/ver10/schema"
MAX_BODY = 128 * 1024
LOCAL = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
REQUEST = (f'<s:Envelope xmlns:s="{SOAP}" xmlns:m="{MEDIA}">'
           '<s:Body><m:GetProfiles/></s:Body></s:Envelope>').encode("ascii")


class ProbeError(ValueError):
    def __init__(self, message, *, reason="configuration"):
        super().__init__(message)
        self.reason = reason


def _optional_video_number(parent, path, maximum):
    if parent is None:
        return None
    raw = (parent.findtext(path) or "").strip()
    if not re.fullmatch(r"[0-9]{1,5}", raw, re.ASCII):
        return None
    value = int(raw)
    return value if 0 < value <= maximum else None


def parse_profiles(data):
    if len(data) > MAX_BODY:
        raise ProbeError("camera response too large", reason="response")
    try:
        raw = data.decode("utf-8-sig")
        root = ElementTree.fromstring(raw, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    except (UnicodeError, ElementTree.ParseError, DefusedXmlException):
        raise ProbeError("invalid camera XML", reason="response") from None
    if root.tag != f"{{{SOAP}}}Envelope":
        raise ProbeError("missing SOAP envelope", reason="response")
    bodies = root.findall(f"{{{SOAP}}}Body")
    # This operation has a single response element, not a fault or another operation.
    if len(bodies) != 1 or len(bodies[0]) != 1:
        raise ProbeError("ambiguous camera SOAP body", reason="response")
    reply = bodies[0][0]
    if reply.tag != f"{{{MEDIA}}}GetProfilesResponse":
        raise ProbeError("camera did not return media profiles", reason="response")
    profiles, seen = [], set()
    for entry in reply.findall(f"{{{MEDIA}}}Profiles"):
        token = entry.get("token", "")
        name = (entry.findtext(f"{{{SCHEMA}}}Name") or "").strip()
        video = entry.find(f"{{{SCHEMA}}}VideoEncoderConfiguration")
        encoding = None if video is None else video.findtext(f"{{{SCHEMA}}}Encoding")
        if len(profiles) >= 32 or token in seen or not (
            1 <= len(token) <= 64 and token.isprintable()
            and 1 <= len(name) <= 128 and name.isprintable()
        ):
            raise ProbeError("invalid camera profile", reason="response")
        seen.add(token)
        profile = {"token": token, "name": name,
                   "video_encoding": encoding if encoding in ("H264", "JPEG", "MPEG4") else None}
        width = _optional_video_number(video, f"{{{SCHEMA}}}Resolution/{{{SCHEMA}}}Width", 16384)
        height = _optional_video_number(video, f"{{{SCHEMA}}}Resolution/{{{SCHEMA}}}Height", 16384)
        frame_rate_limit = _optional_video_number(video, f"{{{SCHEMA}}}RateControl/{{{SCHEMA}}}FrameRateLimit", 240)
        if width and height:
            profile["video_width"], profile["video_height"] = width, height
        if frame_rate_limit:
            profile["frame_rate_limit"] = frame_rate_limit
        profiles.append(profile)
    return profiles


class CameraConnection(HTTPSConnection):
    """Connect only to the configured IP; use a DNS name only for TLS identity."""

    def __init__(self, address, port, *, tls_name, context, timeout):
        super().__init__(tls_name or address, port, context=context, timeout=timeout)
        self.address, self.deadline = address, monotonic() + timeout

    def remaining(self):
        left = self.deadline - monotonic()
        if left <= 0:
            raise TimeoutError("camera request timed out")
        return left

    def connect(self):
        raw = socket.create_connection((self.address, self.port), self.remaining())
        try:
            raw.settimeout(self.remaining())
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


def _end_socket(channel_socket):
    try:
        channel_socket.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def _tls_name(value):
    if value is None:
        return None
    if type(value) is not str or len(value) > 253:
        raise ProbeError("invalid camera certificate name")
    labels = value.split(".")
    if len(labels) < 2 or not all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label, re.ASCII | re.I) for label in labels
    ) or not any(c.isalpha() for c in labels[-1]):
        raise ProbeError("invalid camera certificate name")
    return value.lower()


def get_profiles(address, port, *, tls_name=None, context=None, _timeout=3):
    """Use one manually configured private IPv4 address, TLS and a fixed Media path."""
    address = IPv4Address(address)
    if not any(address in network for network in LOCAL) or type(port) is not int or not 1 <= port <= 65535:
        raise ProbeError("camera target outside approved configuration format")
    if context is None:
        context = ssl.create_default_context()
        context.minimum_version = ssl.TLSVersion.TLSv1_2
    if (not context.check_hostname or context.verify_mode != ssl.CERT_REQUIRED
            or context.minimum_version < ssl.TLSVersion.TLSv1_2):
        raise ProbeError("camera TLS 1.2 and certificate verification are required")
    channel = CameraConnection(str(address), port, tls_name=_tls_name(tls_name),
                               context=context, timeout=_timeout)
    alarm = None
    try:
        channel.connect()
        alarm = Timer(channel.remaining(), _end_socket, args=(channel.sock,))
        alarm.daemon = True
        alarm.start()
        channel.request("POST", "/onvif/media_service", body=REQUEST, headers={
            "Content-Type": f'application/soap+xml; charset=utf-8; action="{MEDIA}/GetProfiles"',
            "Connection": "close",
        })
        with channel.getresponse() as response:
            if response.status in (401, 403):
                raise ProbeError("camera credentials required", reason="credentials")
            if response.status != 200:
                raise ProbeError("camera Media service did not respond successfully", reason="service")
            if response.length is not None and response.length > MAX_BODY:
                raise ProbeError("camera response too large", reason="response")
            data = response.read(MAX_BODY + 1)
            channel.remaining()
            # Bounded HTTPResponse.read can silently return early at EOF.
            if response.length not in (None, 0):
                raise ProbeError("incomplete camera response", reason="response")
            return parse_profiles(data)
    except ssl.SSLCertVerificationError:
        raise ProbeError("camera certificate does not match the approved identity or trust", reason="certificate") from None
    except TimeoutError:
        raise ProbeError("camera request timed out", reason="timeout") from None
    except (HTTPException, OSError) as exc:
        if monotonic() >= channel.deadline:
            raise ProbeError("camera request timed out", reason="timeout") from None
        raise ProbeError("camera connection failed", reason="connection") from exc
    finally:
        if alarm:
            alarm.cancel()
        channel.close()
