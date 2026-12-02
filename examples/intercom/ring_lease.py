"""Fresh-event admission for the local single-process intercom fixture.

The caller supplies the currently authenticated binding and a monotonic clock.
The generation belongs to the connection on which a physical press occurred.
Recovered work must use reconciliation, never be rebound to a new generation.
"""
from dataclasses import dataclass
import hmac
import secrets

from floor_access import ButtonBinding


RING_LEASE_SECONDS = 15


@dataclass(frozen=True)
class _Lease:
    generation: str
    binding: ButtonBinding
    opened: int
    expires: int


class RingLeases:
    def __init__(self):
        # The fixture admits only provisioned devices via its pairing table.
        self._active = {}

    def open(self, binding, authenticated_device, now):
        if not binding.enabled or binding.device != authenticated_device or type(now) is not int or now < 0:
            return None
        lease = _Lease(secrets.token_hex(16), binding, now, now + RING_LEASE_SECONDS)
        self._active[authenticated_device] = lease
        return lease.generation

    def allows(self, binding, authenticated_device, generation, now):
        lease = self._active.get(authenticated_device)
        return bool(
            lease is not None and binding.enabled and binding == lease.binding
            and type(generation) is str and len(generation) == 32 and generation.isascii()
            and type(now) is int and lease.opened <= now < lease.expires
            and hmac.compare_digest(generation, lease.generation)
        )
