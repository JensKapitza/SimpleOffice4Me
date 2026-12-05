import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hardware" / "kids-reaction-pico"))
try:
    from array_session import ArraySession, FIND_MS
    from button_modes import ButtonModes
finally:
    sys.path.pop(0)


class Station:
    def __init__(self, identity="0123456789abcdef", count=7):
        self.now = 0
        self.frames, self.cue, self.find = [], [], []
        self.identity = identity
        self.mode = ButtonModes(count, lambda a, b: a - b)
        self.serial = ArraySession(identity, self.mode, lambda: self.now, lambda a, b: a - b,
                                   self.frames.append, self.cue.append, self.find.append)
        self.epoch = "1133557799bbddff"
        self.step()
        self.step(25)

    def step(self, delta=0, down=(), data=b"", allowed=True):
        self.now += delta
        self.serial.pump(tuple(i in down for i in range(1, self.mode.count + 1)), data, allowed)

    def send(self, command, *args, **kwargs):
        self.step(data=(" ".join([command, self.epoch, *map(str, args)]) + "\n").encode(), **kwargs)

    def handshake(self):
        self.send("HELLO2")
        return self.frames[-1]


class ArraySessionTests(unittest.TestCase):
    def test_handshake_separates_legacy_and_requires_explicit_opt_in(self):
        a = Station()
        a.send("HELLO")
        a.send("MODE2", 1, "shortcut")
        self.assertEqual([], a.frames)
        self.assertEqual(b"READY2 1133557799bbddff 0123456789abcdef 7 locked\n", a.handshake())
        a.step(1, (3,))
        a.step(25, (3,))
        self.assertEqual(1, len(a.frames))
        a.send("MODE2", 1, "shortcut", down=(3,))
        a.step(25, (3,))
        self.assertEqual(2, len(a.frames))
        a.step(1)
        a.step(25)
        a.step(1, (3,))
        a.step(25, (3,))
        self.assertTrue(a.frames[-1].endswith(b" 1 3\n"))

    def test_replay_dip_deny_and_watchdog_all_go_dark(self):
        a = Station()
        a.handshake()
        a.send("MODE2", 1, "game")
        a.send("ROUND2", 2)
        a.send("ARM2", 3, 1, 4000)
        self.assertTrue(a.cue[-1])
        a.step(1, allowed=False)
        self.assertIn(b"ABORTED2 ", a.frames[-1])
        self.assertFalse(a.cue[-1])
        a.send("MODE2", 4, "game", allowed=False)
        a.send("ARM2", 5, 2, 4000, allowed=False)
        self.assertFalse(a.cue[-1])
        a.step(2100, down=(7,), allowed=False)
        self.assertEqual("locked", a.mode.mode)
        self.assertIsNone(a.serial.epoch)
        frame_count = len(a.frames)
        a.send("HELLO2", allowed=False)
        self.assertEqual(frame_count, len(a.frames))

    def test_round_measures_first_valid_edge_independently_and_ignores_duplicate(self):
        a = Station(count=5)
        a.handshake()
        a.send("MODE2", 1, "game")
        a.send("ROUND2", 2)
        a.send("ARM2", 3, 9, 4000)
        a.step(102, (3, 5))
        a.step(25, (3, 5))
        self.assertTrue(a.frames[-1].startswith(b"HIT2 "))
        self.assertTrue(a.frames[-1].endswith(b" 9 3 102\n"))
        frame_count = len(a.frames)
        a.send("ARM2", 4, 9, 4000, down=(3, 5))
        self.assertEqual(frame_count, len(a.frames))
        self.assertFalse(a.cue[-1])

    def test_stable_ids_gate_bounded_blink_and_game_has_priority(self):
        a = Station()
        b = Station("fedcba9876543210")
        self.assertNotEqual(a.handshake(), b.handshake())
        a.send("LOCATE2", 1, a.identity)
        b.send("LOCATE2", 1, a.identity)
        self.assertTrue(a.find[-1])
        self.assertFalse(b.find[-1])
        a.step(FIND_MS)
        self.assertFalse(a.find[-1])
        a.send("LOCATE2", 2, a.identity)
        a.send("MODE2", 3, "game")
        a.send("ROUND2", 4)
        self.assertFalse(a.find[-1])
        a.send("LOCATE2", 5, a.identity)
        self.assertFalse(a.find[-1])

    def test_crlf_is_allowed_only_at_frame_end(self):
        a = Station()
        a.step(data=f"HELLO2 {a.epoch}\r".encode())
        self.assertEqual([], a.frames)
        a.step(data=b"\n")
        self.assertTrue(a.frames[-1].startswith(b"READY2 "))
        before = len(a.frames)
        for verb, arg in (("MO\rDE2", "shortcut"), ("MODE2", "short\rcut"),
                          ("MODE2", "shortcut\r\r")):
            with self.subTest(verb=verb, arg=arg):
                a.send(verb, 1, arg)
                self.assertEqual(before, len(a.frames))
                self.assertEqual("locked", a.mode.mode)
        a.send("MODE2", 1, "shortcut")
        self.assertEqual("shortcut", a.mode.mode)

    def test_watchdog_discards_partial_handshake_until_next_lf(self):
        a = Station()
        a.handshake()
        a.send("MODE2", 1, "game")
        a.send("ROUND2", 2)
        a.send("ARM2", 3, 1, 4000)
        new_epoch = "0123456789abcdef"
        a.step(data=f"HELLO2 {new_epoch[:8]}".encode())
        before = len(a.frames)
        a.step(2000, data=(new_epoch[8:] + "\n").encode())
        self.assertIsNone(a.serial.epoch)
        self.assertEqual("locked", a.mode.mode)
        self.assertFalse(a.cue[-1])
        self.assertEqual(before, len(a.frames))
        a.step(data=f"HELLO2 {new_epoch}\n".encode())
        self.assertEqual(new_epoch, a.serial.epoch)
        self.assertTrue(a.frames[-1].startswith(b"READY2 "))

    def test_serial_write_error_locks_and_drops_cues(self):
        a = Station()
        a.handshake()
        a.send("MODE2", 1, "game")
        a.send("ROUND2", 2)
        def fail(_frame):
            raise OSError("synthetic write error")
        a.serial.emit = fail
        with self.assertRaises(OSError):
            a.send("ARM2", 3, 1, 4000)
        self.assertFalse(a.cue[-1])
        self.assertFalse(a.find[-1])
        self.assertEqual("locked", a.mode.mode)


if __name__ == "__main__":
    unittest.main()
