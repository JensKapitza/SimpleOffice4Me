"""WireGuard parser, fail-closed network policy and stop, without real secrets or networking."""
import base64
import importlib.util
import ipaddress
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

PATH = Path(__file__).resolve().parents[1] / "deploy" / "wireguard" / "tunnel.py"
SPEC = importlib.util.spec_from_file_location("simpleoffice_wireguard_container", PATH)
TUNNEL = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = TUNNEL
SPEC.loader.exec_module(TUNNEL)

KEY = base64.b64encode(b"a" * 32).decode()
PUBLIC = base64.b64encode(b"b" * 32).decode()
PROFILE = f"""[Interface]
Address = 10.77.0.2/32
PrivateKey = {KEY}

[Peer]
PublicKey = {PUBLIC}
AllowedIPs = 10.77.0.0/24
Endpoint = gateway.example:51820
"""


class WireGuardContainerTests(unittest.TestCase):
    def test_build_config_uses_standard_wireguard_values_and_no_profile_in_repr(self):
        profile = TUNNEL.parse_profile(PROFILE)
        self.assertEqual("10.77.0.2/32", str(profile.address))
        self.assertEqual(["10.77.0.0/24"], list(map(str, profile.routes)))
        self.assertNotIn(KEY, repr(profile))
        output = profile.wireguard_config("192.0.2.3")
        self.assertIn(f"PrivateKey = {KEY}", output)
        self.assertIn("Endpoint = 192.0.2.3:51820", output)
        self.assertIn("PersistentKeepalive = 25", output)
        self.assertNotIn("Address", output)

    def test_rejects_non_split_profiles_hooks_and_ambiguous_values(self):
        for value in (
            PROFILE.replace("[Interface]", "[Interface]\nPostUp = blocked"),
            PROFILE.replace("[Interface]", "[Interface]\nDNS = 192.0.2.1"),
            PROFILE.replace("10.77.0.0/24", "0.0.0.0/0"),
            PROFILE.replace("10.77.0.0/24", "127.0.0.0/8"),
            PROFILE.replace("10.77.0.2/32", "::1/128"),
            PROFILE.replace(KEY, "unexpected-secret"),
            PROFILE.replace("gateway.example:51820", "gateway.example:1\nUnknown = value"),
            PROFILE + "[Peer]\n",
        ):
            with self.subTest(value_length=len(value)), self.assertRaises(TUNNEL.SetupError) as raised:
                TUNNEL.parse_profile(value)
            self.assertNotIn(KEY, str(raised.exception))
            self.assertNotIn("unexpected-secret", str(raised.exception))

    def test_only_selected_tcp_ports_reachable_over_tunnel_and_no_forwarding(self):
        ports = TUNNEL.parse_ports("8080, 8443")
        self.assertEqual((8080, 8443), ports)
        rules = TUNNEL.firewall_rules(ports)
        self.assertIn('iifname "wg0" ip protocol tcp tcp dport { 8080, 8443 } accept', rules)
        self.assertIn("hook forward priority filter; policy drop", rules)
        self.assertLess(rules.index('iifname "wg0" drop'), rules.index("ct state established,related accept"))
        self.assertNotIn("udp dport", rules)
        for value in ("", "8080;8443", "0", "65536", "22,22"):
            with self.subTest(value=value), self.assertRaises(TUNNEL.SetupError):
                TUNNEL.parse_ports(value)

    def test_endpoint_may_not_be_routed_back_through_the_tunnel(self):
        profile = TUNNEL.parse_profile(PROFILE)
        with patch.object(TUNNEL.socket, "getaddrinfo", return_value=[(2, 2, 0, "", ("10.77.0.1", 51820))]):
            with self.assertRaises(TUNNEL.SetupError):
                TUNNEL._resolve(profile)

    def test_firewall_first_secret_on_stdin_then_stop_without_restoring_ingress(self):
        calls = []
        completed = threading.Event()
        completed.set()

        def run(*args, data=None):
            calls.append((args, data))

        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "configured"
            with patch.object(TUNNEL, "_check_container"), patch.object(TUNNEL, "_resolve", return_value="192.0.2.3"), \
                 patch.object(TUNNEL, "run", run), patch.object(TUNNEL, "READY", marker):
                TUNNEL.serve(TUNNEL.parse_profile(PROFILE), (8080,), completed)
                self.assertFalse(marker.exists())
        self.assertEqual(("nft", "-f", "-"), calls[0][0])
        self.assertEqual(("wg", "setconf", "wg0", "/dev/stdin"), calls[2][0])
        self.assertIn(KEY, calls[2][1])
        self.assertFalse(any(KEY in " ".join(args) for args, _ in calls))
        self.assertEqual(("ip", "link", "delete", "wg0"), calls[-1][0])
        self.assertFalse(any(args[:2] == ("nft", "delete") for args, _ in calls))

    def test_failed_setup_never_signals_readiness_or_removes_protection(self):
        calls = []

        def run(*args, data=None):
            calls.append(args)
            if args[:2] == ("wg", "setconf"):
                raise TUNNEL.SetupError("WireGuard setup failed")

        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "configured"
            with patch.object(TUNNEL, "_check_container"), \
                 patch.object(TUNNEL, "_resolve", return_value=ipaddress.IPv4Address("192.0.2.3")), \
                 patch.object(TUNNEL, "run", run), patch.object(TUNNEL, "READY", marker):
                with self.assertRaises(TUNNEL.SetupError):
                    TUNNEL.serve(TUNNEL.parse_profile(PROFILE), (8080,), threading.Event())
                self.assertFalse(marker.exists())
        self.assertEqual(("nft", "-f", "-"), calls[0])
        self.assertEqual(("ip", "link", "delete", "wg0"), calls[-1])

    def test_bridge_guard_refuses_other_namespace_layout(self):
        links = [{"ifname": "lo"}, {"ifname": "eth0", "linkinfo": {"info_kind": "veth"}}]
        with patch.object(Path, "exists", return_value=True), patch.object(TUNNEL, "run", return_value=json.dumps(links)):
            TUNNEL._check_container()
        links.append({"ifname": "wg-old"})
        with patch.object(Path, "exists", return_value=True), patch.object(TUNNEL, "run", return_value=json.dumps(links)):
            with self.assertRaises(TUNNEL.SetupError):
                TUNNEL._check_container()
