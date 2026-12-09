"""Opt-in RP2 array firmware adapter. The original single-button main stays unchanged."""
from array_session import ArraySession
from button_modes import ButtonModes

UART_ID = 1
UART_TX = 4
UART_RX = 5
CUE = 14
MAX_READ = 32
GRANT_MS = 40


def validate_profile(buttons, dip, find_led, reserved):
    if not 2 <= len(buttons) <= 7:
        raise ValueError("array requires two to seven momentary pins")
    used = [UART_TX, UART_RX, CUE]
    used.extend(buttons)
    used.extend(reserved)
    if dip is not None:
        used.append(dip)
    if find_led is not None and find_led != "LED":
        used.append(find_led)
    if any(type(pin) is not int or not (0 <= pin <= 22 or 26 <= pin <= 28) for pin in used):
        raise ValueError("invalid exposed RP2 GPIO")
    if len(set(used)) != len(used):
        raise ValueError("array GPIO assignment overlaps")


def run(Pin, UART, ticks_ms, ticks_diff, sleep_ms, identity, *, buttons, dip=None, find_led=None,
        reserved=(), display_key=None, hold_ms=2000, display_factory=None, display_name=""):
    validate_profile(buttons, dip, find_led, reserved)
    inputs = ButtonModes(len(buttons), ticks_diff, hold_ms=hold_ms, display_key=display_key,
                         game_allowed=dip is None)
    if (display_key is not None or display_factory is not None) and not callable(display_factory):
        raise ValueError("display key requires a cooperative display adapter")
    display = None
    if display_factory is not None:
        from station_display import StationDisplay
        try:
            display = StationDisplay(display_factory(), ticks_diff, name=display_name)
        except OSError:
            # Leave an explicitly reserved display key reserved even if setup fails.
            display = None
    cue = Pin(CUE, Pin.OUT, value=0)
    locator = uart = session = None
    try:
        if find_led is not None:
            locator = Pin(find_led, Pin.OUT, value=0)
        keys = [Pin(pin, Pin.IN, Pin.PULL_UP) for pin in buttons]
        permit = None if dip is None else Pin(dip, Pin.IN, Pin.PULL_UP)
        uart = UART(UART_ID, baudrate=115200, bits=8, parity=None, stop=1,
                    tx=Pin(UART_TX), rx=Pin(UART_RX), timeout=0, timeout_char=0)

        def write(data):
            if uart.write(data) != len(data):
                raise OSError("incomplete array UART write")

        session = ArraySession(identity, inputs, ticks_ms, ticks_diff, write, cue.value,
                               None if locator is None else locator.value,
                               None if display is None else display.next_page)
        grant_since = None
        while True:
            allowed = permit is None
            if permit is not None:
                if permit.value():
                    grant_since = None
                else:
                    now = ticks_ms()
                    if grant_since is None:
                        grant_since = now
                    allowed = ticks_diff(now, grant_since) >= GRANT_MS
            available = uart.any()
            data = uart.read(min(available, MAX_READ)) if available else b""
            session.pump(tuple(not key.value() for key in keys), data or b"", allowed)
            if display is not None:
                display.update(ticks_ms(), identity, inputs.mode, session.epoch is not None,
                               round_active=inputs.round_active)
            sleep_ms(1)
    finally:
        # External loads must also default safely off during power loss.
        try:
            if session is not None:
                session.close()
        finally:
            cue.value(0)
            if locator is not None:
                locator.value(0)
            if uart is not None:
                uart.deinit()
