"""Opt-in Wi-Fi only Pico boot. Install as main.py instead of either UART game adapter."""


def main():
    from machine import Pin
    import network
    import socket
    import ssl
    import sys
    try:
        import tls
    except ImportError:
        tls = None
    from time import gmtime, sleep_ms, ticks_ms, ticks_diff

    from network_shortcuts import NetworkShortcuts, StatusBlink
    from pico_fixed_https import perform, tls_client_context
    from network_profile import BUTTONS, BINDINGS, HOLD_MS, MIN_UTC_DAY, STATUS_LED, WIFI_SSID, WIFI_PASSWORD

    if (not 2 <= len(BUTTONS) <= 7 or len(set(BUTTONS)) != len(BUTTONS)
            or any(type(pin) is not int or not (0 <= pin <= 22 or 26 <= pin <= 28) for pin in BUTTONS)
            or STATUS_LED != "LED" and (type(STATUS_LED) is not int
                                       or not (0 <= STATUS_LED <= 22 or 26 <= STATUS_LED <= 28)
                                       or STATUS_LED in BUTTONS)):
        raise ValueError("invalid standalone Pico pin configuration")
    if (not isinstance(MIN_UTC_DAY, tuple) or len(MIN_UTC_DAY) != 3
            or any(type(part) is not int for part in MIN_UTC_DAY) or MIN_UTC_DAY[0] < 2025
            or not 1 <= MIN_UTC_DAY[1] <= 12 or not 1 <= MIN_UTC_DAY[2] <= 31
            or not isinstance(WIFI_SSID, str) or not 1 <= len(WIFI_SSID.encode()) <= 32
            or not isinstance(WIFI_PASSWORD, str) or not 8 <= len(WIFI_PASSWORD.encode()) <= 63):
        raise ValueError("provision Wi-Fi and UTC date before using the standalone profile")

    def clock_ready():
        today = gmtime()[:3]
        return MIN_UTC_DAY <= today and today[0] <= MIN_UTC_DAY[0] + 10

    if tls_client_context(ssl, runtime=sys, native_tls=tls) is None:
        raise RuntimeError("Direct HTTPS unavailable: firmware cannot enforce TLS 1.2, certificate and hostname verification. Use USB/UART.")

    wlan = network.WLAN(network.STA_IF)

    def execute(target):
        return perform(target, clock_ready=clock_ready(), monotonic_ms=ticks_ms, ticks_diff=ticks_diff,
                       socket_module=socket, ssl_module=ssl, runtime=sys, native_tls=tls)

    keys = [Pin(pin, Pin.IN, Pin.PULL_UP) for pin in BUTTONS]
    led = Pin(STATUS_LED, Pin.OUT, value=0)
    indicator = StatusBlink(led.value, ticks_diff)
    station = NetworkShortcuts(len(keys), BINDINGS, ticks_diff,
                               lambda: wlan.isconnected() and clock_ready(), execute, hold_ms=HOLD_MS)
    try:
        wlan.active(True)
        wlan.connect(WIFI_SSID, WIFI_PASSWORD)  # One explicitly configured network; no scanning or credential logs.
        while True:
            status = station.sample(tuple(not key.value() for key in keys), ticks_ms())
            now = ticks_ms()
            if status:
                indicator.signal(status, now)
            indicator.pump(now)
            sleep_ms(5)
    finally:
        station.lock()
        led.value(0)
        wlan.active(False)


if __name__ == "__main__":
    main()
