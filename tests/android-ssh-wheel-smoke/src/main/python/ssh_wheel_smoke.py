"""Loopback-only acceptance of the exact native packages inside the trial APK."""
import ctypes
import hmac
import io
import os
import socket
import sys
import threading
from contextlib import closing

# Match the symbol-loading order of the production Chaquopy bootstrap.
if getattr(sys, "getandroidapilevel", lambda: 0)() >= 24:
    _PYTHON_SYMBOL_LIBRARY = ctypes.CDLL(
        f"libpython{sys.version_info.major}.{sys.version_info.minor}.so",
        mode=ctypes.RTLD_GLOBAL | os.RTLD_NOW,
    )

import bcrypt
import nacl
import paramiko
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

PAYLOAD = b"SimpleOffice Android SFTP fixture\n"


def _fresh_key():
    encoded = Ed25519PrivateKey.generate().private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH,
        serialization.NoEncryption(),
    )
    return paramiko.Ed25519Key(file_obj=io.StringIO(encoded.decode("ascii")))


class _FixtureAccess(paramiko.ServerInterface):
    def __init__(self, client_key):
        self._client_key = client_key

    def get_allowed_auths(self, username):
        return "publickey"

    def check_auth_publickey(self, username, key):
        if username == "ssh-smoke" and hmac.compare_digest(self._client_key.asbytes(), key.asbytes()):
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def check_channel_request(self, kind, chanid):
        if kind == "session":
            return paramiko.OPEN_SUCCEEDED
        return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED


class _FixtureFile(paramiko.SFTPServerInterface):
    def open(self, path, flags, attr):
        if path != "/fixture.txt" or flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT |
                                               os.O_TRUNC | os.O_APPEND):
            return paramiko.SFTP_PERMISSION_DENIED
        handle = paramiko.SFTPHandle(flags)
        handle.readfile = io.BytesIO(PAYLOAD)
        return handle


def _serve(listener, host_key, client_key, result):
    try:
        with closing(listener.accept()[0]) as peer, paramiko.Transport(peer) as connection:
            connection.add_server_key(host_key)
            connection.set_subsystem_handler("sftp", paramiko.SFTPServer, _FixtureFile)
            connection.start_server(server=_FixtureAccess(client_key))
            channel = connection.accept(timeout=8)
            if channel is None:
                raise RuntimeError("fixture SFTP channel did not open")
            connection.join(timeout=8)
            if connection.is_active():
                raise RuntimeError("fixture SSH connection did not close")
    except (OSError, RuntimeError, paramiko.SSHException) as error:
        result.append(error)


def _round_trip():
    host_key, client_key = _fresh_key(), _fresh_key()
    errors = []
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(8)
        port = listener.getsockname()[1]
        server = threading.Thread(target=_serve, args=(listener, host_key, client_key, errors), daemon=True)
        server.start()
        try:
            with paramiko.SSHClient() as client:
                client.get_host_keys().add(f"[127.0.0.1]:{port}", host_key.get_name(), host_key)
                client.set_missing_host_key_policy(paramiko.RejectPolicy())
                client.connect("127.0.0.1", port, username="ssh-smoke", pkey=client_key,
                               allow_agent=False, look_for_keys=False, timeout=7,
                               banner_timeout=7, auth_timeout=7, channel_timeout=7)
                with client.open_sftp() as sftp:
                    sftp.get_channel().settimeout(7)
                    with sftp.open("/fixture.txt", "rb") as stream:
                        if stream.read(len(PAYLOAD) + 1) != PAYLOAD:
                            raise RuntimeError("SFTP fixture bytes did not match")
        finally:
            server.join(timeout=10)
        if errors:
            raise RuntimeError("loopback SSH fixture failed") from errors[0]
        if server.is_alive():
            raise RuntimeError("loopback SSH fixture did not stop")


def verify_dependencies():
    if (bcrypt.__version__, nacl.__version__, paramiko.__version__) != ("5.1.0", "1.6.2", "5.1.0"):
        raise RuntimeError("unexpected SSH dependency versions")
    salt = bcrypt.gensalt(rounds=4)
    if not bcrypt.checkpw(b"ssh-android-fixture", bcrypt.hashpw(b"ssh-android-fixture", salt)):
        raise RuntimeError("bcrypt native fixture failed")
    _round_trip()


def run():
    if getattr(sys, "getandroidapilevel", lambda: 0)() < 24 or sys.maxsize <= 2**32:
        raise RuntimeError("acceptance requires Android arm64 Python")
    verify_dependencies()
    return "pass"
