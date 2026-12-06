"""RP2 adapter test double; no board or driver is available on the test host."""
import importlib.util
import sys
import unittest
from pathlib import Path

_DRIVER_DIR = Path(__file__).resolve().parents[1] / "hardware" / "kids-reaction-pico"
sys.path.insert(0, str(_DRIVER_DIR))
try:
    spec = importlib.util.spec_from_file_location("pico_reaction_driver", _DRIVER_DIR / "main.py")
    driver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(driver)
finally:
    sys.path.pop(0)

BAUD_RATE, BUTTON_GPIO, CUE_GPIO, MAX_READ = (
    driver.BAUD_RATE, driver.BUTTON_GPIO, driver.CUE_GPIO, driver.MAX_READ,
)



class EndLoop(Exception):
    pass


class PicoDriverTests(unittest.TestCase):
    def setUp(self):
        outer = self

        class Pin:
            IN, OUT, PULL_UP = 1, 2, 4

            def __init__(self, number, mode=None, pull=None, *, value=None):
                self.number = number
                outer.setup[number] = (mode, pull, value)
                if number == CUE_GPIO:
                    outer.cue.append(bool(value))

            def value(self, value=None):
                if value is None:
                    return int(not outer.down)
                if self.number == CUE_GPIO:
                    outer.cue.append(bool(value))

        self.pin_cls = Pin
        self.setup = {}
        self.cue = []
        self.frames = []
        self.read_sizes = []
        self.down = False
        self.now = 0
        self.short = False
        self.closed = False
        self.epoch = b"0123456789abcdef"
        self.network = bytearray(b"HELLO " + self.epoch + b"\nARM " + self.epoch + b" 1 1 7000\n")

    def uart_factory(self, number, **kwargs):
        self.assertEqual(1, number)
        self.assertEqual(BAUD_RATE, kwargs["baudrate"])
        self.assertEqual((4, 5), (kwargs["tx"].number, kwargs["rx"].number))
        self.assertEqual((0, 0), (kwargs["timeout"], kwargs["timeout_char"]))
        return self

    def any(self):
        return len(self.network)

    def read(self, count):
        self.read_sizes.append(count)
        output = bytes(self.network[:count])
        del self.network[:count]
        return output

    def write(self, data):
        self.frames.append(data)
        if self.short and data.startswith(b"TARGET"):
            return len(data) - 1
        return len(data)

    def deinit(self):
        self.closed = True

    def sleep(self, ms):
        self.now += ms
        self.down = self.now >= 101
        if self.now > 130:
            raise EndLoop

    def driver(self):
        driver.run(self.pin_cls, self.uart_factory, lambda: self.now, lambda a, b: a - b, self.sleep)

    def test_gpio_starts_dark_and_uses_local_sample_interval(self):
        with self.assertRaises(EndLoop):
            self.driver()
        self.assertEqual((self.pin_cls.OUT, None, 0), self.setup[CUE_GPIO])
        self.assertEqual((self.pin_cls.IN, self.pin_cls.PULL_UP, None), self.setup[BUTTON_GPIO])
        self.assertEqual([False, False, False], self.cue[:self.cue.index(True)])
        self.assertFalse(self.cue[-1])
        self.assertEqual(1, sum(self.cue))
        self.assertTrue(all(0 < n <= MAX_READ for n in self.read_sizes))
        self.assertEqual(b"HIT " + self.epoch + b" 1 1 125 1\n", self.frames[-1])
        self.assertTrue(self.closed)

    def test_truncated_response_switches_off_and_releases_uart(self):
        self.short = True
        with self.assertRaisesRegex(OSError, "UART write"):
            self.driver()
        self.assertIn(True, self.cue)
        self.assertFalse(self.cue[-1])
        self.assertTrue(self.closed)

    def test_uart_initialization_failure_leaves_gpio_low(self):
        def failed(*_args, **_kwargs):
            raise OSError("fixture")

        self.uart_factory = failed
        with self.assertRaises(OSError):
            self.driver()
        self.assertEqual([False, False], self.cue)
