"""Android listener lifecycle; protocol, accounts and folder ACLs are shared."""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import socket
import threading
from pathlib import Path

from tools import sftp_setup

MAX_BYTES = 16 * 1024 * 1024
MAX_CLIENTS = 4
MAX_OPEN_HANDLES = 4
MAX_BUFFERED_BYTES = 16 * 1024 * 1024
_LOCK = threading.RLock()
_foreground_owner = ""
_instance = None


def fingerprint(key):
    return "SHA256:" + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode("ascii").rstrip("=")


class _Listener:
    def __init__(self, listener, host_key, app, config):
        self.socket = listener
        self.host_key = host_key
        self.app = app
        self.config = config
        self.lock = threading.Lock()
        self.closed = False
        self.clients = set()

    def run(self):
        try:
            while True:
                connection, _ = self.socket.accept()
                with self.lock:
                    if self.closed or len(self.clients) >= self.config["max_clients"]:
                        connection.close()
                        continue
                    self.clients.add(connection)
                    threading.Thread(target=self.serve, args=(connection,), daemon=True).start()
        except OSError as exc:
            with self.lock:
                if not self.closed:
                    self.app.logger.warning("Embedded SFTP listener stopped (%s)", type(exc).__name__)
        finally:
            self.close()

    def serve(self, connection):
        from .sftp_server import _require_paramiko, _serve_client
        with connection:
            try:
                connection.settimeout(30)
                _serve_client(connection, self.host_key, self.app, key_only=True,
                          max_bytes=self.config["max_bytes"],
                          max_open_handles=self.config["max_open_handles"],
                          max_buffer_bytes=self.config["max_buffer_bytes"])
            except (OSError, EOFError, _require_paramiko().SSHException) as exc:
                self.app.logger.info("Embedded SFTP connection closed (%s)", type(exc).__name__)
            finally:
                with self.lock:
                    self.clients.discard(connection)

    def close(self):
        with self.lock:
            self.closed = True
            for connection in (self.socket, *self.clients):
                try:
                    connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass  # An idle listener or an already closed client cannot shut down.
                connection.close()


def set_foreground(owner, active):
    global _foreground_owner
    with _LOCK:
        if active:
            _foreground_owner = owner
        elif _foreground_owner == owner:
            _foreground_owner = ""
            stop()


def restrict(config):
    address = ipaddress.ip_address(config["bind"])
    local_networks = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "fc00::/7")
    if not address.is_loopback and not any(address in ipaddress.ip_network(net) for net in local_networks):
        raise ValueError("Für Android Loopback oder eine konkrete private Geräte-IP wählen.")
    if config["port"] < 1024 or config["mode"] != "integrated":
        raise ValueError("Android: Integriertes SFTP und Port 1024–65535 wählen.")
    return {**config, "autostart": False, "rsync_enabled": False, "password_auth_enabled": False,
            "max_bytes": min(config["max_bytes"], MAX_BYTES), "max_clients": min(config["max_clients"], MAX_CLIENTS),
            "max_open_handles": MAX_OPEN_HANDLES, "max_buffer_bytes": MAX_BUFFERED_BYTES}


def start(config, app):
    from .sftp_server import _create_listener, _require_paramiko
    global _instance
    with _LOCK:
        if not _foreground_owner:
            raise RuntimeError("Zum Starten SimpleOffice auf dem Telefon öffnen.")
        if _instance and not _instance.closed:
            return
        config = restrict(config)
        key_path = Path(app.instance_path) / "android-sftp-host-key"
        sftp_setup.initialize(key_path)
        key = _require_paramiko().PKey.from_path(str(key_path))
        listener = _create_listener(config["bind"], config["port"], config["max_clients"])
        _instance = _Listener(listener, key, app, config)
        try:
            threading.Thread(target=_instance.run, name="android-sftp", daemon=True).start()
        except RuntimeError:
            stop()
            raise


def connection_status():
    """Describe the live socket, not a saved draft that may never have bound."""
    with _LOCK:
        instance = _instance
        if instance is None:
            return None
        with instance.lock:
            if instance.closed:
                return None
            try:
                host, port, *_ = instance.socket.getsockname()
            except OSError:
                return None
            address = ipaddress.ip_address(host)
            display_host = f"[{address}]" if address.version == 6 else str(address)
            return {"uri": f"sftp://{display_host}:{port}", "loopback": address.is_loopback,
                    "fingerprint": fingerprint(instance.host_key)}


def status():
    details = connection_status()
    return (True, details["fingerprint"]) if details else (False, "")


def stop():
    global _instance
    with _LOCK:
        if _instance is not None:
            _instance.close()
            _instance = None
