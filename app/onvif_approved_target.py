"""One optional, operator-provisioned target for a read-only web probe."""
from dataclasses import dataclass, field
from os import environ
from threading import Lock

from .onvif_media_probe import ProbeError, _tls_name, get_profiles
from .onvif_probe_trust import camera_context
from .onvif_setup_plan import build_plan

_REQUEST_LOCK = Lock()


@dataclass(frozen=True)
class ApprovedCamera:
    address: str
    port: int
    tls_name: str | None
    ca_file: str | None = field(default=None, repr=False)

    @property
    def key(self):
        return f"{self.address}:{self.port}:{self.tls_name or ''}"


def approved_camera(settings=None):
    if settings is None:
        settings = environ
    if not settings.get("SIMPLEOFFICE_ONVIF_PROBE_IP"):
        return None
    try:
        camera = build_plan({
            "station_id": "local", "camera_name": "ONVIF",
            "camera_address": settings["SIMPLEOFFICE_ONVIF_PROBE_IP"],
            "camera_port": settings.get("SIMPLEOFFICE_ONVIF_PROBE_PORT", "443"),
        })["camera"]
        tls_name = _tls_name(settings.get("SIMPLEOFFICE_ONVIF_PROBE_TLS_NAME") or None)
    except ValueError:
        return None
    ca_file = settings.get("SIMPLEOFFICE_ONVIF_PROBE_CA_FILE") or None
    return ApprovedCamera(camera["address"], camera["https_port"], tls_name, ca_file)


def probe_camera(camera):
    if not _REQUEST_LOCK.acquire(blocking=False):
        return "busy", ()
    try:
        if camera.ca_file is None:
            profiles = get_profiles(camera.address, camera.port, tls_name=camera.tls_name)
        else:
            try:
                context = camera_context(camera.ca_file)
            except (OSError, ValueError):
                return "trust-config", ()
            profiles = get_profiles(camera.address, camera.port, tls_name=camera.tls_name, context=context)
        return "ok", profiles
    except ProbeError as error:
        return error.reason, ()
    finally:
        _REQUEST_LOCK.release()
