"""Opt-in WireGuard sidecar for a dedicated container network namespace."""

import base64
import binascii
import configparser
import ipaddress
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path

PROFILE = Path("/run/profile/wg.conf")
READY = Path("/run/vpn-status/configured")
LINK = "wg0"
TABLE = "simpleoffice_vpn"


class SetupError(ValueError):
    """Only raise errors safe to display without disclosing the profile."""


@dataclass(frozen=True, repr=False)
class Profile:
    address: ipaddress.IPv4Interface
    routes: tuple
    private_key: str
    public_key: str
    preshared_key: str
    hostname: str
    endpoint_port: int
    keepalive: int

    def wireguard_config(self, remote_ip):
        pre = f"PresharedKey = {self.preshared_key}\n" if self.preshared_key else ""
        return (
            f"[Interface]\nPrivateKey = {self.private_key}\n"
            f"[Peer]\nPublicKey = {self.public_key}\n{pre}"
            f"Endpoint = {remote_ip}:{self.endpoint_port}\n"
            f"AllowedIPs = {', '.join(map(str, self.routes))}\n"
            f"PersistentKeepalive = {self.keepalive}\n"
        )


def _key(value):
    try:
        if len(base64.b64decode(value, validate=True)) == 32:
            return value
    except (ValueError, binascii.Error):
        pass
    raise SetupError("A WireGuard key does not have the expected format")


def _number(value, minimum, maximum, error):
    if re.fullmatch(r"[0-9]{1,5}", value):
        number = int(value)
        if minimum <= number <= maximum:
            return number
    raise SetupError(error)


def parse_profile(source):
    cfg = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=("#",))
    try:
        cfg.read_string(source)
    except configparser.Error:
        raise SetupError("Expected one WireGuard Interface and one Peer") from None
    if cfg.defaults() or set(cfg.sections()) != {"Interface", "Peer"}:
        raise SetupError("Expected one WireGuard Interface and one Peer")
    interface, peer = cfg["Interface"], cfg["Peer"]
    if set(interface) - {"address", "privatekey"}:
        raise SetupError("Unsupported interface field (including DNS, hooks or SaveConfig)")
    if set(peer) - {"publickey", "presharedkey", "allowedips", "endpoint", "persistentkeepalive"}:
        raise SetupError("Unsupported WireGuard peer field")
    try:
        address = ipaddress.IPv4Interface(interface.get("address", ""))
        if "/" not in interface.get("address", "") or address.ip.is_unspecified or address.ip.is_loopback:
            raise ValueError
        routes = tuple(ipaddress.IPv4Network(route.strip()) for route in peer.get("allowedips", "").split(","))
        if len(routes) > 32 or len(set(routes)) != len(routes) or any(
            not route.prefixlen or route.overlaps(ipaddress.IPv4Network("127.0.0.0/8")) for route in routes
        ):
            raise ValueError
    except ValueError:
        raise SetupError("Expected an IPv4 tunnel address and explicit IPv4 split-tunnel routes") from None
    host, _, port = peer.get("endpoint", "").rpartition(":")
    if len(host) > 253 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", host):
        raise SetupError("Expected a hostname or IPv4 endpoint and a port")
    return Profile(
        address, routes, _key(interface.get("privatekey", "")), _key(peer.get("publickey", "")),
        _key(peer["presharedkey"]) if "presharedkey" in peer else "", host,
        _number(port, 1, 65535, "Invalid WireGuard endpoint port"),
        _number(peer.get("persistentkeepalive", "25"), 0, 65535, "Invalid keepalive"),
    )


def parse_ports(value):
    ports = tuple(_number(port.strip(), 1, 65535, "Select explicit TCP service ports")
                  for port in value.split(","))
    if len(ports) > 16 or len(ports) != len(set(ports)):
        raise SetupError("Select between one and sixteen distinct TCP service ports")
    return ports


def firewall_rules(ports):
    selected = ", ".join(map(str, ports))
    return f"""create table inet {TABLE}
add chain inet {TABLE} input {{ type filter hook input priority filter; policy drop; }}
add rule inet {TABLE} input iifname "lo" accept
add rule inet {TABLE} input ct state invalid drop
add rule inet {TABLE} input iifname "{LINK}" ip protocol tcp tcp dport {{ {selected} }} accept
add rule inet {TABLE} input iifname "{LINK}" drop
add rule inet {TABLE} input ct state established,related accept
add chain inet {TABLE} forward {{ type filter hook forward priority filter; policy drop; }}
"""


def run(*args, data=None):
    try:
        result = subprocess.run(args, input=data, capture_output=True, text=True, timeout=15, check=False)
    except (OSError, subprocess.SubprocessError):
        raise SetupError(f"Could not run {args[0]} in the dedicated VPN container") from None
    if result.returncode:
        # A diagnostic from wg can contain the input configuration. Do not echo it.
        raise SetupError(f"{args[0]} could not configure the dedicated VPN container")
    return result.stdout


def _check_container():
    if not any(Path(path).exists() for path in ("/.dockerenv", "/run/.containerenv")):
        raise SetupError("This launcher is only for the dedicated VPN container")
    links = json.loads(run("ip", "-d", "-j", "link", "show"))
    if {item.get("ifname") for item in links} != {"lo", "eth0"} or not any(
        item.get("ifname") == "eth0" and item.get("linkinfo", {}).get("info_kind") == "veth"
        for item in links
    ):
        raise SetupError("Expected a dedicated container bridge, not host networking")


def _resolve(profile):
    try:
        answer = socket.getaddrinfo(profile.hostname, profile.endpoint_port, socket.AF_INET, socket.SOCK_DGRAM)
        endpoint = ipaddress.IPv4Address(answer[0][4][0])
    except (OSError, IndexError, ValueError):
        raise SetupError("WireGuard endpoint could not be resolved") from None
    if endpoint.is_unspecified or endpoint.is_loopback or any(endpoint in net for net in profile.routes):
        raise SetupError("Endpoint must remain reachable outside the configured tunnel routes")
    return endpoint


def serve(profile, ports, stop):
    _check_container()
    endpoint = _resolve(profile)
    # Install input and forwarding rules atomically, before any tunnel or app is reachable.
    run("nft", "-f", "-", data=firewall_rules(ports))
    added = False
    try:
        run("ip", "link", "add", LINK, "type", "wireguard")
        added = True
        run("wg", "setconf", LINK, "/dev/stdin", data=profile.wireguard_config(endpoint))
        run("ip", "-4", "address", "add", str(profile.address), "dev", LINK, "noprefixroute")
        run("ip", "link", "set", "dev", LINK, "mtu", "1380", "up")
        for route in profile.routes:
            run("ip", "-4", "route", "add", str(route), "dev", LINK)
        if not stop.is_set():
            READY.touch(mode=0o600, exist_ok=False)
            print("WireGuard interface configured. Peer handshake not verified.", flush=True)
            stop.wait()
    finally:
        READY.unlink(missing_ok=True)
        if added:
            run("ip", "link", "delete", LINK)
        # Keep the deny rules until Compose destroys the shared network namespace.


def main():
    if sys.argv[1:] == ["--health"]:
        if not READY.is_file():
            return 1
        try:
            data = json.loads(run("ip", "-j", "link", "show", "dev", LINK))
        except (SetupError, ValueError):
            return 1
        return 0 if len(data) == 1 and "UP" in data[0].get("flags", []) else 1
    if sys.argv[1:]:
        return 64
    stop = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda _s, _f: stop.set())
    try:
        try:
            with PROFILE.open("rb") as stream:
                raw = stream.read(65537)
        except OSError:
            raise SetupError("The mounted profile is unreadable by container root") from None
        if len(raw) > 65536:
            raise SetupError("The WireGuard profile is too large")
        serve(parse_profile(raw.decode("utf-8-sig")), parse_ports(os.getenv("VPN_TCP_PORTS", "")), stop)
    except SetupError as exc:
        print(str(exc), file=sys.stderr)
        return 78
    except (OSError, ValueError):
        print("The dedicated WireGuard container could not be initialized", file=sys.stderr)
        return 78
    return 0


if __name__ == "__main__":
    sys.exit(main())
