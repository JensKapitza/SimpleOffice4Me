"""Desktop tests for Pico frames and the physical-output safety contract."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hardware" / "kids-reaction-pico"))
try:
    from reaction_serial import ReactionSerial
    from reaction_station import ReactionStation
finally:
    sys.path.pop(0)


class PicoReactionSerialTest(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.light = False
        self.out = []
        self.epoch = "24a5bcdef67890af"
        def clock():
            return self.now

        def difference(a, b):
            return a - b

        station = ReactionStation(1, self.switch, clock, difference)
        self.serial = ReactionSerial(station, clock, difference, self.out.append)

    def switch(self, on):
        self.light = on

    def send(self, cmd, *args, down=False):
        self.serial.pump(down, (" ".join([cmd, self.epoch, *map(str, args)]) + "\n").encode())

    def test_split_hello_malformed_and_wrong_station_do_not_arm(self):
        self.serial.pump(False, b"HEL")
        self.serial.pump(False, b"LO " + self.epoch.encode() + b"\n")
        self.assertEqual([f"READY {self.epoch} 1\n".encode()], self.out)
        self.serial.pump(False, b"X" * 128 + b"\n\x01\n")
        self.send("ARM", 1, 2, 7000)
        self.send("ARM", "01", 1, 7000)
        self.send("ARM", 1, 1, 8001)
        self.assertFalse(self.light)
        self.send("ARM", 1, 1, 7000)
        self.assertTrue(self.light)
        self.assertEqual(f"TARGET {self.epoch} 1 1 7000\n".encode(), self.out[-1])

    def test_hit_is_local_time_once_then_fresh_ticket_works(self):
        self.send("HELLO")
        self.send("ARM", 5, 1, 7000)
        self.now = 123
        self.serial.pump(True)
        self.now = 149
        self.serial.pump(True)
        self.assertEqual(f"HIT {self.epoch} 5 1 149 1\n".encode(), self.out[-1])
        self.assertFalse(self.light)
        before = list(self.out)
        self.send("ARM", 5, 1, 7000)
        self.serial.pump(True)
        self.assertEqual(before, self.out)
        self.send("ARM", 6, 1, 7000)
        self.assertTrue(self.light)
        self.send("STOP")
        self.assertFalse(self.light)

    def test_watchdog_ignores_repeated_heartbeat_and_requires_new_epoch(self):
        self.send("HELLO")
        self.send("ARM", 1, 1, 0)
        self.now = 1000
        self.send("KEEP", 1)
        self.now = 1900
        self.send("KEEP", 1)
        self.assertTrue(self.light)
        self.now = 3000
        self.serial.pump(False)
        self.assertFalse(self.light)
        self.send("HELLO")
        self.send("ARM", 2, 1, 0)
        self.assertFalse(self.light)
        previous, self.epoch = self.epoch, "eeeeeeeeeeeeeeee"
        self.send("HELLO")
        self.send("ARM", 1, 1, 0)
        self.assertTrue(self.light)
        self.serial.pump(False, f"STOP {previous}\nHELLO {previous}\n".encode())
        self.assertTrue(self.light)

    def test_fresh_epoch_resets_even_the_maximum_previous_ticket(self):
        self.send("HELLO")
        self.send("ARM", 0xFFFFFFFF, 1, 7000)
        self.assertTrue(self.light)
        self.epoch = "ffffffffffffffff"
        self.send("HELLO")
        self.assertFalse(self.light)
        self.send("ARM", 1, 1, 7000)
        self.assertEqual(f"TARGET {self.epoch} 1 1 7000\n".encode(), self.out[-1])

    def test_watchdog_and_deadline_are_independent(self):
        self.send("HELLO")
        self.send("ARM", 4, 1, 7000)
        for i in range(1, 7):
            self.now = i * 1000
            self.send("KEEP", i)
        self.now = 7000
        self.serial.pump(False)
        self.assertEqual(f"MISS {self.epoch} 4 1\n".encode(), self.out[-1])
        self.assertFalse(self.light)

    def test_output_exception_darkens_station(self):
        self.send("HELLO")

        def fail(_data):
            raise OSError("fixture")

        self.serial.emit = fail
        with self.assertRaises(OSError):
            self.send("ARM", 3, 1, 7000)
        self.assertFalse(self.light)
        self.assertFalse(self.serial.linked)
