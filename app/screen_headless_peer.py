"""Private, send-only WebRTC peer for a deployment-selected viewer address."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from ipaddress import IPv4Address, IPv4Network

from .screen_headless_media import video_track


_LOCAL_NETWORKS = tuple(IPv4Network(value) for value in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8"))
_MAX_CANDIDATES = 16


def _known_address(raw: str) -> str:
    address = IPv4Address(raw)
    if not any(address in network for network in _LOCAL_NETWORKS):
        raise ValueError("A local IPv4 address is required")
    return str(address)


def _candidate(raw: str, approved_ip: str):
    from aiortc.sdp import candidate_from_sdp

    if not raw.startswith("candidate:") or len(raw) > 1024 or "\r" in raw or "\n" in raw:
        return None
    try:
        candidate = candidate_from_sdp(raw.removeprefix("candidate:"))
    except (ValueError, AssertionError, IndexError):
        return None
    if (candidate.ip != approved_ip or candidate.protocol.lower() != "udp" or candidate.type != "host"
            or candidate.component != 1 or not 1024 <= candidate.port <= 65535
            or candidate.relatedAddress is not None or candidate.relatedPort is not None
            or candidate.tcpType is not None):
        return None
    candidate.sdpMid, candidate.sdpMLineIndex = "0", 0
    return candidate


def _media_sdp(sdp: str, *, direction: str):
    lines = sdp.splitlines()
    media = [line for line in lines if line.startswith("m=")]
    modes = [line for line in lines if line in {"a=recvonly", "a=sendonly", "a=sendrecv", "a=inactive"}]
    if (len(media) != 1 or not media[0].startswith("m=video ")
            or modes != ["a=" + direction] or "a=mid:0" not in lines):
        raise ValueError("A single one-way video track is required")
    return lines


def _offer_for_viewer(sdp: str, local_ip: str) -> str:
    lines = _media_sdp(sdp, direction="sendonly")
    selected = [
        candidate for line in lines if line.startswith("a=candidate:")
        if (candidate := _candidate(line[2:], local_ip)) is not None
    ]
    if not selected or len(selected) > _MAX_CANDIDATES:
        raise ValueError("The configured video interface did not produce an ICE candidate")

    def rewrite(line: str) -> str:
        if line.startswith("c="):
            return "c=IN IP4 " + local_ip
        if line.startswith("m=video "):
            media, _port, tail = line.split(" ", 2)
            return f"{media} {selected[0].port} {tail}"
        return line

    return "\r\n".join(
        rewrite(line) for line in lines
        if not line.startswith("a=candidate:") or _candidate(line[2:], local_ip) is not None
    ) + "\r\n"


class PrivateVideoPeer:
    def __init__(self, peer, offer: str, viewer_ip: str):
        self._peer = peer
        self.offer = offer
        self._viewer_ip = viewer_ip
        self._seen: set[tuple[str, int]] = set()
        self._pending = []
        self._answered = False
        self._ended = asyncio.Event()

    async def wait_closed(self) -> None:
        await self._ended.wait()

    def source_ended(self) -> None:
        self._ended.set()

    async def accept_receiver_signal(self, signal: dict) -> None:
        payload = signal["payload"]
        if signal["type"] == "answer":
            await self._set_answer(payload["sdp"])
        elif payload["candidate"] and payload.get("sdpMid") in {None, "0"} and payload.get("sdpMLineIndex") in {None, 0}:
            self._queue_candidate(payload["candidate"])
        if self._answered:
            while self._pending:
                await self._peer.addIceCandidate(self._pending.pop(0))

    def _queue_candidate(self, raw: str) -> None:
        candidate = _candidate(raw, self._viewer_ip)
        if candidate is None or len(self._seen) >= _MAX_CANDIDATES:
            return
        key = (candidate.ip, candidate.port)
        if key not in self._seen:
            self._seen.add(key)
            self._pending.append(candidate)

    async def _set_answer(self, sdp: str) -> None:
        from aiortc import RTCSessionDescription

        if self._answered:
            raise ValueError("Renegotiation is not enabled for private video")
        lines = _media_sdp(sdp, direction="recvonly")
        for line in lines:
            if line.startswith("a=candidate:"):
                self._queue_candidate(line[2:])
        # Never pass receiver-supplied network endpoints through the SDP parser.
        # Only the approved candidates below may be passed to ICE.
        clean = "\r\n".join(
            "c=IN IP4 0.0.0.0" if line.startswith("c=") else line
            for line in lines if not line.startswith(("a=candidate:", "a=end-of-candidates", "a=rtcp:"))
        ) + "\r\n"
        await self._peer.setRemoteDescription(RTCSessionDescription(clean, "answer"))
        self._answered = True


@asynccontextmanager
async def open_private_video_peer(source, *, local_ip: str, viewer_ip: str):
    """Use only the two preconfigured private IPs; never send audio or accept input."""
    from aiortc import RTCConfiguration, RTCPeerConnection

    local_ip, viewer_ip = _known_address(local_ip), _known_address(viewer_ip)
    peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    track = video_track(source)
    try:
        peer.addTransceiver(track, direction="sendonly")
        await peer.setLocalDescription(await peer.createOffer())
        video = PrivateVideoPeer(peer, _offer_for_viewer(peer.localDescription.sdp, local_ip), viewer_ip)
        track.on("ended", video.source_ended)
        yield video
    finally:
        track.stop()
        await peer.close()
