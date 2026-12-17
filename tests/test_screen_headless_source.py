"""Contract tests for the Linux worker without touching a real user display."""
import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from app.screen_headless_source import LocalAppProfile, _make_authority, private_x11_frames


class HeadlessSourceTests(unittest.IsolatedAsyncioTestCase):
    def test_profile_requires_fixed_path_and_bounded_frames(self):
        for args in (("xmessage",), ("/usr/bin/xmessage", "bad\x00argument"), ()):
            with self.assertRaises(ValueError):
                LocalAppProfile(args)
        with self.assertRaises(ValueError):
            LocalAppProfile(("/usr/bin/xmessage",), width=4096)

    def test_per_session_x11_authority_is_private_and_random(self):
        with tempfile.TemporaryDirectory() as work:
            a, b = [Path(work) / name for name in ("a", "b")]
            _make_authority(a)
            _make_authority(b)
            self.assertEqual(0o600, a.stat().st_mode & 0o777)
            self.assertEqual(struct.pack(">H", 65535), a.read_bytes()[:2])
            self.assertNotEqual(a.read_bytes()[-16:], b.read_bytes()[-16:])

    async def test_worker_refuses_root(self):
        with patch("app.screen_headless_source.os.geteuid", return_value=0):
            with self.assertRaises(PermissionError):
                async with private_x11_frames(LocalAppProfile(("/usr/bin/xmessage",))):
                    self.fail("A privileged process must not launch")

    async def test_capture_is_bound_to_child_display_without_host_credentials(self):
        display = Mock(stdout=Mock(readline=AsyncMock(return_value=b"65\n")))
        app = Mock(stdout=None, returncode=None)
        ffmpeg = Mock(stdout=Mock(readexactly=AsyncMock(return_value=b"fixture")))
        profile = LocalAppProfile(("/usr/bin/xmessage", "test"), 320, 240, 1)
        with (
            patch("app.screen_headless_source.os.geteuid", return_value=10001),
            patch.dict(os.environ, {"DISPLAY": ":1", "WAYLAND_DISPLAY": "wayland-7", "SECRET_KEY": "fixture"}),
            patch("app.screen_headless_source._spawn", side_effect=[display, app, ffmpeg]) as spawn,
            patch("app.screen_headless_source._stop_group", new_callable=AsyncMock) as stop,
        ):
            async with private_x11_frames(profile) as frames:
                self.assertEqual(b"fixture", await frames.read())
                app.returncode = 0
                with self.assertRaises(EOFError):
                    await frames.read()
        server_args, _, server_env = spawn.call_args_list[0].args
        self.assertIn("-auth", server_args)
        self.assertIn("-nolisten", server_args)
        self.assertNotIn("DISPLAY", server_env)
        for call in spawn.call_args_list[1:]:
            self.assertEqual(":65", call.args[2]["DISPLAY"])
            self.assertNotIn("SECRET_KEY", call.args[2])
            self.assertNotIn("WAYLAND_DISPLAY", call.args[2])
        self.assertEqual([ffmpeg, app, display], [call.args[0] for call in stop.call_args_list])

    async def test_cleanup_continues_after_capture_stop_failure(self):
        display = Mock(stdout=Mock(readline=AsyncMock(return_value=b"65\n")))
        app = Mock(stdout=None)
        capture = Mock(stdout=Mock())
        with (
            patch("app.screen_headless_source.os.geteuid", return_value=10001),
            patch("app.screen_headless_source._spawn", side_effect=[display, app, capture]),
            patch("app.screen_headless_source._stop_group", new_callable=AsyncMock,
                  side_effect=[TimeoutError("capture stop"), None, None]) as stop,
        ):
            with self.assertRaisesRegex(TimeoutError, "capture stop"):
                async with private_x11_frames(LocalAppProfile(("/usr/bin/xmessage",))):
                    pass
        self.assertEqual([capture, app, display], [call.args[0] for call in stop.call_args_list])
        display.stdout._transport.close.assert_called_once()

    async def test_pipe_close_failure_still_stops_every_process(self):
        display = Mock(stdout=Mock(readline=AsyncMock(return_value=b"65\n")))
        app = Mock(stdout=None)
        capture = Mock(stdout=Mock())
        capture.stdout._transport.close.side_effect = OSError("pipe close")
        with (
            patch("app.screen_headless_source.os.geteuid", return_value=10001),
            patch("app.screen_headless_source._spawn", side_effect=[display, app, capture]),
            patch("app.screen_headless_source._stop_group", new_callable=AsyncMock) as stop,
        ):
            with self.assertRaisesRegex(OSError, "pipe close"):
                async with private_x11_frames(LocalAppProfile(("/usr/bin/xmessage",))):
                    pass
        self.assertEqual([capture, app, display], [call.args[0] for call in stop.call_args_list])

    async def test_partial_startup_stops_display_and_app(self):
        display = Mock(stdout=Mock(readline=AsyncMock(return_value=b"65\n")))
        app = Mock(stdout=None)
        with (
            patch("app.screen_headless_source.os.geteuid", return_value=10001),
            patch("app.screen_headless_source._spawn", side_effect=[display, app, OSError("capture start")]),
            patch("app.screen_headless_source._stop_group", new_callable=AsyncMock) as stop,
        ):
            with self.assertRaisesRegex(OSError, "capture start"):
                async with private_x11_frames(LocalAppProfile(("/usr/bin/xmessage",))):
                    self.fail("A failed capture must not produce frames")
        self.assertEqual([app, display], [call.args[0] for call in stop.call_args_list])
