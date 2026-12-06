import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hardware" / "kids-reaction-pico"))
try:
    from button_modes import ButtonModes
finally:
    sys.path.pop(0)


class ButtonModeTests(unittest.TestCase):
    def make(self, count=7, **options):
        self.m = ButtonModes(count, lambda a, b: ((a - b + 32768) % 65536) - 32768, **options)
        self.t = 0
        self.sample()
        self.sample(25)

    def sample(self, elapsed=0, *ids):
        self.t = (self.t + elapsed) % 65536
        return self.m.sample(tuple(i in ids for i in range(1, self.m.count + 1)), self.t)

    def test_physical_ids_prelling_simultaneous_and_no_boot_event(self):
        self.make()
        self.assertEqual([], self.sample(0, 7))
        self.assertEqual([], self.sample(25, 7))
        self.assertTrue(self.m.select_mode(self.m.SHORTCUT))
        self.assertEqual([], self.sample(5, 3, 5, 7))
        self.assertEqual([], self.sample(3, 7))
        self.assertEqual([], self.sample(2, 3, 5, 7))
        self.assertEqual([("shortcut_press", 3), ("shortcut_press", 5)], self.sample(25, 3, 5, 7))
        self.assertEqual([], self.sample(1000, 3, 5, 7))

    def test_first_short_only_on_release_then_long_only_changes_mode_once(self):
        self.make(5)
        self.assertTrue(self.m.select_mode(self.m.SHORTCUT))
        self.sample(1, 1)
        self.assertEqual([], self.sample(25, 1))
        self.sample(100)
        self.assertEqual([("shortcut_press", 1)], self.sample(25))
        self.sample(1, 1)
        self.sample(25, 1)
        self.assertEqual([("mode", "game")], self.sample(1975, 1))
        self.assertEqual([], self.sample(5000, 1))
        self.sample()
        self.assertEqual([], self.sample(25))

    def test_round_uses_first_valid_edge_and_defers_mode_change(self):
        self.make()
        self.assertTrue(self.m.select_mode(self.m.GAME))
        self.assertTrue(self.m.begin_round())
        self.assertFalse(self.m.select_mode(self.m.SHORTCUT))
        edge = self.t + 1
        self.sample(1, 1, 7)
        self.assertEqual([("game_press", 1, edge), ("game_press", 7, edge)], self.sample(25, 1, 7))
        self.assertEqual([("mode_deferred", "shortcut")], self.sample(1975, 1, 7))
        self.assertEqual("game", self.m.mode)
        self.assertEqual(("mode", "shortcut"), self.m.finish_round())
        self.assertEqual([], self.sample(1, 1, 7))
        self.sample(1)
        self.assertEqual([], self.sample(25))
        self.sample(1, 7)
        self.assertEqual([("shortcut_press", 7)], self.sample(25, 7))

    def test_lock_clears_pending_change_and_discards_held_buttons(self):
        self.make()
        self.m.select_mode(self.m.GAME)
        self.m.begin_round()
        self.sample(1, 1)
        self.sample(2000, 1)
        self.m.lock()
        self.assertIsNone(self.m.finish_round())
        self.assertEqual("locked", self.m.mode)
        self.assertEqual([], self.sample(3000, 1))
        self.sample(1)
        self.assertEqual([], self.sample(25))
        self.assertEqual("locked", self.m.mode)

    def test_dip_denies_game_and_aborts_without_switching_to_active_shortcuts(self):
        self.make(game_allowed=False)
        self.assertFalse(self.m.select_mode(self.m.GAME))
        self.assertTrue(self.m.select_mode(self.m.SHORTCUT))
        self.m.set_game_permission(True)
        self.assertEqual("shortcut", self.m.mode)
        self.assertFalse(self.m.begin_round())
        self.assertTrue(self.m.select_mode(self.m.GAME))
        self.assertTrue(self.m.begin_round())
        self.sample(1, 3)
        self.assertEqual(("round_aborted", "game_disabled"), self.m.set_game_permission(False))
        self.assertEqual([], self.sample(25, 3))
        self.assertEqual("locked", self.m.mode)
        self.assertIsNone(self.m.finish_round())
        self.assertTrue(self.m.select_mode(self.m.SHORTCUT))
        self.assertEqual([], self.sample(1000, 3))

    def test_reserved_display_input_only_pages_outside_a_round(self):
        self.make(display_key=2)
        self.m.select_mode(self.m.SHORTCUT)
        self.sample(1, 2, 3)
        self.assertEqual([("display_next",), ("shortcut_press", 3)], self.sample(25, 2, 3))
        self.assertTrue(self.m.select_mode(self.m.GAME))
        self.assertTrue(self.m.begin_round())
        self.sample(1)
        self.sample(25)
        self.sample(1, 2)
        self.assertEqual([], self.sample(25, 2))

    def test_rollover_and_release_just_before_threshold(self):
        self.make()
        self.m.select_mode(self.m.SHORTCUT)
        self.t = 65000
        self.sample(1, 1)
        self.sample(25, 1)
        self.sample(1974)
        self.assertEqual([("shortcut_press", 1)], self.sample(25))
        self.assertEqual("shortcut", self.m.mode)


if __name__ == "__main__":
    unittest.main()
