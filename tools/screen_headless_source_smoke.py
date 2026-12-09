"""Real private Xvfb/FFmpeg capture smoke with two fixed disposable windows."""
from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path


def _source():
    # The worker requires only the standard library, not the Flask process.
    spec = importlib.util.spec_from_file_location(
        "screen_headless_source_smoke_target",
        Path(__file__).resolve().parents[1] / "app" / "screen_headless_source.py",
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _colors(raw: bytes) -> tuple[int, int]:
    return (
        sum(raw[i] > 170 and raw[i + 1] < 80 and raw[i + 2] < 80 for i in range(0, len(raw), 3)),
        sum(raw[i + 2] > 170 and raw[i + 1] < 80 and raw[i] < 80 for i in range(0, len(raw), 3)),
    )


async def smoke() -> None:
    source = _source()

    def profile(color):
        return source.LocalAppProfile(
            ("/usr/bin/xmessage", "-geometry", "300x180+10+10", "-bg", color, "Synthetic SimpleOffice window"),
            width=320, height=240, frames_per_second=5,
        )

    async def verify(frames, expected):
        for _ in range(12):
            counts = _colors(await frames.read())
            if counts[expected] > 10_000:
                assert counts[1 - expected] < 1000, "A session captured the other display"
                return
        raise AssertionError("The fixed synthetic window did not appear")

    async with source.private_x11_frames(profile("red")) as red, source.private_x11_frames(profile("blue")) as blue:
        await asyncio.gather(verify(red, 0), verify(blue, 1))
    print("screen_headless_source_two_private_displays=pass", flush=True)


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(smoke(), 40))
