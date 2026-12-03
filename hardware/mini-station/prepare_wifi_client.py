"""Prepare one private WPA2 client profile without joining or scanning a network."""
from argparse import ArgumentParser
from getpass import GetPassWarning, getpass
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import warnings


def render(ssid, passphrase):
    name = ssid.encode("utf-8")
    if not 1 <= len(name) <= 32 or not ssid.isprintable():
        raise ValueError("SSID muss 1 bis 32 UTF-8-Bytes und nur druckbare Zeichen enthalten.")
    if not 8 <= len(passphrase) <= 63 or any(not 32 <= ord(ch) <= 126 for ch in passphrase):
        raise ValueError("Der WPA2-Schlüssel muss 8 bis 63 druckbare ASCII-Zeichen enthalten.")
    # WPA2-Personal derives a 256-bit PSK with PBKDF2-HMAC-SHA1 (4096 rounds).
    psk = hashlib.pbkdf2_hmac("sha1", passphrase.encode("ascii"), name, 4096, dklen=32).hex()
    return f"network={{\n    ssid={name.hex()}\n    proto=RSN\n    key_mgmt=WPA-PSK\n    psk={psk}\n}}\n"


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
    args = parser.parse_args()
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
        write_new(args.output, render(ssid, key))
    except ValueError as error:
        parser.exit(2, f"{error}\n")
    except (OSError, EOFError, KeyboardInterrupt, GetPassWarning):
        parser.exit(2, "Kein WLAN-Profil erstellt. Terminal und neues Dateiziel prüfen.\n")
    print("Privates WPA2-Profil vorbereitet. Keine Verbindung gestartet.")


if __name__ == "__main__":
    main()
