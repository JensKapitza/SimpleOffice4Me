"""Prepare one private WPA2 client profile without joining or scanning a network."""
from argparse import ArgumentParser
from getpass import GetPassWarning, getpass
import hashlib
import os
from pathlib import Path
import re
import sys
import tempfile
import uuid
import warnings


def _wpa2_credential(ssid, passphrase):
    name = ssid.encode("utf-8")
    if not 1 <= len(name) <= 32 or not ssid.isprintable():
        raise ValueError("SSID muss 1 bis 32 UTF-8-Bytes und nur druckbare Zeichen enthalten.")
    if not 8 <= len(passphrase) <= 63 or any(not 32 <= ord(ch) <= 126 for ch in passphrase):
        raise ValueError("Der WPA2-Schlüssel muss 8 bis 63 druckbare ASCII-Zeichen enthalten.")
    # WPA2-Personal derives a 256-bit PSK with PBKDF2-HMAC-SHA1 (4096 rounds).
    psk = hashlib.pbkdf2_hmac("sha1", passphrase.encode("ascii"), name, 4096, dklen=32).hex()
    return name, psk


def render(ssid, passphrase):
    name, psk = _wpa2_credential(ssid, passphrase)
    return f"network={{\n    ssid={name.hex()}\n    proto=RSN\n    key_mgmt=WPA-PSK\n    psk={psk}\n}}\n"


def render_networkmanager(ssid, passphrase):
    """Build a private keyfile for a DHCP-only test on the local subnet."""
    name, psk = _wpa2_credential(ssid, passphrase)
    # The explicit byte-list syntax preserves spaces, UTF-8 and keyfile punctuation.
    byte_list = "".join(f"{byte};" for byte in name)
    return (
        "[connection]\nid=SimpleOffice Wi-Fi test\n"
        f"uuid={uuid.uuid4()}\ntype=wifi\nautoconnect=true\n\n"
        f"[wifi]\nmode=infrastructure\nssid={byte_list}\n\n"
        f"[wifi-security]\nkey-mgmt=wpa-psk\nproto=rsn;\nwps-method=1\npsk={psk}\n\n"
        "[ipv4]\nmethod=auto\nnever-default=true\nignore-auto-dns=true\n"
        "ignore-auto-routes=true\ndhcp-send-hostname=false\n\n"
        "[ipv6]\nmethod=disabled\n"
    )


def dhcp_network(interface):
    """Match one exact WLAN interface and don't accept a default route or DNS."""
    if not re.fullmatch(r"wl[a-zA-Z0-9_]{1,13}", interface):
        raise ValueError("Einen konkreten WLAN-Interfacenamen wie wlan0 wählen.")
    return (
        f"[Match]\nName={interface}\nType=wlan\n\n"
        "[Network]\nDHCP=ipv4\nIPv6AcceptRA=no\n\n"
        "[DHCPv4]\nUseDNS=no\nUseRoutes=no\nUseGateway=no\nUseNTP=no\n"
        "UseHostname=no\nSendHostname=no\n"
    )


def write_new(path, contents):
    # Publish atomically without overwriting an existing file or following a final symlink.
    with tempfile.NamedTemporaryFile(mode="w", encoding="ascii", dir=path.parent, delete=False) as handle:
        scratch = Path(handle.name)
        try:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(contents)
            handle.flush()
            os.fsync(handle.fileno())
            os.link(scratch, path)
        finally:
            scratch.unlink()


def main():
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("output", type=Path, help="noch nicht vorhandene private Datei")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dhcp-interface", metavar="WLAN", help="nur separate lokale DHCP-Konfiguration vorbereiten")
    mode.add_argument("--network-manager", action="store_true", help="privates NetworkManager-Profil für die Testkopie")
    args = parser.parse_args()
    if args.network_manager and args.output.suffix != ".nmconnection":
        parser.exit(2, "NetworkManager-Zieldatei muss auf .nmconnection enden.\n")
    if args.dhcp_interface is not None:
        try:
            write_new(args.output, dhcp_network(args.dhcp_interface))
        except (ValueError, OSError):
            parser.exit(2, "DHCP-Datei nicht erstellt. WLAN-Interfacename und neues Dateiziel prüfen.\n")
        print("Lokale DHCP-Datei vorbereitet. Keine Verbindung gestartet.")
        return
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        parser.exit(2, "WLAN-Profil nur an einem lokalen Terminal vorbereiten.\n")
    try:
        ssid = input("Name des Test-WLANs: ")
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            key = getpass("WPA2-Passphrase (versteckt): ")
            confirm = getpass("Passphrase wiederholen: ")
        if key != confirm:
            raise ValueError("Die Passphrasen stimmen nicht überein.")
        renderer = render_networkmanager if args.network_manager else render
        write_new(args.output, renderer(ssid, key))
    except ValueError as error:
        parser.exit(2, f"{error}\n")
    except (OSError, EOFError, KeyboardInterrupt, GetPassWarning):
        parser.exit(2, "Kein WLAN-Profil erstellt. Terminal und neues Dateiziel prüfen.\n")
    print("Privates WPA2-Profil vorbereitet. Keine Verbindung gestartet.")


if __name__ == "__main__":
    main()
