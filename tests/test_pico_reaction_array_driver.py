import ast
import importlib
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hardware" / "kids-reaction-pico"))
try:
    from array_driver import CUE, run, validate_profile
    importlib.import_module("display_refresh")
    importlib.import_module("station_display")
finally:
    sys.path.pop(0)


class EndLoop(Exception):
    pass


class DriverTests(unittest.TestCase):
    def test_array_driver_avoids_unsupported_sequence_unpacking(self):
        path = Path(__file__).resolve().parents[1] / "hardware" / "kids-reaction-pico" / "array_driver.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        unsupported = [
            node.lineno for node in ast.walk(tree)
            if isinstance(node, (ast.List, ast.Tuple, ast.Set))
            and any(isinstance(item, ast.Starred) for item in node.elts)
        ]
        self.assertEqual([], unsupported)

    def test_oled_reserved_pins_remain_excluded(self):
        validate_profile((15, 10, 11, 12, 13, 16, 17), 2, "LED", (6, 7))

        def forbidden(*args, **kwargs):
            self.fail("hardware must not be opened for overlapping OLED pins")

        for buttons, dip, led in (((6, 15), None, None), ((15, 16), 7, None), ((15, 16), None, 6)):
            with self.subTest(buttons=buttons, dip=dip, led=led), self.assertRaisesRegex(ValueError, "overlaps"):
                run(forbidden, forbidden, lambda: 0, lambda a, b: a - b, forbidden,
                    "0123456789abcdef", buttons=buttons, dip=dip, find_led=led,
                    reserved=(6, 7), display_factory=forbidden)

    def test_pin_conflicts_reject_before_output_activation(self):
        for bits in [((15, 4), None, None, ()), ((15, 16), 16, None, ()),
                     ((15, 16), 12, 14, ()), ((15, 16), 12, "LED", (16,)),
                     ((15, 23), None, None, ()), ((15,), None, None, ())]:
            with self.subTest(profile=bits), self.assertRaises(ValueError):
                validate_profile(*bits)

    def test_invalid_display_or_hold_configuration_opens_no_pins_or_uart(self):
        def forbidden(*args, **kwargs):
            self.fail("hardware must not be opened for an invalid profile")

        for options in ({"display_key": 1}, {"display_key": 6}, {"display_key": 3}, {"hold_ms": 999}, {"hold_ms": 5001}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                run(forbidden, forbidden, lambda: 0, lambda a, b: a - b, forbidden,
                    "0123456789abcdef", buttons=(15, 10, 11, 12, 13), dip=2, find_led="LED",
                    **options)

    def test_gpio_loop_uses_five_active_low_keys_and_dip_denial(self):
        for display_mode in ("none", "busy", "unavailable"):
            with self.subTest(display=display_mode):
                self._run_driver(display_mode)

    def _run_driver(self, display_mode):
        frames, outputs, sizes, display_calls = [], [], [], []
        incoming = bytearray()
        epoch = "0011223344556677"
        now, closed = 0, False

        class Pin:
            IN, OUT, PULL_UP = 1, 2, 3

            def __init__(self, pin, mode=None, pull=None, *, value=None):
                self.pin = pin
                if mode == self.OUT:
                    outputs.append((pin, bool(value)))

            def value(self, value=None):
                if value is not None:
                    outputs.append((self.pin, bool(value)))
                    return None
                if self.pin == 2:
                    return int(now >= 99)
                if self.pin == 11:
                    return int(not (68 <= now <= 95))
                if self.pin == 10:
                    return int(not (120 <= now <= 149))
                return 1

        class UART:
            def __init__(self, number, **kwargs):
                self.number = number

            def any(self):
                return len(incoming)

            def read(self, size):
                sizes.append(size)
                data = bytes(incoming[:size])
                del incoming[:size]
                return data

            def write(self, data):
                frames.append(data.decode().strip())
                return len(data)

            def deinit(self):
                nonlocal closed
                closed = True

        def queue(verb, suffix=""):
            incoming.extend(f"{verb} {epoch}{suffix}\n".encode())

        def sleep(ms):
            nonlocal now
            now += ms
            if now == 1:
                queue("HELLO2")
                queue("MODE2", " 1 game")  # denied before stable DIP grant
            elif now == 42:
                queue("MODE2", " 2 game")
                queue("ROUND2", " 3")
                queue("ARM2", " 4 1 4000")
            elif now == 110:
                queue("MODE2", " 5 shortcut")
            elif now == 160:
                raise EndLoop

        class Backend:
            columns, rows = 20, 6

            def busy(self):
                display_calls.append(("busy", now))
                return bool(now)

            def start(self, frame):
                self.frame = frame
                display_calls.append(("start", now))

        display = Backend()

        def unavailable():
            raise OSError("panel disconnected")

        factory = {"none": None, "busy": lambda: display, "unavailable": unavailable}[display_mode]
        with self.assertRaises(EndLoop):
            run(Pin, UART, lambda: now, lambda a, b: a - b, sleep, "0123456789abcdef",
                buttons=(15, 10, 11, 12, 13), dip=2, find_led="LED",
                display_factory=factory, display_key=None if factory is None else 5)
        self.assertEqual(1, sum(x.endswith(" 0123456789abcdef game 2") for x in frames))
        self.assertTrue(any(x.startswith("DENIED2 ") and x.endswith(" 1 mode") for x in frames))
        self.assertEqual(1, sum(x.startswith("TARGET2 ") for x in frames))
        hits = [x for x in frames if x.startswith("HIT2 ")]
        self.assertEqual(1, len(hits))
        self.assertTrue(hits[0].endswith(" 1 3 24"), hits)
        if display_mode == "busy":
            self.assertEqual([("start", 0)], [call for call in display_calls if call[0] == "start"])
            self.assertTrue(all(not 60 <= tick < 99 for _, tick in display_calls))
            self.assertEqual("Snapshot", display.frame[0])
        else:
            self.assertEqual([], display_calls)
        self.assertEqual(1, sum(x.startswith("ABORTED2 ") for x in frames))
        self.assertEqual(1, sum(x.startswith("BUTTON2 ") and x.endswith(" 1 2") for x in frames))
        self.assertTrue(all(0 < size <= 32 for size in sizes))
        self.assertIn((CUE, True), outputs)
        self.assertEqual((CUE, False), next(x for x in reversed(outputs) if x[0] == CUE))
        self.assertTrue(closed)
