"""Private viewer transport policy tests with synthetic signaling only."""
from importlib.util import find_spec
import unittest
from unittest.mock import AsyncMock, Mock

from app.screen_headless_peer import PrivateVideoPeer, _known_address, _offer_for_viewer


def video(direction):
    return f"v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\nc=IN IP4 0.0.0.0\r\na=mid:0\r\na={direction}\r\n"


@unittest.skipUnless(find_spec("aiortc"), "install the optional media worker dependencies")
class PrivatePeerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.target = Mock(setRemoteDescription=AsyncMock(), addIceCandidate=AsyncMock())
        self.peer = PrivateVideoPeer(self.target, video("sendonly"), "127.0.0.1")

    def test_only_preconfigured_private_address_is_advertised(self):
        offer = _offer_for_viewer(video("sendonly") +
            "a=candidate:1 1 udp 100 127.0.0.1 36000 typ host\r\na=candidate:2 1 udp 100 192.0.2.3 38000 typ host\r\n",
            "127.0.0.1")
        self.assertIn("127.0.0.1 36000", offer)
        self.assertNotIn("192.0.2.3", offer)
        self.assertNotIn("38000", offer)
        for address in ("192.0.2.3", "169.254.1.1", "::1", "localhost"):
            with self.subTest(address=address), self.assertRaises(ValueError):
                _known_address(address)

    async def test_only_one_known_udp_host_candidate_reaches_ice_and_no_sdp_bypass(self):
        transports = (
            "candidate:1 1 udp 100 127.0.0.1 36000 typ host",
            "candidate:2 1 udp 100 127.0.0.1 36000 typ host",  # repeat
            "candidate:3 1 udp 100 127.0.0.2 36000 typ host",  # other address
            "candidate:4 1 tcp 100 127.0.0.1 36001 typ host tcptype passive",
            "candidate:5 1 udp 100 127.0.0.1 36002 typ srflx raddr 127.0.0.1 rport 1",
        )
        for candidate in transports:
            await self.peer.accept_receiver_signal({"type": "ice", "payload": {"candidate": candidate}})
        self.target.addIceCandidate.assert_not_awaited()
        sdp = video("recvonly") + "a=candidate:6 1 udp 100 127.0.0.2 36010 typ host\r\n"
        await self.peer.accept_receiver_signal({"type": "answer", "payload": {"sdp": sdp}})
        self.target.setRemoteDescription.assert_awaited_once()
        self.assertNotIn("a=candidate", self.target.setRemoteDescription.call_args.args[0].sdp)
        self.target.addIceCandidate.assert_awaited_once()
        actual = self.target.addIceCandidate.call_args.args[0]
        self.assertEqual(("127.0.0.1", 36000, "0"), (actual.ip, actual.port, actual.sdpMid))

    async def test_direction_and_media_must_be_one_way_video(self):
        for sdp in (video("sendrecv"), video("recvonly") + "m=audio 9 UDP/TLS/RTP/SAVPF 111\r\n"):
            with self.subTest(sdp=sdp), self.assertRaises(ValueError):
                await self.peer.accept_receiver_signal({"type": "answer", "payload": {"sdp": sdp}})
        self.target.setRemoteDescription.assert_not_awaited()
        self.target.addIceCandidate.assert_not_awaited()
