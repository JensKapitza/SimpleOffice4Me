import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hardware" / "kids-reaction-pico"))
try:
    from network_shortcuts import NetworkShortcuts, StatusBlink
    from pico_fixed_https import Target
finally:
    sys.path.pop(0)


class NetworkShortcutTests(unittest.TestCase):
    def setUp(self):
        self.ready = True
        self.calls = []
        self.now = 0
        self.keys = [False] * 5
        self.target = Target("127.0.0.1", "pico-fixture.test", 443, "/action", "POST", b"fixture-random-ca")
        self.station = NetworkShortcuts(5, {2: self.target, 3: self.target}, lambda a, b: a - b,
                                        lambda: self.ready, self.execute)

    def execute(self, target):
        self.calls.append(target)
        return "result_unknown"

    def sample(self, *keys, advance=30):
        self.now += advance
        self.keys = [key in keys for key in range(1, 6)]
        return self.station.sample(tuple(self.keys), self.now)

    def hold_to_arm(self):
        self.sample()
        self.sample()
        self.sample(1)
        self.sample(1, advance=2050)
        self.sample()
        self.sample()

    def test_long_press_arms_once_and_never_executes_the_arm_key(self):
        self.sample(2)
        self.sample(2)
        self.assertEqual([], self.calls)
        self.hold_to_arm()
        self.assertEqual([], self.calls)
        self.sample(2)
        self.assertEqual("result_unknown", self.sample(2))
        self.sample(2)
        self.sample()
        self.sample()
        self.sample(3)
        self.sample(3)
        self.assertEqual([self.target], self.calls)

    def test_no_send_after_link_loss_or_expiry(self):
        self.hold_to_arm()
        self.ready = False
        self.assertEqual("not_ready", self.sample(2))
        self.ready = True
        self.sample(2)
        self.assertEqual([], self.calls)
        self.hold_to_arm()
        self.assertEqual("expired", self.sample(3, advance=30_001))
        self.sample(3)
        self.assertEqual([], self.calls)

    def test_simultaneous_assigned_presses_fail_closed(self):
        self.hold_to_arm()
        self.sample(2, 3)
        self.assertEqual("not_sent", self.sample(2, 3))
        self.assertEqual([], self.calls)

    def test_a_held_button_before_arming_needs_release(self):
        self.sample()
        self.sample()
        self.sample(2)
        self.sample(2)
        self.sample(1, 2)
        self.assertEqual("armed", self.sample(1, 2, advance=2050))
        self.sample(2)
        self.sample(2)
        self.assertEqual([], self.calls)
        self.sample()
        self.sample()
        self.sample(2)
        self.assertEqual("result_unknown", self.sample(2))

    def test_led_is_not_continuous(self):
        levels = []
        pulse = StatusBlink(levels.append, lambda a, b: a - b)
        pulse.signal("result_unknown", 500)
        for now in (500, 600, 800, 900, 1100, 1200, 1400, 60_000):
            pulse.pump(now)
        self.assertEqual([1, 0, 1, 0, 1, 0, 0, 0], levels)
