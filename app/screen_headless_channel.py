"""Private signaling over an inherited Unix socket; no listener or launch commands."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
import json
import socket
import struct


_MAX_FRAME = 192_000


async def _read(reader):
    try:
        header = await reader.readexactly(4)
    except asyncio.IncompleteReadError as error:
        if not error.partial:
            return None
        raise ValueError("Incomplete Screen channel header") from error
    length, = struct.unpack("!I", header)
    if not 1 <= length <= _MAX_FRAME:
        raise ValueError("Invalid Screen channel frame size")
    try:
        body = json.loads(await reader.readexactly(length))
    except (asyncio.IncompleteReadError, UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise ValueError("Invalid Screen channel frame") from error
    if not isinstance(body, dict):
        raise ValueError("Invalid Screen channel body")
    return body


async def _write(writer, body):
    data = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(data) > _MAX_FRAME:
        raise ValueError("Screen channel frame too large")
    writer.write(struct.pack("!I", len(data)) + data)
    await writer.drain()


@asynccontextmanager
async def _connection(endpoint: socket.socket):
    if endpoint.family != socket.AF_UNIX or endpoint.type != socket.SOCK_STREAM:
        raise ValueError("Screen signaling requires a connected Unix stream")
    reader, writer = await asyncio.open_connection(sock=endpoint)
    try:
        yield reader, writer
    finally:
        writer.close()
        with suppress(ConnectionError):
            await writer.wait_closed()


def _receiver_signal(body):
    kind, payload = body.get("type"), body.get("payload")
    if kind not in {"answer", "ice"} or not isinstance(payload, dict):
        raise ValueError("Only receiver media signaling is accepted")
    if kind == "answer":
        sdp = payload.get("sdp")
        if payload.get("type") != "answer" or not isinstance(sdp, str) or not sdp:
            raise ValueError("Invalid Screen answer")
        return {"type": kind, "payload": {"type": "answer", "sdp": sdp}}
    candidate, mid, index = payload.get("candidate"), payload.get("sdpMid"), payload.get("sdpMLineIndex")
    if (not isinstance(candidate, str) or len(candidate) > 1024
            or mid not in (None, "0") or (index is not None and (type(index) is not int or index != 0))):
        raise ValueError("Invalid Screen ICE candidate")
    return {"type": kind, "payload": {"candidate": candidate, "sdpMid": mid, "sdpMLineIndex": index}}


class ChannelPeer:
    def __init__(self, offer, writer, disconnected):
        self.offer = offer
        self._writer = writer
        self._disconnected = disconnected

    @property
    def closed(self) -> bool:
        return self._disconnected.done()

    async def accept_receiver_signal(self, signal: dict) -> None:
        await _write(self._writer, _receiver_signal(signal))


@asynccontextmanager
async def connect_private_channel(endpoint):
    """Web-side bridge; the caller owns the authorized child process."""
    async with _connection(endpoint) as (reader, writer):
        offer = await _read(reader)
        if not offer or offer.keys() != {"type", "sdp"} or offer["type"] != "offer" or not isinstance(offer["sdp"], str):
            raise ValueError("Private media worker did not send its offer")
        disconnected = asyncio.create_task(reader.read(1))
        try:
            yield ChannelPeer(offer["sdp"], writer, disconnected)
        finally:
            disconnected.cancel()
            with suppress(asyncio.CancelledError, ConnectionError):
                await disconnected


async def _receive_signals(reader, peer):
    while (body := await _read(reader)) is not None:
        await peer.accept_receiver_signal(_receiver_signal(body))


async def _until_source_or_channel_ends(reader, peer):
    incoming = asyncio.create_task(_receive_signals(reader, peer))
    source_ended = asyncio.create_task(peer.wait_closed())
    try:
        done, _ = await asyncio.wait((incoming, source_ended), return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in (incoming, source_ended):
            task.cancel()
        await asyncio.gather(incoming, source_ended, return_exceptions=True)


async def serve_private_channel(endpoint, open_peer, *, lifetime_seconds=300):
    """Worker-side bridge. Source end, channel EOF or the deadline closes the stream."""
    if not 0 < lifetime_seconds <= 300:
        raise ValueError("A bounded worker lifetime is required")
    timer = asyncio.timeout(lifetime_seconds)
    try:
        async with timer, _connection(endpoint) as (reader, writer), open_peer() as peer:
            await _write(writer, {"type": "offer", "sdp": peer.offer})
            await _until_source_or_channel_ends(reader, peer)
        return "closed"
    except TimeoutError:
        if not timer.expired():
            raise
        return "expired"
