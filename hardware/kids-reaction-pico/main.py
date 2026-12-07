"""RP2 adapter: dedicated UART, active-low dry button, active-high cue output."""
from reaction_serial import ReactionSerial
from reaction_station import ReactionStation

BAUD_RATE = 115200
UART_ID = 1
UART_TX_GPIO = 4
UART_RX_GPIO = 5
CUE_GPIO = 14
BUTTON_GPIO = 15
MAX_READ = 32


def run(Pin, UART, ticks_ms, ticks_diff, sleep_ms):
    """Run fixed-purpose station I/O; no REPL, filesystem or network commands."""
    cue = Pin(CUE_GPIO, Pin.OUT, value=0)
    uart = None
    try:
        button = Pin(BUTTON_GPIO, Pin.IN, Pin.PULL_UP)
        uart = UART(UART_ID, baudrate=BAUD_RATE, bits=8, parity=None, stop=1,
                    tx=Pin(UART_TX_GPIO), rx=Pin(UART_RX_GPIO), timeout=0, timeout_char=0)

        def write(frame):
            if uart.write(frame) != len(frame):
                raise OSError("incomplete reaction UART write")

        station = ReactionStation(1, cue.value, ticks_ms, ticks_diff)
        serial = ReactionSerial(station, ticks_ms, ticks_diff, write)
        while True:
            available = uart.any()
            data = uart.read(min(available, MAX_READ)) if available else b""
            serial.pump(not button.value(), data or b"")
            sleep_ms(1)
    finally:
        # The independent circuit must also default off during reset/power loss.
        cue.value(0)
        if uart is not None:
            uart.deinit()


def main():
    from machine import Pin, UART
    from time import sleep_ms, ticks_diff, ticks_ms

    run(Pin, UART, ticks_ms, ticks_diff, sleep_ms)


if __name__ == "__main__":
    main()
