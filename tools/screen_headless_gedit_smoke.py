"""Smoke one fixed Gedit profile on a disposable private X11 display."""
from __future__ import annotations

import asyncio
import sys

from tools.screen_headless_source_smoke import _source


def has_visible_window(raw: bytes, width: int, height: int) -> bool:
    """Distinguish a rendered GTK window from the empty Xvfb root."""
    if len(raw) != width * height * 3:
        return False
    pixels = memoryview(raw)
    colors = set()
    for i in range(0, len(raw), 3 * 29):
        color = tuple(pixels[i:i + 3])
        colors.add(color)
        if len(colors) >= 8:
            return True
    return False


async def wait_for_gedit_window(frames) -> None:
    for _ in range(40):
        if has_visible_window(await frames.read(), frames.width, frames.height):
            return
    raise AssertionError("The fixed Gedit window was not captured on its private display")


async def smoke() -> None:
    source = _source()
    async with source.fixed_gedit_frames() as frames:
        await wait_for_gedit_window(frames)
    print("screen_headless_fixed_gedit=pass", flush=True)


if __name__ == "__main__":
    if len(sys.argv) != 1:
        sys.exit("The fixed Gedit smoke does not take arguments")
    asyncio.run(asyncio.wait_for(smoke(), 40))
