"""Turn bounded RGB frames from the Linux worker into a send-only video track."""
from __future__ import annotations

from fractions import Fraction


def video_track(source):
    """Optional WebRTC worker dependency; imports do not affect the main app."""
    from aiortc import VideoStreamTrack
    from aiortc.mediastreams import MediaStreamError
    from av import VideoFrame

    class ScreenVideo(VideoStreamTrack):
        def __init__(self):
            super().__init__()
            self.frame_index = 0

        async def recv(self):
            if self.readyState != "live":
                raise MediaStreamError
            try:
                raw = await source.read()
            except (EOFError, OSError, TimeoutError) as error:
                self.stop()
                raise MediaStreamError from error
            row = source.width * 3
            if len(raw) != row * source.height:
                self.stop()
                raise MediaStreamError
            frame = VideoFrame(source.width, source.height, "rgb24")
            plane = frame.planes[0]
            if plane.line_size == row:
                plane.update(raw)
            else:
                aligned = bytearray(plane.buffer_size)
                for y in range(source.height):
                    offset = y * plane.line_size
                    aligned[offset:offset + row] = raw[y * row:(y + 1) * row]
                plane.update(aligned)
            frame.pts = self.frame_index
            frame.time_base = Fraction(1, source.frames_per_second)
            self.frame_index += 1
            return frame

    return ScreenVideo()
