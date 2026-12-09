"""Opt-in SSD1306 status adapter for two common I²C OLED sizes on RP2."""

I2C_PINS = (6, 7)  # I2C1: SDA, SCL
_LATIN = {"ä": "a", "ö": "o", "ü": "u", "Ä": "A", "Ö": "O", "Ü": "U", "ß": "s"}


class _CheckedBus:
    def __init__(self, bus):
        self.bus = bus

    def writeto(self, address, data):
        written = self.bus.writeto(address, data)
        if written != len(data):
            raise OSError("incomplete OLED command")
        return written

    def writevto(self, address, buffers):
        size = sum(len(buffer) for buffer in buffers)
        written = self.bus.writevto(address, buffers)
        if written != size:
            raise OSError("incomplete OLED frame")
        return written


class OledSnapshot:
    """Renders the station's bounded text frame with one framebuffer transfer."""

    def __init__(self, panel, height):
        if height not in (32, 64):
            raise ValueError("OLED height must be 32 or 64 pixels")
        self.panel = panel
        self.columns, self.rows = 16, height // 8

    def busy(self):
        # OLED has no separate refresh hold after the driver's show() call.
        return False

    def start(self, lines):
        if len(lines) > self.rows or any(len(line) > self.columns for line in lines):
            raise ValueError("snapshot does not fit the OLED")
        self.panel.fill(0)
        for row, line in enumerate(lines):
            safe = "".join(_LATIN.get(c, c if " " <= c <= "~" else "?") for c in line)
            self.panel.text(safe, 0, row * 8, 1)
        self.panel.show()


def open_oled(height, address=0x3C):
    """Explicit local hardware profile. No scanning, no automatic driver install."""
    if type(height) is not int or height not in (32, 64):
        raise ValueError("OLED height must be 32 or 64 pixels")
    if type(address) is not int or address not in (0x3C, 0x3D):
        raise ValueError("select the SSD1306 address explicitly")
    try:
        from ssd1306 import SSD1306_I2C
    except ImportError:
        # The array driver treats a missing optional display as unavailable.
        raise OSError("optional SSD1306 MicroPython driver is missing")
    from machine import I2C, Pin

    sda, scl = I2C_PINS
    try:
        bus = I2C(1, sda=Pin(sda), scl=Pin(scl), freq=400_000, timeout=50_000)
    except TypeError:
        # Without a timeout-capable RP2 bus, leave the optional OLED disabled.
        raise OSError("the SSD1306 profile needs RP2 hardware I2C with timeout")
    return OledSnapshot(SSD1306_I2C(128, height, _CheckedBus(bus), addr=address), height)
