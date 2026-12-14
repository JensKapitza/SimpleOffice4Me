"""Static command and frame invariants of the disposable Gedit capture smoke."""
import unittest

from tools.screen_headless_gedit_smoke import fixed_gedit_profile, has_visible_window, wait_for_gedit_window
from tools.screen_headless_source_smoke import _source


class HeadlessGeditSmokeTest(unittest.TestCase):
    def test_profile_is_fixed_and_matches_catalog(self):
        profile = fixed_gedit_profile(_source().LocalAppProfile)
        self.assertEqual(profile.argv, ("/usr/bin/dbus-run-session", "--", "/usr/bin/gedit"))
        self.assertEqual((profile.width, profile.height, profile.frames_per_second), (1024, 720, 5))

    def test_blank_flat_or_truncated_frame_is_not_window(self):
        for color in (b"\x00\x00\x00", b"\xff\xff\xff"):
            self.assertFalse(has_visible_window(color * 320 * 240, 320, 240))
        self.assertFalse(has_visible_window(b"\x00" * 100, 320, 240))

    def test_varied_frame_is_visible(self):
        raw = bytes(range(256)) * (320 * 240 * 3 // 256)
        self.assertTrue(has_visible_window(raw, 320, 240))


class HeadlessGeditReadinessTest(unittest.IsolatedAsyncioTestCase):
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
