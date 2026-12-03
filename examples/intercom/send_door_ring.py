"""One standalone ring from a manually enrolled door, with a durable outbox."""
from argparse import ArgumentParser
import hashlib
import hmac
import os
from pathlib import Path
import re
import socket
import sqlite3
import ssl
import sys
import time

from device_event_codec import DeviceOutbox, MAX_FRAME, NEW_OUTBOX, encode_press
from run_station import local_endpoint
from station_config_file import config_args


def fingerprint(pem):
    info = pem.stat()
    if not pem.is_file() or pem.is_symlink() or info.st_size > 32_768:
        raise ValueError("invalid local public certificate")
    with pem.open("r", encoding="ascii") as certificate:
        data = certificate.read(32_769)
    if len(data) > 32_768:
        raise ValueError("invalid local public certificate")
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(data)).hexdigest()


def outbox_path(directory):
    state = Path(directory).absolute()
    if state.is_symlink() or not state.is_dir():
        raise ValueError("use a private directory for this door")
    info = state.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("use a private directory for this door")
    db = state / "door-outbox.sqlite3"
    if db.is_symlink():
        raise ValueError("unexpected outbox link")
    return db


def open_outbox(db, command):
    if command == "init":
        # Explicit first enrollment only. Never reset a missing counter by sending.
        fd = os.open(db, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
    mode = "ro" if command == "status" else "rw"
    return sqlite3.connect(db.as_uri() + "?mode=" + mode, uri=True, timeout=3)


def client_context(args):
    context = ssl.create_default_context(cafile=args.ca)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.verify_flags |= ssl.VERIFY_X509_STRICT
    # The unattended sender cannot prompt for an encrypted private key.
    context.load_cert_chain(certfile=args.cert, keyfile=args.key, password=lambda: b"")
    return context


def exchange(args, frame):
    endpoint = local_endpoint(args.host, args.port)
    context = client_context(args)
    with socket.create_connection(endpoint, timeout=2) as raw:
        with context.wrap_socket(raw, server_hostname=args.server_name) as channel:
            peer = hashlib.sha256(channel.getpeercert(binary_form=True)).hexdigest()
            if not hmac.compare_digest(peer, args.floor_fingerprint):
                raise ValueError("unexpected floor certificate")
            channel.sendall(frame)
            deadline = time.monotonic() + 2
            reply = bytearray()
            while len(reply) < MAX_FRAME and not reply.endswith(b"\n"):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("no complete receipt")
                channel.settimeout(remaining)
                part = channel.recv(1)
                if not part:
                    break
                reply.extend(part)
            return bytes(reply)


def prepare(args, conn):
    if args.command != "status":
        conn.execute("BEGIN IMMEDIATE")
    identity = (fingerprint(Path(args.cert)), args.floor_fingerprint, args.server_name, args.input)
    if args.command == "init":
        conn.execute("CREATE TABLE door (id INTEGER PRIMARY KEY, credential TEXT, floor TEXT, "
                     "server TEXT, button TEXT, payload BLOB)")
        conn.execute("INSERT INTO door VALUES (1, ?, ?, ?, ?, ?)", (*identity, NEW_OUTBOX))
        return None
    row = conn.execute("SELECT credential, floor, server, button, payload FROM door WHERE id=1").fetchone()
    if not row or tuple(row[:4]) != identity:
        raise ValueError("outbox pairing does not match")
    if args.command == "ring":
        def replace(value):
            conn.execute("UPDATE door SET payload=? WHERE id=1", (value,))

        return DeviceOutbox(lambda: row[4], replace).queue(args.input)
    outbox = DeviceOutbox(lambda: row[4], lambda _: None)
    if args.command == "status":
        return outbox.status()
    return outbox.pending()


def acknowledge(conn, frame, reply):
    conn.execute("BEGIN IMMEDIATE")
    current = conn.execute("SELECT payload FROM door WHERE id=1").fetchone()[0]
    if current != frame:
        raise ValueError("pending ring changed")
    def replace(value):
        conn.execute("UPDATE door SET payload=? WHERE id=1", (value,))
    return DeviceOutbox(lambda: current, replace).acknowledge(reply)


def main():
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    actions = ("check-config", "init", "ring", "retry", "status")
    parser.add_argument("command", choices=actions)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True)
    required = ("ca", "cert", "key", "state-dir", "server-name", "floor-fingerprint", "input")
    for name in required:
        parser.add_argument("--" + name, required=True)
    args = config_args(parser, {**dict.fromkeys((*required, "host"), str), "port": int}, actions=actions)
    conn = None
    stage = "local"
    try:
        if not re.fullmatch(r"[a-f0-9]{64}", args.floor_fingerprint):
            raise ValueError("invalid paired floor certificate fingerprint")
        local_endpoint(args.host, args.port)
        encode_press(1, args.input)
        db = outbox_path(args.state_dir)
        if args.command in ("check-config", "init"):
            fingerprint(Path(args.cert))
            client_context(args)
        if args.command == "check-config":
            print("Lokale Dateien und Einstellungen lesbar. Keine Verbindung geprüft, nichts gesendet.")
            return 0
        conn = open_outbox(db, args.command)
        with conn:
            frame = prepare(args, conn)
        if args.command == "init":
            print("Tür-Ausgang eingerichtet; kein Ruf gesendet.")
        elif args.command == "status":
            print({
                "pending": "Ruf wartet auf Bestätigung. Nichts gesendet.",
                "ready": "Bereit. Kein ausstehender Ruf.",
                "exhausted": "Rufzähler ausgeschöpft. Neu koppeln.",
            }[frame])
        elif frame is None:
            print("Kein ausstehender Ruf.")
        else:
            stage = "pending"
            reply = exchange(args, frame)
            with conn:
                acknowledge(conn, frame, reply)
            print("Ruf bestätigt.")
        return 0
    except (OSError, sqlite3.Error, ValueError):
        print(("Ruf nicht bestätigt. Nur denselben Ruf mit retry erneut zustellen."
               if stage == "pending" else "Aktion nicht ausgeführt. Lokalen Ausgang und Kopplung prüfen."),
              file=sys.stderr)
        return 1
    finally:
        if conn is not None:
            conn.close()


if __name__ == "__main__":
    sys.exit(main())
