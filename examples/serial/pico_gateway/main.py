"""Copy with sensor_link.py and an individually configured node_settings.py."""
import time

import node_settings as cfg
from sensor_link import elapsed_ms, gateway_handler, now_ms, sensor_handler, serve


def wlan_station():
    import network

    station_if = getattr(network.WLAN, "IF_STA", None)
    if station_if is None:
        station_if = network.STA_IF
    wlan = network.WLAN(station_if)
    wlan.active(True)
    return wlan, network.STAT_CONNECTING


def wait_for_wlan(wlan, connecting_status):
    if wlan.isconnected():
        return wlan.ifconfig()[0]
    restart_stalled = False
    while True:
        started = now_ms()
        try:
            if restart_stalled:
                wlan.disconnect()
            wlan.connect(cfg.WIFI_SSID, cfg.WIFI_PASSWORD)
        except OSError:
            # Port errors can contain network details; report only the stage.
            print("WLAN driver could not start a connection; retrying in 20 s")
            time.sleep(20)
            continue

        while not wlan.isconnected() and elapsed_ms(started) < 20000:
            time.sleep(0.25)
        if wlan.isconnected():
            return wlan.ifconfig()[0]

        print("Still waiting for WLAN; check the 2.4 GHz network and configuration")
        # A live attempt may be waiting for DHCP after association; let it finish.
        while wlan.status() == connecting_status and elapsed_ms(started) < 60000:
            if wlan.isconnected():
                return wlan.ifconfig()[0]
            time.sleep(0.25)
        if wlan.isconnected():
            return wlan.ifconfig()[0]
        restart_stalled = wlan.status() == connecting_status


def measuring_function():
    if cfg.SENSOR == "rp2_chip_temperature":
        from machine import ADC

        adc = ADC(4)

        def measure():
            # RP2040 internal chip temperature, a rough demo, not room temperature.
            volts = adc.read_u16() * 3.3 / 65535
            return round(27 - (volts - 0.706) / 0.001721, 2)

        return measure
    if cfg.SENSOR == "demo":
        return lambda: cfg.DEMO_VALUE
    raise ValueError("Choose a supported sensor or add a local measuring function")


def handler_factory():
    if cfg.ROLE == "node":
        measure = measuring_function()
        return lambda: sensor_handler(cfg.NODE_ID, measure)
    if cfg.ROLE == "gateway":
        return lambda: gateway_handler(cfg.SOURCES, getattr(cfg, "GATEWAY_CACHE_MS", 1000))
    raise ValueError("Set ROLE to node or gateway")


def serve_wifi(new_handler, wlan, connecting_status):
    while True:
        try:
            ip = wait_for_wlan(wlan, connecting_status)
        except OSError:
            # Status and DHCP-address reads can transiently fail too.
            print("WLAN status unavailable; retrying in 20 s")
            time.sleep(20)
            continue

        def same_binding():
            return wlan.isconnected() and wlan.ifconfig()[0] == ip

        print("Sensor", cfg.ROLE, ip, cfg.PORT)
        try:
            # Discard short-lived readings from before the interruption.
            serve(ip, cfg.PORT, cfg.ALLOW_FROM_IP, new_handler(), same_binding)
        except OSError:
            print("Sensor listener unavailable; retrying")
        else:
            print("WLAN or local address changed; restarting sensor listener")
        time.sleep(2)


def main():
    new_handler = handler_factory()
    if cfg.BIND_IP:
        print("Sensor", cfg.ROLE, cfg.BIND_IP, cfg.PORT)
        serve(cfg.BIND_IP, cfg.PORT, cfg.ALLOW_FROM_IP, new_handler())
        return
    wlan, connecting_status = wlan_station()
    serve_wifi(new_handler, wlan, connecting_status)


if __name__ == "__main__":
    main()
