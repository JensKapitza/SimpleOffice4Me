"""Optional WebRTC worker media adapter tests (no network or real display)."""
from importlib.util import find_spec
import unittest
from unittest.mock import AsyncMock, Mock

from app.screen_headless_media import video_track


@unittest.skipUnless(find_spec("aiortc") and find_spec("av"), "install the optional headless media worker dependencies")
class HeadlessMediaTests(unittest.IsolatedAsyncioTestCase):
    async def test_rgb_with_padded_rows_preserves_pixels_and_timestamps(self):
        from fractions import Fraction

        source = Mock(width=321, height=2, frames_per_second=5,
                      read=AsyncMock(return_value=bytes((240, 13, 36)) * 642))
        track = video_track(source)
        first = await track.recv()
        second = await track.recv()
        self.assertEqual((321, 2, 0), (first.width, first.height, first.pts))
        self.assertEqual((1, Fraction(1, 5)), (second.pts, second.time_base))
        plane = bytes(first.planes[0])
        self.assertEqual(bytes((240, 13, 36)), plane[first.planes[0].line_size:first.planes[0].line_size + 3])

    async def test_malformed_frame_or_eof_ends_track_without_replaying(self):
        from aiortc.mediastreams import MediaStreamError

        for response in (b"partial frame", EOFError()):
            with self.subTest(response=response):
                read = AsyncMock(side_effect=[response])
                track = video_track(Mock(width=320, height=240, frames_per_second=5, read=read))
                for _ in range(2):
                    with self.assertRaises(MediaStreamError):
                        await track.recv()
                read.assert_awaited_once()
                self.assertEqual("ended", track.readyState)
