"""Private intercom access decisions after authentication, not an HTTP endpoint.

Bindings, principals, calls and absolute time must come from trusted services.
No attempt to authenticate, persist, transport or decrypt content is made here.
"""
from dataclasses import dataclass

CALL_SECONDS = 300
PHOTO_SECONDS = 7 * 24 * 60 * 60


@dataclass(frozen=True)
class Scope:
    installation: str
    floor: str


@dataclass(frozen=True)
class Viewer:
    scope: Scope | None
    content_role: bool
    floor_key_confirmed: bool = False
    configuration_admin: bool = False


@dataclass(frozen=True)
class ButtonBinding:
    device: str
    scope: Scope
    cameras: tuple[str, ...]
    entrance: str
    revision: int
    enabled: bool = True
    local_input: str = "ring"


@dataclass(frozen=True)
class Ring:
    event: str
    button: ButtonBinding
    received: int

    @property
    def deadline(self) -> int:
        return self.received + CALL_SECONDS


def create_ring(binding: ButtonBinding, authenticated_device: str, server_event: str, now: int) -> Ring | None:
    if (not binding.enabled or binding.device != authenticated_device
            or not server_event or type(now) is not int or now < 0
            or (binding.entrance not in binding.cameras if binding.cameras else bool(binding.entrance))
            or len(set(binding.cameras)) != len(binding.cameras)):
        return None
    # The caller must assign and deduplicate server_event atomically before
    # calling this. The device never supplies the destination or clock.
    return Ring(server_event, binding, now)


def live_view(
    viewer: Viewer, ring: Ring, current_binding: ButtonBinding,
    now: int, camera: str | None = None,
) -> tuple[str, ...]:
    if (viewer.configuration_admin or not viewer.content_role or viewer.scope != ring.button.scope or current_binding != ring.button
            or not current_binding.enabled or type(now) is not int
            or not ring.received <= now < ring.deadline):
        return ()
    if camera is not None:
        return (camera,) if camera in ring.button.cameras else ()
    ordered = ring.button.cameras
    if not ordered:
        return ()
    return (ring.button.entrance, *(item for item in ordered if item != ring.button.entrance))


def archive_visible(
    viewer: Viewer, ring: Ring, camera: str, now: int, *, archive_granted_on_capture: bool,
    archive_granted_now: bool,
) -> bool:
    # Gate applies to ring snapshot and its associated private history item.
    # It does not imply that storage is encrypted or deletion is implemented.
    return (
        not viewer.configuration_admin and viewer.content_role and viewer.floor_key_confirmed and viewer.scope == ring.button.scope
        and archive_granted_on_capture and archive_granted_now
        and camera in ring.button.cameras and camera == ring.button.entrance and type(now) is int
        and ring.received <= now < ring.received + PHOTO_SECONDS
    )
