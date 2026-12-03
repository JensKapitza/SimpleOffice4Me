"""Simulated firmware startup/recovery and actual loopback listener tests."""
import importlib.util
import sys
import socket
import threading
import types
import unittest
from unittest.mock import Mock, patch

from examples.serial.pico_gateway import sensor_link


class EndFirmwareTest(RuntimeError):
    pass


class PicoGatewayStartupTest(unittest.TestCase):
    def boot(self, role="node", *, ready=45000, bind="", stalled=False, modern=True, abort=None, first_error=False, reconnect=False, observation="", lease_ready=0, incomplete_ip="0.0.0.0"):
        clock = 0

        def sleep(seconds):
            nonlocal clock
            clock += int(seconds * 1000)
            if abort and clock >= abort:
                raise EndFirmwareTest("end of test")

        config = types.SimpleNamespace(
            ROLE=role, SENSOR="demo", DEMO_VALUE=20, NODE_ID="test_node",
            SOURCES=(("test_node", "192.168.10.2", 8080),),
            BIND_IP=bind, PORT=8080, ALLOW_FROM_IP="192.168.10.4",
            WIFI_SSID="example", WIFI_PASSWORD="",
        )
        wlan = Mock()
        def transient_failure(operation):
            nonlocal observation
            if observation == operation:
                observation = ""
                raise OSError("private driver detail")

        def isconnected():
            transient_failure("link")
            return ready is not None and clock >= ready and not (reconnect and 5000 <= clock < 14000)

        def ifconfig():
            transient_failure("address")
            if clock < lease_ready:
                return (incomplete_ip, "", "", "")
            return ("192.168.10.9" if reconnect and clock >= 18000 else "192.168.10.3", "", "", "")

        wlan.active.side_effect = lambda _enabled: transient_failure("enable")
        wlan.isconnected.side_effect = isconnected
        wlan.ifconfig.side_effect = ifconfig
        wlan.status.return_value = 1 if stalled else -1
        connects = []
        def connect(_ssid, _password):
            connects.append(clock)
            if first_error and len(connects) == 1:
                raise OSError("private driver detail")

        wlan.connect.side_effect = connect

        def station(iface):
            self.assertEqual(iface, 3)
            transient_failure("open")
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
        handlers = []

        def listen(ip, port, allowed, handler, same_binding=None):
            nonlocal clock
            self.assertEqual((port, allowed), (config.PORT, config.ALLOW_FROM_IP))
            self.assertTrue(callable(handler))
            listener_calls.append((clock, ip))
            if same_binding is not None:
                self.assertTrue(same_binding())
                handlers.append(handler)
                if reconnect and len(listener_calls) < 3:
                    clock = 5000 if len(listener_calls) == 1 else 18000
                    self.assertFalse(same_binding())
                    return
                self.assertEqual(len({id(handler) for handler in handlers}), len(handlers))
                raise EndFirmwareTest("end of startup test")

        with patch.dict(sys.modules, {"node_settings": config, "sensor_link": sensor_link, "network": network}):
            spec.loader.exec_module(firmware)
            with (patch.object(firmware, "time", types.SimpleNamespace(sleep=sleep)),
                  patch.object(firmware, "now_ms", lambda: clock),
                  patch.object(firmware, "elapsed_ms", lambda started: clock - started),
                  patch.object(firmware, "serve", listen),
                  patch.object(firmware, "print", diagnostic, create=True)):
                if abort or not bind:
                    with self.assertRaises(EndFirmwareTest):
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

    def test_associated_without_usable_dhcp_waits_without_starting_listener(self):
        for role, invalid in (("node", "0.0.0.0"), ("gateway", "169.254.1.2"), ("gateway", "203.0.113.1")):
            with self.subTest(role=role, invalid=invalid):
                calls, attempts, wlan, diagnostic = self.boot(
                    role, ready=0, lease_ready=22000, incomplete_ip=invalid,
                )
                self.assertEqual([(22000, "192.168.10.3")], calls)
                self.assertEqual([], attempts)
                wlan.disconnect.assert_not_called()
                self.assertNotIn(invalid, str(diagnostic.mock_calls))

    def test_driver_error_retries_without_printing_driver_details(self):
        calls, attempts, _, diagnostic = self.boot(ready=22000, first_error=True)
        self.assertEqual(calls, [(22000, "192.168.10.3")])
        self.assertEqual(attempts, [0, 20000])
        self.assertNotIn("private driver detail", str(diagnostic.mock_calls))

    def test_transient_wlan_observation_errors_do_not_end_firmware(self):
        for role in ("node", "gateway"):
            for operation, when, attempts in (("link", 20000, []), ("address", 21000, [0])):
                with self.subTest(role=role, operation=operation):
                    calls, actual_attempts, _, diagnostic = self.boot(role, ready=1000, observation=operation)
                    self.assertEqual(calls, [(when, "192.168.10.3")])
                    self.assertEqual(actual_attempts, attempts)
                    self.assertIn("WLAN status unavailable; retrying in 20 s", str(diagnostic.mock_calls))
                    self.assertNotIn("private driver detail", str(diagnostic.mock_calls))

    def test_transient_wlan_setup_errors_are_retried_before_listening(self):
        for role in ("node", "gateway"):
            for operation in ("open", "enable"):
                with self.subTest(role=role, operation=operation):
                    calls, attempts, wlan, diagnostic = self.boot(role, ready=22000, observation=operation)
                    self.assertEqual([(22000, "192.168.10.3")], calls)
                    self.assertEqual([20000], attempts)
                    self.assertEqual(2 if operation == "enable" else 1, wlan.active.call_count)
                    self.assertIn("WLAN adapter unavailable; retrying in 20 s", str(diagnostic.mock_calls))
                    self.assertNotIn("private driver detail", str(diagnostic.mock_calls))

    def test_static_binding_skips_wlan_even_with_no_access_point(self):
        calls, attempts, wlan, _ = self.boot(ready=None, bind="192.168.10.6")
        self.assertEqual(calls, [(0, "192.168.10.6")])
        self.assertEqual(attempts, [])
        wlan.active.assert_not_called()

    def test_both_roles_rebind_after_link_loss_and_changed_address(self):
        for role in ("node", "gateway"):
            with self.subTest(role=role):
                calls, attempts, wlan, _ = self.boot(role, ready=1000, reconnect=True)
                self.assertEqual(calls, [(1000, "192.168.10.3"), (14000, "192.168.10.3"), (20000, "192.168.10.9")])
                self.assertEqual(attempts, [0, 7000])
                wlan.active.assert_called_once_with(True)

    def test_actual_tcp_listener_closes_after_link_loss_while_idle(self):
        server = sensor_link.listen("127.0.0.1", 0)
        address = server.getsockname()
        link_down = threading.Event()
        stopped = threading.Event()
        errors = []

        def run():
            try:
                sensor_link.serve(*address, "127.0.0.1",
                                  sensor_link.sensor_handler("test", lambda: 23),
                                  lambda: not link_down.is_set())
            except Exception as exc:
                errors.append(exc)
            finally:
                stopped.set()

        with patch.object(sensor_link, "listen", return_value=server):
            worker = threading.Thread(target=run, daemon=True)
            worker.start()
            try:
                self.assertEqual(23, sensor_link.read_sensor(address, "test"))
                self.assertFalse(stopped.is_set())
                link_down.set()
                self.assertTrue(stopped.wait(3))
                self.assertEqual([], errors)
                with socket.socket() as client:
                    client.settimeout(0.5)
                    with self.assertRaises(OSError):
                        client.connect(address)
            finally:
                link_down.set()
                worker.join(3)
        sensor_link.listen(*address).close()
