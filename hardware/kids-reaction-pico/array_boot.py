"""RP2 entry point: install this file as main.py only for a configured array."""


def main():
    from binascii import hexlify
    from hashlib import sha256
    from machine import Pin, UART, unique_id
    from time import sleep_ms, ticks_diff, ticks_ms

    from array_driver import run
    import array_profile
    from array_profile import BUTTONS, DIP, DISPLAY_KEY, FIND_LED, HOLD_MS, RESERVED

    identity = hexlify(sha256(b"simpleoffice-pico-array-v2:" + unique_id()).digest()[:8]).decode("ascii")
    run(Pin, UART, ticks_ms, ticks_diff, sleep_ms, identity, buttons=BUTTONS, dip=DIP,
        find_led=FIND_LED, reserved=RESERVED, display_key=DISPLAY_KEY, hold_ms=HOLD_MS,
        display_factory=getattr(array_profile, "DISPLAY_FACTORY", None),
        display_name=getattr(array_profile, "DISPLAY_NAME", ""))


if __name__ == "__main__":
    main()
