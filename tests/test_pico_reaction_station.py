"""Portable station tests; GPIO, clock and physical buttons are simulated."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hardware" / "kids-reaction-pico"))
try:
    from reaction_station import ReactionStation
finally:
    sys.path.pop(0)


class PicoReactionStationTest(unittest.TestCase):
    period = 1 << 16

    def setUp(self):
        self.time = 0
        self.lamps = []
        self.station = ReactionStation(2, self.light, self.clock, self.diff)

    def clock(self):
        return self.time % self.period

    def diff(self, a, b):
        return (a - b + self.period // 2) % self.period - self.period // 2

    def light(self, on):
        self.lamps.append(on)
        if on:
            self.time += 7

    def at(self, time, down):
        self.time = time
        return self.station.sample(down)

    def test_lamp_start_is_local_and_counts_only_a_debounced_press(self):
        self.assertEqual([False], self.lamps)
        self.assertTrue(self.station.arm(1, 500, False))
        self.assertIsNone(self.at(40, True))
        self.assertIsNone(self.at(48, False))
        self.assertIsNone(self.at(80, True))
        self.assertIsNone(self.at(104, True))
        self.assertEqual((2, 1, "hit", 98), self.at(105, True))
        self.assertEqual([False, True, False], self.lamps)
        self.assertIsNone(self.at(125, True))
        self.assertFalse(self.station.arm(1, 500, False))

    def test_press_held_at_activation_requires_a_stable_release(self):
        self.assertTrue(self.station.arm(2, 500, True))
        self.assertIsNone(self.at(75, True))
        self.assertIsNone(self.at(90, False))
        self.assertIsNone(self.at(100, True))
        self.assertIsNone(self.at(130, True))
        self.assertIsNone(self.at(150, False))
        self.assertIsNone(self.at(175, False))
        self.assertIsNone(self.at(225, True))
        self.assertEqual((2, 2, "hit", 243), self.at(250, True))

    def test_window_is_bounded_with_exact_deadline_and_counter_rollover(self):
        self.time = self.period - 20
        self.assertTrue(self.station.arm(3, 100, False))
        self.assertIsNone(self.at(self.period + 62, True))
        self.assertEqual((2, 3, "miss", 100), self.at(self.period + 87, True))
        self.assertEqual(False, self.lamps[-1])
        self.assertIsNone(self.at(self.period + 90, False))

    def test_cancel_rejects_old_and_overlapping_commands_and_keeps_dark(self):
        self.assertFalse(self.station.arm(True, 500, False))
        self.assertFalse(self.station.arm(1, 0, False))
        self.assertFalse(self.station.arm(1, 120001, False))
        self.assertTrue(self.station.arm(10, 500, False))
        self.assertFalse(self.station.arm(11, 500, False))
        self.station.cancel()
        self.assertFalse(self.lamps[-1])
        self.assertIsNone(self.at(60, True))
        self.assertFalse(self.station.arm(9, 500, False))
        self.assertTrue(self.station.arm(11, 500, False))

    def test_defective_output_is_disarmed_and_ticket_is_not_reactivated(self):
        def failed(on):
            self.lamps.append(on)
            if on:
                raise OSError("fixture")

        self.station = ReactionStation(2, failed, self.clock, self.diff)
        with self.assertRaises(OSError):
            self.station.arm(1, 500, False)
        self.assertEqual([False, False, True, False], self.lamps)
        self.assertFalse(self.station.arm(1, 500, False))
        self.assertIsNone(self.station.sample(False))


if __name__ == "__main__":
    unittest.main()
