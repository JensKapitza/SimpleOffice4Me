"""Private, read-only media source for a new Linux X11 application session.

This component never attaches to an existing desktop. A future caller must
authorize the profile and run this worker inside an isolated service container.
"""
from __future__ import annotations

import asyncio
import os
import re
import secrets
import signal
import struct
import tempfile
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import AsyncIterator


@dataclass(frozen=True)
class LocalAppProfile:
    # Trusted deployment configuration only, not request data.
    argv: tuple[str, ...]
    width: int = 1024
    height: int = 768
    frames_per_second: int = 10

    def __post_init__(self):
        if (type(self.argv) is not tuple or not self.argv
                or any(not isinstance(value, str) or not value or "\x00" in value for value in self.argv)
                or not Path(self.argv[0]).is_absolute()):
            raise ValueError("An absolute launch profile is required")
        if not (320 <= self.width <= 1920 and 240 <= self.height <= 1080 and 1 <= self.frames_per_second <= 20):
            raise ValueError("Headless capture size or frame rate is out of bounds")


def _make_authority(path: Path) -> None:
    # FamilyWild and an empty display number let Xvfb select a free display
    # itself; the per-session cookie is random and confined to a private file.
    fields = (b"", b"", b"MIT-MAGIC-COOKIE-1", secrets.token_bytes(16))
    record = struct.pack(">H", 65535) + b"".join(struct.pack(">H", len(v)) + v for v in fields)
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as file:
        file.write(record)


def _environment(home: Path, authority: Path, display: str = "") -> dict[str, str]:
    runtime = home / "runtime"
    result = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(home),
        "XAUTHORITY": str(authority),
        "LANG": "C.UTF-8",
        "XDG_RUNTIME_DIR": str(runtime),
        "DBUS_SYSTEM_BUS_ADDRESS": f"unix:path={runtime / 'no-system-bus'}",
        "GDK_BACKEND": "x11",
        "GIO_USE_VFS": "local",
    }
    if display:
        result["DISPLAY"] = display
    return result


async def _spawn(args: tuple[str, ...], home: Path, env: dict[str, str], *, pipe=False):
    return await asyncio.create_subprocess_exec(
        *args, cwd=home, env=env, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE if pipe else asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL, start_new_session=True,
    )


async def _stop_group(process) -> None:
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        await asyncio.wait_for(process.wait(), 2)
    except TimeoutError:
        pass
    # Reap descendants even if the group leader exited first.
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    await asyncio.wait_for(process.wait(), 2)


async def _close_process(process) -> None:
    # Close the read pipe first, but still stop the group if closing fails.
    try:
        if process.stdout is not None:
            transport = process.stdout._transport
            if transport is not None:
                transport.close()
    finally:
        await _stop_group(process)


class RawFrames:
    def __init__(self, process, app, profile: LocalAppProfile):
        self._process = process
        self._app = app
        self.width = profile.width
        self.height = profile.height
        self.frames_per_second = profile.frames_per_second

    async def read(self) -> bytes:
        if self._app.returncode is not None:
            raise EOFError("The published application has exited")
        frame = await asyncio.wait_for(self._process.stdout.readexactly(self.width * self.height * 3), 5)
        if self._app.returncode is not None:
            raise EOFError("The published application has exited")
        return frame


@asynccontextmanager
async def private_x11_frames(
    profile: LocalAppProfile, *, xvfb: str = "/usr/bin/Xvfb", ffmpeg: str = "/usr/bin/ffmpeg",
) -> AsyncIterator[RawFrames]:
    """Start an app on a fresh cookie-protected display. Never use host DISPLAY."""
    if os.name != "posix" or os.geteuid() == 0:
        raise PermissionError("Use a dedicated non-root Linux service")
    if not Path(xvfb).is_absolute() or not Path(ffmpeg).is_absolute():
        raise ValueError("Capture binaries must come from deployment configuration")
    with tempfile.TemporaryDirectory(prefix="simpleoffice-headless-") as work:
        home = Path(work)
        (home / "runtime").mkdir(mode=0o700)
        authority = home / "Xauthority"
        _make_authority(authority)
        size = f"{profile.width}x{profile.height}"
        async with AsyncExitStack() as cleanup:
            server = await _spawn((
                xvfb, "-displayfd", "1", "-nolisten", "tcp", "-noreset", "-auth", str(authority),
                "-screen", "0", f"{size}x24",
            ), home, _environment(home, authority), pipe=True)
            cleanup.push_async_callback(_close_process, server)
            raw = await asyncio.wait_for(server.stdout.readline(), 8)
            if not re.fullmatch(rb"[0-9]{1,5}\n", raw):
                raise RuntimeError("The private X11 server did not start")
            display = f":{int(raw)}"
            env = _environment(home, authority, display)
            app = await _spawn(profile.argv, home, env)
            cleanup.push_async_callback(_close_process, app)
            capture = await _spawn((
                ffmpeg, "-nostdin", "-loglevel", "error", "-filter_threads", "1", "-f", "x11grab",
                "-framerate", str(profile.frames_per_second), "-video_size", size,
                "-draw_mouse", "0", "-i", display, "-an", "-pix_fmt", "rgb24",
                "-threads", "1", "-f", "rawvideo", "pipe:1",
            ), home, env, pipe=True)
            cleanup.push_async_callback(_close_process, capture)
            yield RawFrames(capture, app, profile)


@asynccontextmanager
async def fixed_gedit_frames() -> AsyncIterator[RawFrames]:
    """Open the fixed, blank Gedit capture in a dedicated isolated service.

    No request values cross the process boundary. The deployed service must
    isolate the filesystem and IPC; a fresh display is not a host sandbox.
    """
    from simpleoffice_linux_worker_profiles import LINUX_REMOTE_PRESETS, linux_preset_host

    if not linux_preset_host() or os.geteuid() == 0:
        raise PermissionError("The fixed Gedit launcher requires a non-root Linux worker")
    preset = LINUX_REMOTE_PRESETS["gedit"]
    profile = LocalAppProfile(
        ("/usr/bin/dbus-run-session", "--", "/usr/bin/gedit"),
        width=preset.width,
        height=preset.height,
        frames_per_second=5,
    )
    async with private_x11_frames(profile) as frames:
        yield frames
