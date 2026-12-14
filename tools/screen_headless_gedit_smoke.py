"""Smoke one fixed Gedit profile on a disposable private X11 display."""
from __future__ import annotations

import asyncio

from simpleoffice_linux_worker_profiles import LINUX_REMOTE_PRESETS
from tools.screen_headless_source_smoke import _source


def fixed_gedit_profile(profile_type):
    preset = LINUX_REMOTE_PRESETS["gedit"]
    return profile_type(
        ("/usr/bin/dbus-run-session", "--", "/usr/bin/gedit"),
        width=preset.width, height=preset.height, frames_per_second=5,
    )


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
    profile = fixed_gedit_profile(source.LocalAppProfile)
    async with source.private_x11_frames(profile) as frames:
        await wait_for_gedit_window(frames)
    print("screen_headless_fixed_gedit=pass", flush=True)


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(smoke(), 40))
