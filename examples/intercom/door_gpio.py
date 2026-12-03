"""Optional local GPIO input for one already enrolled standalone door."""
from importlib import import_module
import re
from time import monotonic


def validate_line(chip, offset):
    if (not re.fullmatch(r"/dev/gpiochip[0-9]{1,3}", chip or "")
            or type(offset) is not int or not 0 <= offset <= 1023):
        raise ValueError("choose a GPIO chip and line offset")


def watch(chip, offset, ring, stop):
    validate_line(chip, offset)
    try:
        gpiod = import_module("gpiod")
        line = import_module("gpiod.line")
        request = gpiod.request_lines
        settings = gpiod.LineSettings(direction=line.Direction.INPUT, bias=line.Bias.PULL_UP,
                                      active_low=True)
    except (ImportError, AttributeError) as exc:
        raise ValueError("libgpiod 2 required") from exc
    with request(chip, consumer="simpleoffice-intercom-door", config={offset: settings}) as inputs:
        print("GPIO bereit. Taster erst nach Loslassen aktiv.", flush=True)
        poll(lambda: inputs.get_value(offset) == line.Value.ACTIVE, ring, stop)


def poll(is_pressed, ring, stop, clock=monotonic):
    """Stable release arms one press; startup, sampling gaps and sends disarm."""
    armed = False
    last = stable_since = None
    latest = None
    while not stop.is_set():
        pressed = is_pressed()
        now = clock()
        if latest is None or now - latest >= 0.1:
            armed = False
            last = None
        latest = now
        if pressed != last:
            last, stable_since = pressed, now
        if now - stable_since >= 0.04:
            if not pressed:
                armed = True
            elif armed and not stop.is_set():
                ring()
                armed, latest = False, None
        stop.wait(0.01)
