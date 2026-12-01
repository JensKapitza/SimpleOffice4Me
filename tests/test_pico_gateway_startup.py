"""Deterministic cold-boot tests; no MicroPython board or WLAN is used."""
import importlib.util
import sys
import types
import unittest
from unittest.mock import Mock, patch

from examples.serial.pico_gateway import sensor_link


class PicoGatewayStartupTest(unittest.TestCase):
    def boot(self, role="node", *, ready=45000, bind="", stalled=False, modern=True, abort=None, first_error=False):
        clock = 0

        def sleep(seconds):
            nonlocal clock
            clock += int(seconds * 1000)
            if abort and clock >= abort:
                raise InterruptedError("end of test")

        config = types.SimpleNamespace(
            ROLE=role, SENSOR="demo", DEMO_VALUE=20, NODE_ID="test_node",
            SOURCES=(("test_node", "192.168.10.2", 8080),),
            BIND_IP=bind, PORT=8080, ALLOW_FROM_IP="192.168.10.4",
            WIFI_SSID="example", WIFI_PASSWORD="",
        )
        wlan = Mock()
        wlan.isconnected.side_effect = lambda: ready is not None and clock >= ready
        wlan.ifconfig.return_value = ("192.168.10.3", "", "", "")
        wlan.status.return_value = 1 if stalled else -1
        connects = []
        def connect(_ssid, _password):
            connects.append(clock)
            if first_error and len(connects) == 1:
                raise OSError("private driver detail")

        wlan.connect.side_effect = connect

        def station(iface):
            self.assertEqual(iface, 3)
            return wlan

        network = types.SimpleNamespace(WLAN=station, STA_IF=3, STAT_CONNECTING=1)
        if modern:
            station.IF_STA = 3
        spec = importlib.util.spec_from_file_location(
            "_pico_startup", sensor_link.__file__.replace("sensor_link.py", "main.py")
        )
        firmware = importlib.util.module_from_spec(spec)
        listener_calls = []
        diagnostic = Mock()

        def listen(ip, port, allowed, handler):
            self.assertEqual((port, allowed), (config.PORT, config.ALLOW_FROM_IP))
            self.assertTrue(callable(handler))
            listener_calls.append((clock, ip))

        with patch.dict(sys.modules, {"node_settings": config, "sensor_link": sensor_link, "network": network}):
            spec.loader.exec_module(firmware)
            with (patch.object(firmware, "time", types.SimpleNamespace(sleep=sleep)),
                  patch.object(firmware, "now_ms", lambda: clock),
                  patch.object(firmware, "elapsed_ms", lambda started: clock - started),
                  patch.object(firmware, "serve", listen),
                  patch.object(firmware, "print", diagnostic, create=True)):
                if abort:
                    with self.assertRaises(InterruptedError):
                        firmware.main()
                else:
                    firmware.main()
        return listener_calls, connects, wlan, diagnostic

    def test_quick_wlan_connects_without_retry(self):
        calls, attempts, wlan, diagnostic = self.boot(ready=19000, modern=False)
        self.assertEqual(calls, [(19000, "192.168.10.3")])
        self.assertEqual(attempts, [0])
        wlan.disconnect.assert_not_called()
        self.assertEqual(diagnostic.call_count, 1)

    def test_late_wlan_starts_both_roles_without_interrupting_association(self):
        for role in ("node", "gateway"):
            with self.subTest(role=role):
                calls, attempts, wlan, diagnostic = self.boot(role, stalled=True)
                self.assertEqual(calls, [(45000, "192.168.10.3")])
                self.assertEqual(attempts, [0])
                wlan.disconnect.assert_not_called()
                self.assertEqual(diagnostic.call_count, 2)

    def test_failed_attempts_retry_at_bounded_intervals_without_listening(self):
        calls, attempts, _, diagnostic = self.boot(ready=None, abort=65000)
        self.assertEqual(calls, [])
        self.assertEqual(attempts, [0, 20000, 40000, 60000])
        self.assertEqual(diagnostic.call_count, 3)

    def test_stalled_association_eventually_restarts(self):
        calls, attempts, wlan, _ = self.boot(ready=65000, stalled=True)
        self.assertEqual(calls, [(65000, "192.168.10.3")])
        self.assertEqual(attempts, [0, 60000])
        wlan.disconnect.assert_called_once_with()

    def test_driver_error_retries_without_printing_driver_details(self):
        calls, attempts, _, diagnostic = self.boot(ready=22000, first_error=True)
        self.assertEqual(calls, [(22000, "192.168.10.3")])
        self.assertEqual(attempts, [0, 20000])
        self.assertNotIn("private driver detail", str(diagnostic.mock_calls))

    def test_static_binding_skips_wlan_even_with_no_access_point(self):
        calls, attempts, wlan, _ = self.boot(ready=None, bind="192.168.10.6")
        self.assertEqual(calls, [(0, "192.168.10.6")])
        self.assertEqual(attempts, [])
        wlan.active.assert_not_called()
