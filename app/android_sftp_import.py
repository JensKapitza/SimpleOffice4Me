"""Read-only, pinned SFTP import for installations without a system rsync."""
from __future__ import annotations

import base64
import hmac
import posixpath
import re
import stat
import threading
import time
from pathlib import Path

from tools import sftp_setup

from .android_sftp_server import fingerprint

MAX_ENTRIES = 256
MAX_BYTES = 64 * 1024 * 1024
MAX_DEPTH = 8
MAX_DURATION = 90
IMPORT_LOCK = threading.Lock()
_KEY_LOCK = threading.Lock()


def source_options(port, host_fingerprint):
    if not re.fullmatch(r"[0-9]{1,5}", str(port)):
        raise ValueError("SFTP-Port prüfen.")
    port = int(port)
    if not 1 <= port <= 65535:
        raise ValueError("SFTP-Port prüfen.")
    pin = str(host_fingerprint).strip()
    if not re.fullmatch(r"SHA256:[A-Za-z0-9+/]{43}", pin):
        raise ValueError("Den SHA256-Fingerabdruck des Zielservers eintragen.")
    decoded = base64.b64decode(pin[7:] + "=", validate=True)
    if base64.b64encode(decoded).decode("ascii").rstrip("=") != pin[7:]:
        raise ValueError("Den SHA256-Fingerabdruck des Zielservers prüfen.")
    return {"port": port, "host_fingerprint": pin}


def _key(root):
    path = Path(root) / "android-sftp-client-key"
    # The key file is created exclusively, but its contents are not atomic.
    # Serialize both creation and loading in the Android app process.
    with _KEY_LOCK:
        sftp_setup.initialize(path)
        return sftp_setup.dependency().PKey.from_path(str(path))


def public_key(root):
    key = _key(root)
    return f"{key.get_name()} {key.get_base64()}"


def _copy_tree(sftp, remote, destination):
    remaining = MAX_BYTES
    seen = 0
    deadline = time.monotonic() + MAX_DURATION
    channel = sftp.get_channel()

    def check_time():
        available = deadline - time.monotonic()
        if available <= 0:
            raise TimeoutError("SFTP-Import dauerte zu lange.")
        channel.settimeout(min(8, available))

    def visit(folder, target, depth):
        nonlocal remaining, seen
        if depth > MAX_DEPTH:
            raise ValueError("SFTP-Quelle liegt zu tief verschachtelt.")
        check_time()
        for item in sftp.listdir_iter(folder, read_aheads=1):
            check_time()
            seen += 1
            if seen > MAX_ENTRIES:
                raise ValueError("Zu viele Einträge in der SFTP-Quelle.")
            name = item.filename
            if name.startswith("."):
                continue  # Do not import hidden/control files.
            if (not name or any(c in name for c in "/\\:") or any(ord(c) < 32 or ord(c) == 127 for c in name)
                    or len(name.encode("utf-8")) > 240):
                raise ValueError("Ungültiger Dateiname in der SFTP-Quelle.")
            source = posixpath.join(folder, name)
            local = target / name
            mode = item.st_mode or 0
            if stat.S_ISDIR(mode):
                local.mkdir()
                visit(source, local, depth + 1)
            elif stat.S_ISREG(mode):
                announced = item.st_size
                if announced is None or not 0 <= announced <= remaining:
                    raise ValueError("SFTP-Import überschreitet das Größenlimit.")
                with sftp.open(source, "rb") as stream, local.open("xb") as output:
                    count = 0
                    while True:
                        check_time()
                        block = stream.read(min(65536, announced - count + 1))
                        if not block:
                            break
                        count += len(block)
                        if count > announced or count > remaining:
                            raise ValueError("Dateigröße hat sich beim SFTP-Import geändert.")
                        output.write(block)
                    if count != announced:
                        raise ValueError("Dateigröße hat sich beim SFTP-Import geändert.")
                remaining -= count
            # Links, devices and other special files are never followed by design.
    check_time()
    if not stat.S_ISDIR(sftp.lstat(remote).st_mode or 0):
        raise ValueError("Als SFTP-Quelle einen echten Ordner wählen, keinen symbolischen Link.")
    visit(remote, destination, 0)


def download_source(source, destination, instance_path):
    library = sftp_setup.dependency()
    options = source_options(source.get("port"), source.get("host_fingerprint", ""))

    class PinnedHostKey(library.MissingHostKeyPolicy):
        def missing_host_key(self, client, hostname, key):
            if not hmac.compare_digest(fingerprint(key), options["host_fingerprint"]):
                raise library.SSHException("SFTP-Hostschlüssel stimmt nicht überein.")

    try:
        # Without reading host files, this policy is invoked for every connection
        # and verifies the fingerprint before any client key is offered.
        with library.SSHClient() as client:
            client.set_missing_host_key_policy(PinnedHostKey())
            client.connect(source["host"], options["port"], username=source["username"],
                           pkey=_key(instance_path), allow_agent=False, look_for_keys=False,
                           timeout=8, banner_timeout=8, auth_timeout=8, channel_timeout=8)
            with client.open_sftp() as sftp:
                _copy_tree(sftp, source["remote_path"], destination)
    except library.SSHException as exc:
        raise RuntimeError("SFTP-Verbindung abgelehnt. Ziel-Fingerabdruck, Benutzer und freigegebenen SSH-Schlüssel prüfen.") from exc
    except OSError as exc:
        raise RuntimeError("SFTP-Import fehlgeschlagen. Verbindung, Quellordner und Speicherplatz prüfen.") from exc
