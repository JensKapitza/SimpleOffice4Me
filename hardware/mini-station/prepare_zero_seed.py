"""Prepare a private NoCloud seed for one deliberately enabled SSH test login."""
from argparse import ArgumentParser
import base64
import binascii
import json
import os
from pathlib import Path
import re
import secrets
import stat

USER = re.compile(r"so4me-[a-z][a-z0-9-]{0,24}")
# Restrict this bootstrap path to one ordinary Ed25519 public key (not a
# private key, certificate, authorized_keys option or executable input).
ED25519_HEADER = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20"


def read_public_key(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        metadata = os.fstat(source.fileno())
        if not stat.S_ISREG(metadata.st_mode) or not 1 <= metadata.st_size <= 4096:
            raise ValueError("use one public Ed25519 key file")
        data = source.read(4097)
    line = data.decode("ascii").removesuffix("\n").removesuffix("\r")
    parts = line.split(maxsplit=2)
    if len(data) > 4096 or "\n" in line or "\r" in line or len(parts) < 2 or parts[0] != "ssh-ed25519":
        raise ValueError("use one public Ed25519 key file")
    try:
        wire = base64.b64decode(parts[1], validate=True)
    except binascii.Error as exc:
        raise ValueError("invalid Ed25519 public key") from exc
    if not wire.startswith(ED25519_HEADER) or len(wire) != len(ED25519_HEADER) + 32:
        raise ValueError("invalid Ed25519 public key")
    return "ssh-ed25519 " + base64.b64encode(wire).decode("ascii")


def render(user, key):
    if not USER.fullmatch(user):
        raise ValueError("choose a dedicated username beginning with so4me-")
    return {
        "disable_root": True,
        "ssh_pwauth": False,
        "ssh_quiet_keygen": True,
        "no_ssh_fingerprints": True,
        "users": [{"name": user, "shell": "/bin/bash", "lock_passwd": True,
                   "ssh_authorized_keys": [key], "sudo": ["ALL=(ALL) NOPASSWD:ALL"]}],
        "write_files": [{
            "path": "/etc/ssh/sshd_config.d/01-simpleoffice-first-login.conf",
            "owner": "root:root", "permissions": "0600",
            "content": (f"AllowUsers {user}\nAuthenticationMethods publickey\n"
                        "PermitRootLogin no\nPasswordAuthentication no\nKbdInteractiveAuthentication no\n"
                        "DisableForwarding yes\nPermitTunnel no\n"),
        }],
        # Leave ssh.socket and Cockpit masked. Explicitly activate only the
        # service chosen by the local operator who generated the seed.
        "runcmd": [["systemctl", "unmask", "ssh.service"],
                   ["systemctl", "enable", "--now", "ssh.service"]],
    }


def prepare(destination, username, public_key, *, enable_ssh, profile="zero"):
    hostnames = {"zero": "simpleoffice-zero", "amd64": "simpleoffice-x64"}
    if profile not in hostnames:
        raise ValueError("unsupported seed profile")
    hostname = hostnames[profile]
    if not enable_ssh:
        raise ValueError("explicit SSH opt-in is required")
    config = render(username, read_public_key(public_key))
    if profile == "amd64":
        config["runcmd"].insert(0, ["systemctl", "mask", "--now", "ssh.socket"])
    destination.mkdir(mode=0o700)
    try:
        payload = {
            "user-data": "#cloud-config\n" + json.dumps(config, ensure_ascii=True) + "\n",
            "meta-data": json.dumps({"instance-id": hostname + "-" + secrets.token_hex(16),
                                    "local-hostname": hostname}) + "\n",
        }
        for name, contents in payload.items():
            fd = os.open(destination / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w", encoding="ascii") as output:
                output.write(contents)
    except OSError:
        for name in payload:
            (destination / name).unlink(missing_ok=True)
        destination.rmdir()
        raise


def main():
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("output", type=Path)
    parser.add_argument("--public-key", type=Path, required=True)
    parser.add_argument("--user", required=True)
    parser.add_argument("--enable-ssh", action="store_true")
    parser.add_argument("--profile", choices=("zero", "amd64"), default="zero")
    args = parser.parse_args()
    try:
        prepare(args.output, args.user, args.public_key, enable_ssh=args.enable_ssh, profile=args.profile)
    except (OSError, ValueError):
        parser.exit(2, "Seed nicht erstellt: neue Ausgabe, Ed25519-Public-Key, Nutzername und --enable-ssh prüfen.\n")
    print("Privater Einrichtungsordner vorbereitet. Kein Netzwerk verbunden, kein Gerät verändert.")


if __name__ == "__main__":
    main()
