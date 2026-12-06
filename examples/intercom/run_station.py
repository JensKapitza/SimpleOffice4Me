"""Start one standalone floor receiver for a manually enrolled door."""
from argparse import ArgumentParser
from contextlib import contextmanager
from errno import EADDRNOTAVAIL
from ipaddress import IPv4Address, IPv4Network
import os
from pathlib import Path
import re
import signal
import socket
import sqlite3
import ssl
import sys
from threading import Event, Thread
import time

from alsa_chime import AlsaChime
from device_event_codec import encode_press
from floor_access import ButtonBinding, Scope
from floor_display_pipe import private_display_pipe
from ring_ledger import RingLedger
from station_config_file import config_args
from station_receiver import StationReceiver, valid_fingerprint
from standalone_chime import StandaloneChime

_LOCAL = tuple(IPv4Network(value) for value in ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def local_endpoint(address, port):
    ip = IPv4Address(address)
    if not any(ip in network and ip not in (network.network_address, network.broadcast_address) for network in _LOCAL):
        raise ValueError("use a specific loopback or private IPv4 address")
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("invalid listener port")
    return str(ip), port


def open_listener(address, port):
    endpoint = local_endpoint(address, port)
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        # Debian may retain an already closed intercom TCP connection in TIME_WAIT.
        # Reclaim that local port after restart without sharing an active listener.
        # Do not use SO_REUSEPORT, or Windows' different SO_REUSEADDR semantics.
        if sys.platform.startswith("linux"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(endpoint)
        listener.listen(4)
    except OSError:
        listener.close()
        raise
    return listener


def wait_for_listener(address, port, stopped):
    """Wait for the configured address only, without changing the bind scope."""
    announced = False
    while not stopped.is_set():
        try:
            return open_listener(address, port)
        except OSError as error:
            if error.errno != EADDRNOTAVAIL:
                raise
            if not announced:
                print("Station wartet auf die konfigurierte lokale IP-Adresse.", file=sys.stderr, flush=True)
                announced = True
            stopped.wait(5)
    return None


def server_context(ca, cert, key):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.verify_flags |= ssl.VERIFY_X509_STRICT
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_verify_locations(cafile=ca)
    context.load_cert_chain(certfile=cert, keyfile=key)
    return context


def report_certificate_time(error):
    # OpenSSL verify codes for not-yet-valid and expired peer certificates.
    # Do not log raw exceptions, peer identities or certificate contents.
    code = getattr(error, "verify_code", None)
    if code == 9:
        message = "TLS-Zertifikat noch nicht gültig. Uhrzeit beider Stationen prüfen."
    elif code == 10:
        message = "TLS-Zertifikat abgelaufen. Uhrzeit prüfen und bei korrekter Uhrzeit neu koppeln."
    else:
        return False
    print(message, file=sys.stderr, flush=True)
    return True


def serve(listener, context, receiver, stopped):
    """Serve sequentially with bounded handshake/frame deadlines and no open worker queue."""
    listener.settimeout(0.25)
    next_time_report = 0.0
    while not stopped():
        try:
            connection, _ = listener.accept()
        except TimeoutError:
            continue
        with connection:
            connection.settimeout(2)
            try:
                with context.wrap_socket(connection, server_side=True) as channel:
                    receiver.exchange(channel, int(time.time()))
            except sqlite3.Error:
                print("Ruf konnte nicht dauerhaft gespeichert werden.", file=sys.stderr)
            except ssl.SSLCertVerificationError as error:
                # A peer can cause handshake failures. Limit even the fixed local hint.
                now = time.monotonic()
                if now >= next_time_report and report_certificate_time(error):
                    next_time_report = now + 60
            except OSError:
                # Rejected or interrupted network connections never receive a positive acknowledgement.
                continue


def report_audio(available):
    message = (
        "Klingelton: lokale Ausgabe wieder verfügbar."
        if available else "Klingelton: lokale Ausgabe nicht verfügbar. ALSA-Gerät prüfen."
    )
    print(message, file=sys.stderr, flush=True)


@contextmanager
def optional_snapshot_receiver(address, port, context, ledger, binding, door_pin):
    """The media socket cannot delay or disable the already bound ring socket."""
    if port is None:
        yield None
        return
    from ring_snapshot import RingSnapshotReceiver

    try:
        # Keep the optional decoder out of the default ring-only install.
        from PIL import Image
        if not hasattr(Image, "open"):
            raise ImportError("missing image decoder")
        listener = open_listener(address, port)
    except (ImportError, OSError):
        print("Standbildempfang nicht verfügbar. Klingel bleibt aktiv.", file=sys.stderr, flush=True)
        yield None
        return
    receiver = RingSnapshotReceiver(ledger, binding, door_pin)
    stopped = Event()
    def receive():
        try:
            serve(listener, context, receiver, stopped.is_set)
        except OSError:
            if not stopped.is_set():
                print("Standbildempfang beendet. Klingel bleibt aktiv.", file=sys.stderr, flush=True)
    with listener:
        worker = Thread(target=receive, name="floor-still", daemon=True)
        worker.start()
        try:
            yield receiver
        finally:
            stopped.set()
            worker.join(timeout=5)
            receiver.clear()


def _display_fd():
    value = os.environ.pop("SIMPLEOFFICE_INTERCOM_DISPLAY_FD", "")
    return int(value) if re.fullmatch(r"[1-9][0-9]{0,5}", value) and int(value) > 2 else None


def main():
    display_fd = _display_fd()
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--snapshot-port", type=int, help="optionaler separater Bildport")
    required = ("ca", "cert", "key", "state-dir", "installation", "floor", "door", "door-fingerprint", "input")
    for name in required:
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--pcm")
    parser.add_argument("--wav")
    parser.add_argument("--without-audio", action="store_true", help="network diagnostic only")
    parser.add_argument("--check-config", action="store_true", help="check local files without starting the station")
    args = config_args(parser, {**dict.fromkeys((*required, "bind", "pcm", "wav"), str),
                                "port": int, "snapshot-port": int, "without-audio": bool}, flags=("--check-config",))
    if (args.without_audio and (args.pcm or args.wav)) or (not args.without_audio and not (args.pcm and args.wav)):
        parser.error("choose --pcm and --wav, or explicitly select --without-audio")
    state = Path(args.state_dir).absolute()
    scope = Scope(args.installation, args.floor)
    binding = ButtonBinding(args.door, scope, (), "", 1, local_input=args.input)
    try:
        if state.is_symlink() or not state.is_dir():
            raise ValueError("use a private directory for this floor")
        owner = state.stat()
        if owner.st_uid != os.getuid() or owner.st_mode & 0o077:
            raise ValueError("use a private directory for this floor")
        if (state / "ring-ledger.sqlite3").is_symlink():
            raise ValueError("unexpected ledger link")
        if any(not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", value)
               for value in (args.installation, args.floor, args.door)):
            raise ValueError("invalid door configuration")
        if not valid_fingerprint(args.door_fingerprint):
            raise ValueError("invalid station pairing")
        local_endpoint(args.bind, args.port)
        if args.snapshot_port is not None:
            local_endpoint(args.bind, args.snapshot_port)
            if args.snapshot_port == args.port:
                raise ValueError("ring and snapshot ports must be different")
        encode_press(1, args.input)  # Same input constraints as the wire codec.
        context = server_context(args.ca, args.cert, args.key)
        audio = None if args.without_audio else AlsaChime(args.pcm, args.wav, report=report_audio)
        if args.check_config:
            print("Lokale Dateien und Einstellungen lesbar. Netzwerk und Ton nicht geprüft.")
            return 0
        stopped = Event()
        signal.signal(signal.SIGTERM, lambda *_: stopped.set())
        listener = wait_for_listener(args.bind, args.port, stopped)
        if listener is None:
            return 0
        with listener:
            if stopped.is_set():
                return 0
            ledger = RingLedger(state / "ring-ledger.sqlite3")
            chime = StandaloneChime(ledger, audio)
            try:
                receiver = StationReceiver(scope, [(args.door_fingerprint, binding)], chime)
                print("Station bereit.", flush=True)
                with optional_snapshot_receiver(
                    args.bind, args.snapshot_port, context, ledger, binding, args.door_fingerprint,
                ) as images, private_display_pipe(display_fd, images, scope):
                    serve(listener, context, receiver, stopped.is_set)
            finally:
                chime.close()
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, sqlite3.Error):
        print("Station nicht gestartet oder beendet. Lokale Adresse, Zertifikate und Einstellungen prüfen.",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
