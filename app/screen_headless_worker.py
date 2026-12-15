"""Lifecycle for a trusted, explicitly authorized private view worker."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import AsyncContextManager, Protocol

from . import screen_share


class ManagedVideoPeer(Protocol):
    """A deployment supplies and closes the isolated capture and media peer."""

    offer: str

    async def accept_receiver_signal(self, signal: dict) -> None: ...


async def run_headless_view(
    owner: str,
    viewer: str,
    open_peer: Callable[[], AsyncContextManager[ManagedVideoPeer]],
    on_created: Callable[[dict], None],
    *,
    lifetime_seconds: float = 300,
) -> str:
    """End the local worker on close, failure or its hard lifetime limit.

    This is internal only; it creates no web launch route. Authorization and a
    transport policy for the supplied media peer are deployment responsibilities.
    """
    if not owner or not viewer or not 0 < lifetime_seconds <= 300:
        raise ValueError("A named owner, viewer and bounded timeout are required")
    slot = screen_share.reserve_headless_view(owner, viewer)
    if slot is None:
        return "limit"
    timer = asyncio.timeout(lifetime_seconds)
    try:
        async with timer, open_peer() as peer:
            view = screen_share.register_headless_view(owner, viewer, peer.offer, reservation=slot)
            session_id = view["session_id"]
            try:
                on_created(view)
                after = 0
                while getattr(peer, "closed", False) is not True:
                    signals = screen_share.headless_receiver_signals(session_id, after)
                    if signals is None:
                        return "closed"
                    for signal in signals:
                        # A previous awaited media operation may have outlived
                        # the signaling session. Do not apply its queued tail.
                        if not screen_share.headless_view_is_open(session_id):
                            return "closed"
                        if getattr(peer, "closed", False) is True:
                            return "worker-closed"
                        if signal["type"] in {"answer", "ice"}:
                            await peer.accept_receiver_signal(signal)
                        after = signal["seq"]
                    await asyncio.sleep(.1)
                return "worker-closed"
            finally:
                screen_share.unregister_headless_view(session_id)
    except TimeoutError:
        if not timer.expired():
            raise
        return "expired"
    finally:
        screen_share.release_headless_reservation(slot)
