"""Static command and frame invariants of the disposable Gedit capture smoke."""
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools.screen_headless_gedit_smoke import has_visible_window, wait_for_gedit_window
from tools.screen_headless_source_smoke import _source


class HeadlessGeditSmokeTest(unittest.TestCase):
    def test_private_child_environment_ignores_host_desktop_and_bus(self):
        target = _source()
        inherited = {
            "DISPLAY": ":95", "WAYLAND_DISPLAY": "wayland-host",
            "XAUTHORITY": "/host/.Xauthority", "DBUS_SESSION_BUS_ADDRESS": "unix:path=/host/session",
            "DBUS_SYSTEM_BUS_ADDRESS": "unix:path=/host/system", "XDG_RUNTIME_DIR": "/host/run",
            "SIMPLEOFFICE_DOCUMENT_ROOT": "/host/documents",
        }
        with TemporaryDirectory() as directory, patch.dict(target.os.environ, inherited):
            home = Path(directory)
            env = target._environment(home, home / "Xauthority", ":1")
            self.assertEqual(env["DISPLAY"], ":1")
            self.assertEqual(env["XAUTHORITY"], str(home / "Xauthority"))
            self.assertEqual(env["HOME"], str(home))
            self.assertEqual(env["XDG_RUNTIME_DIR"], str(home / "runtime"))
            self.assertEqual(env["DBUS_SYSTEM_BUS_ADDRESS"], f"unix:path={home / 'runtime/no-system-bus'}")
            self.assertFalse({"WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "SIMPLEOFFICE_DOCUMENT_ROOT"} & set(env))

    def test_blank_flat_or_truncated_frame_is_not_window(self):
        for color in (b"\x00\x00\x00", b"\xff\xff\xff"):
            self.assertFalse(has_visible_window(color * 320 * 240, 320, 240))
        self.assertFalse(has_visible_window(b"\x00" * 100, 320, 240))

    def test_varied_frame_is_visible(self):
        raw = bytes(range(256)) * (320 * 240 * 3 // 256)
        self.assertTrue(has_visible_window(raw, 320, 240))


class HeadlessGeditReadinessTest(unittest.IsolatedAsyncioTestCase):
    async def test_launcher_calls_the_private_source_with_only_the_fixed_profile(self):
        target = _source()
        marker = object()

        @asynccontextmanager
        async def open_source(profile):
            self.assertEqual(profile.argv, ("/usr/bin/dbus-run-session", "--", "/usr/bin/gedit"))
            self.assertEqual((profile.width, profile.height, profile.frames_per_second), (1024, 720, 5))
            yield marker

        with patch("simpleoffice_linux_worker_profiles.linux_preset_host", return_value=True), \
                patch.object(target.os, "geteuid", return_value=10001, create=True), \
                patch.object(target, "private_x11_frames", open_source):
            async with target.fixed_gedit_frames() as frames:
                self.assertIs(frames, marker)
            with self.assertRaises(TypeError):
                async with target.fixed_gedit_frames(argv=("/usr/bin/other",)):
                    self.fail("Caller-controlled fields reached the fixture")

    async def test_root_or_non_linux_stops_before_capture(self):
        target = _source()
        for linux, euid in ((True, 0), (False, 10001)):
            with self.subTest(linux=linux, euid=euid), \
                    patch("simpleoffice_linux_worker_profiles.linux_preset_host", return_value=linux), \
                    patch.object(target.os, "geteuid", return_value=euid, create=True), \
                    patch.object(target, "private_x11_frames") as forbidden:
                with self.assertRaisesRegex(PermissionError, "non-root Linux worker"):
                    async with target.fixed_gedit_frames():
                        self.fail("Unsafe launcher started")
                forbidden.assert_not_called()

    async def test_waits_until_a_nonempty_window_is_drawn(self):
        class Frames:
            width, height = 16, 16
            calls = 0

            async def read(self):
                self.calls += 1
                return bytes(768) if self.calls == 1 else bytes(range(256)) * 3

        frames = Frames()
        await wait_for_gedit_window(frames)
        self.assertEqual(2, frames.calls)

    async def test_blank_source_fails_after_bounded_attempts(self):
        class Frames:
            width, height = 16, 16
            calls = 0

            async def read(self):
                self.calls += 1
                return bytes(768)

        frames = Frames()
        with self.assertRaisesRegex(AssertionError, "Gedit window"):
            await wait_for_gedit_window(frames)
        self.assertEqual(40, frames.calls)
