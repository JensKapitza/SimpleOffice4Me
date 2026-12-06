"""Optional, shell-free SFTP service for the SimpleOffice virtual filesystem."""

from __future__ import annotations

import errno
import hashlib
import io
import os
import socket
import stat
import threading
from pathlib import Path

from .attachment_security import AttachmentSecurity
from .ssh_keys import authenticate_key
from .virtual_filesystem import VirtualFileSystem

try:  # Optional dependency; the web application does not require Paramiko.
    import paramiko
except ImportError:  # pragma: no cover - exercised by installation checks
    paramiko = None


def _require_paramiko():
    if paramiko is None:
        raise RuntimeError(
            "SFTP-Abhängigkeit Paramiko fehlt. Bitte den plattformspezifischen "
            "SFTP-Starter verwenden: ./start-sftp.sh init (Windows: start-sftp.bat init)."
        )
    return paramiko


def _sftp_status(exc: BaseException) -> int:
    library = _require_paramiko()
    if isinstance(exc, PermissionError):
        return library.SFTP_PERMISSION_DENIED
    if isinstance(exc, (FileNotFoundError, NotADirectoryError)):
        return library.SFTP_NO_SUCH_FILE
    if isinstance(exc, FileExistsError):
        return library.SFTP_FAILURE
    return library.SFTP_FAILURE


def _bounded_environment_integer(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(os.environ.get(name, str(default)))
    except ValueError:
        return default
    return max(minimum, min(value, maximum))


def _password_authentication_enabled() -> bool:
    return os.environ.get("SIMPLEOFFICE_SFTP_PASSWORD_AUTH", "true").strip().lower() in {"1", "true", "yes", "on"}


def _read_document(vfs, actor, path, max_bytes=None):
    if max_bytes is None:
        return vfs.read_bytes(actor, path)
    # Android shares memory with the WebView: never materialize an unbounded
    # download or a large original while preparing a buffered upload.
    with io.BytesIO() as data:
        vfs.copy_verified_range_to(actor, path, data, length=max_bytes + 1)
        if data.tell() > max_bytes:
            raise OSError("Document exceeds embedded SFTP limit")
        return data.getvalue()


if paramiko is not None:
    class _FolderListing(list):
        """Bound the lifetime of a buffered directory listing to its SFTP handle."""

        def __init__(self, entries, release):
            super().__init__(entries)
            self._release = release

        def close(self):
            if self._release is not None:
                release, self._release = self._release, None
                release()


    class _StatusSFTPServer(paramiko.SFTPServer):
        def _process(self, packet_type, request_number, message):
            from paramiko.sftp import CMD_CLOSE
            if packet_type != CMD_CLOSE:
                return super()._process(packet_type, request_number, message)
            # Paramiko's default CLOSE discards the handle's commit status.
            handle = message.get_binary()
            if handle in self.folder_table:
                listing = self.folder_table.pop(handle)
                if isinstance(listing, _FolderListing):
                    listing.close()
                self._send_status(request_number, paramiko.SFTP_OK)
            elif handle in self.file_table:
                opened = self.file_table.pop(handle)
                result = opened.commit() if isinstance(opened, _BufferedWriteHandle) else opened.close()
                self._send_status(request_number, paramiko.SFTP_OK if result is None else result)
            else:
                self._send_status(request_number, paramiko.SFTP_BAD_MESSAGE, "Invalid handle")


    class _BufferedReadHandle(paramiko.SFTPHandle):
        def __init__(self, flags: int, content: bytes = b"", on_close=None):
            super().__init__(flags)
            self.buffer = io.BytesIO(content)
            self._on_close = on_close
            self._closed = False

        def read(self, offset: int, length: int):
            try:
                if offset < 0 or length < 0:
                    raise ValueError("invalid SFTP read range")
                # SFTP offsets are uint64; BytesIO.seek accepts only ssize_t.
                # Slice within the actual content without changing write position.
                with self.buffer.getbuffer() as content:
                    if offset >= len(content):
                        return b""
                    return bytes(content[offset:min(offset + length, len(content))])
            except (OSError, ValueError) as exc:
                return _sftp_status(exc)

        def close(self):
            if self._closed:
                return paramiko.SFTP_OK
            self._closed = True
            self.buffer.close()
            if self._on_close is not None:
                self._on_close()
            return paramiko.SFTP_OK


    class _BufferedWriteHandle(_BufferedReadHandle):
        def __init__(self, vfs: VirtualFileSystem, actor: str, path: str, flags: int, app=None, max_bytes=None,
                     on_close=None):
            super().__init__(flags, on_close=on_close)
            self.vfs, self.actor, self.path = vfs, actor, path
            self.expected_sha256 = ""
            self.create_only = True
            self.app = app
            self._read_limit = max_bytes
            self.max_bytes = max_bytes if max_bytes is not None else _bounded_environment_integer(
                "SIMPLEOFFICE_SFTP_MAX_BYTES", 512 * 1024 * 1024, 1, 8 * 1024 * 1024 * 1024,
            )
            self.failed = False
            self.append = bool(flags & os.O_APPEND)
            resource = vfs.resolve(path)
            if resource.is_file() and not resource.is_symlink():
                original = _read_document(vfs, actor, path, self._read_limit)
                self.expected_sha256 = hashlib.sha256(original).hexdigest()
                self.create_only = False
                if not flags & os.O_TRUNC:
                    self.buffer.write(original)
            if flags & os.O_APPEND:
                self.buffer.seek(0, io.SEEK_END)
            else:
                self.buffer.seek(0)

        def write(self, offset: int, data: bytes):
            try:
                if self.failed:
                    return paramiko.SFTP_FAILURE
                if self.append:
                    # SFTP append ignores the client's offset, including after
                    # reads or seeks. Release the view before resizing BytesIO.
                    with self.buffer.getbuffer() as content:
                        offset = len(content)
                # Check before seeking/writing: a tiny packet with a huge offset
                # otherwise causes BytesIO to allocate a huge zero-filled gap.
                if offset < 0 or offset > self.max_bytes or len(data) > self.max_bytes - offset:
                    raise ValueError("SFTP upload exceeds the configured size limit")
                self.buffer.seek(offset)
                self.buffer.write(data)
                return paramiko.SFTP_OK
            except (OSError, ValueError) as exc:
                self.failed = True
                return _sftp_status(exc)

        def commit(self):
            if self._closed:
                return paramiko.SFTP_FAILURE
            try:
                if self.failed:
                    return paramiko.SFTP_FAILURE
                content = self.buffer.getvalue()
                if self.app is not None and self.app.config.get("WEBDAV_UPLOAD_SCAN", False):
                    scan = AttachmentSecurity(self.vfs.root).scan_webdav_upload(
                        content, self.actor, self.path,
                        int(self.app.config.get("WEBDAV_QUARANTINE_BYTES", 1024 * 1024 * 1024)),
                        source_type="sftp-write",
                    )
                    if scan.get("verdict") != "clean":
                        raise PermissionError("malware scan rejected the SFTP upload")
                self.vfs.write_bytes(
                    self.actor, self.path, content,
                    expected_sha256=self.expected_sha256,
                    create_only=self.create_only,
                    max_bytes=self.max_bytes,
                )
                return paramiko.SFTP_OK
            except (OSError, RuntimeError, ValueError) as exc:
                return _sftp_status(exc)
            finally:
                super().close()


    class RestrictedSFTP(paramiko.SFTPServerInterface):
        """Paramiko adapter with no direct physical-path or shell access."""

        def __init__(self, server, *args, **kwargs):
            super().__init__(server, *args, **kwargs)
            self.vfs = server.vfs
            self.actor = f"sftp:{server.username}"
            self.scope = server.identity.get("scope", "read")
            self.app = getattr(server, "app", None)
            self.max_bytes = getattr(server, "max_bytes", None)
            self.max_open_handles = getattr(server, "max_open_handles", None)
            self.max_buffer_bytes = getattr(server, "max_buffer_bytes", None)
            self._budget_lock = threading.Lock()
            self._open_handles = 0
            self._buffered_bytes = 0

        def _reserve_buffer(self, amount):
            amount = max(0, int(amount))
            with self._budget_lock:
                if self.max_open_handles is not None and self._open_handles >= self.max_open_handles:
                    raise OSError("SFTP session has too many open files")
                if self.max_buffer_bytes is not None and amount > self.max_buffer_bytes - self._buffered_bytes:
                    raise OSError("SFTP session buffer limit exceeded")
                self._open_handles += 1
                self._buffered_bytes += amount
            released = False

            def release():
                nonlocal released
                with self._budget_lock:
                    if released:
                        return
                    released = True
                    self._open_handles -= 1
                    self._buffered_bytes -= amount

            return release

        @staticmethod
        def _attributes(path: Path):
            attributes = paramiko.SFTPAttributes.from_stat(path.stat(follow_symlinks=False))
            attributes.filename = path.name
            return attributes

        def canonicalize(self, path):
            try:
                relative = self.vfs.relative(self.vfs.resolve(path))
                return "/" if relative == "." else "/" + relative
            except ValueError:
                return "/"

        def list_folder(self, path):
            release = None
            try:
                limit = self.max_open_handles
                if limit is None:
                    return [self._attributes(self.vfs.resolve(item.path)) for item in self.vfs.entries(self.actor, path)]
                # Directory listings are materialized by Paramiko until CLOSE.
                # Reserve a bounded worst-case slice before enumerating, then
                # reject directories whose response would exceed that budget.
                max_entries = 256
                reserved_bytes = max_entries * 512
                release = self._reserve_buffer(reserved_bytes)
                entries = self.vfs.entries(self.actor, path, max_entries=max_entries)
                attributes = [self._attributes(self.vfs.resolve(item.path)) for item in entries]
                listing = _FolderListing(attributes, release)
                release = None  # Ownership transferred to the open directory handle.
                return listing
            except (OSError, RuntimeError, ValueError) as exc:
                return _sftp_status(exc)
            finally:
                if release is not None:
                    release()

        def stat(self, path):
            try:
                resource = self.vfs.require(self.actor, path, "read")
                return self._attributes(resource)
            except (OSError, ValueError) as exc:
                return _sftp_status(exc)

        lstat = stat

        def open(self, path, flags, attr):
            writing = bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC))
            if writing:
                if self.scope != "write":
                    return paramiko.SFTP_PERMISSION_DENIED
                try:
                    resource = self.vfs.resolve(path)
                    self.vfs.require(
                        self.actor, resource if resource.exists() else resource.parent, "write",
                    )
                    release = self._reserve_buffer(self.max_bytes or 0)
                    try:
                        handle = _BufferedWriteHandle(
                            self.vfs, self.actor, path, flags, self.app, self.max_bytes, on_close=release,
                        )
                        release = None
                        return handle
                    finally:
                        if release is not None:
                            release()
                except (OSError, RuntimeError, ValueError) as exc:
                    return _sftp_status(exc)
            try:
                entry = self.vfs.file_entry(self.actor, path)
                if self.max_bytes is not None and entry.size > self.max_bytes:
                    raise OSError("Document exceeds embedded SFTP limit")
                # The verified metadata size is also the read ceiling: if a
                # legacy file changes after this lookup, the bounded copy fails
                # instead of buffering more bytes than this reservation.
                reserved_bytes = entry.size
                release = self._reserve_buffer(reserved_bytes)
                try:
                    content = _read_document(self.vfs, self.actor, path, reserved_bytes)
                    handle = _BufferedReadHandle(flags, content, on_close=release)
                    release = None
                    return handle
                finally:
                    if release is not None:
                        release()
            except (OSError, RuntimeError, ValueError) as exc:
                return _sftp_status(exc)

        def mkdir(self, path, attr):
            if self.scope != "write":
                return paramiko.SFTP_PERMISSION_DENIED
            try:
                self.vfs.mkdir(self.actor, path)
                return paramiko.SFTP_OK
            except (OSError, ValueError) as exc:
                return _sftp_status(exc)

        def remove(self, path):
            return self._remove(path, directory=False)

        def rmdir(self, path):
            return self._remove(path, directory=True)

        def _remove(self, path, *, directory):
            if self.scope != "write":
                return paramiko.SFTP_PERMISSION_DENIED
            try:
                self.vfs.remove(self.actor, path, directory=directory)
                return paramiko.SFTP_OK
            except (OSError, ValueError) as exc:
                return _sftp_status(exc)

        def rename(self, oldpath, newpath):
            if self.scope != "write":
                return paramiko.SFTP_PERMISSION_DENIED
            try:
                self.vfs.rename(self.actor, oldpath, newpath)
                return paramiko.SFTP_OK
            except (OSError, ValueError) as exc:
                return _sftp_status(exc)

        def posix_rename(self, oldpath, newpath):
            if self.scope != "write":
                return paramiko.SFTP_PERMISSION_DENIED
            try:
                self.vfs.rename(self.actor, oldpath, newpath, replace=True)
                return paramiko.SFTP_OK
            except (OSError, RuntimeError, ValueError) as exc:
                return _sftp_status(exc)

        def chattr(self, path, attr):
            """Support the SFTP v3 size attribute used by truncate(2)."""
            if self.scope != "write":
                return paramiko.SFTP_PERMISSION_DENIED
            if getattr(attr, "st_size", None) is None:
                atime = getattr(attr, "st_atime", None)
                mtime = getattr(attr, "st_mtime", None)
                if atime is None and mtime is None:
                    # POSIX ownership and mode changes are intentionally not
                    # projected onto the service account.
                    return paramiko.SFTP_OK
                try:
                    self.vfs.set_times(
                        self.actor, path, atime=atime, mtime=mtime,
                    )
                    return paramiko.SFTP_OK
                except (OSError, RuntimeError, ValueError) as exc:
                    return _sftp_status(exc)
            try:
                size = int(attr.st_size)
                maximum = self.max_bytes if self.max_bytes is not None else _bounded_environment_integer(
                    "SIMPLEOFFICE_SFTP_MAX_BYTES", 512 * 1024 * 1024, 1, 8 * 1024 * 1024 * 1024,
                )
                if size < 0 or size > maximum:
                    raise ValueError("invalid file size")
                content = _read_document(self.vfs, self.actor, path, self.max_bytes)
                resized = content[:size] if size <= len(content) else content + b"\0" * (size - len(content))
                self.vfs.write_bytes(self.actor, path, resized, max_bytes=maximum)
                return paramiko.SFTP_OK
            except (OSError, RuntimeError, ValueError) as exc:
                return _sftp_status(exc)

        def symlink(self, target_path, path):
            return paramiko.SFTP_OP_UNSUPPORTED

        def chmod(self, path, mode):
            return paramiko.SFTP_OP_UNSUPPORTED


    class _AuthenticationServer(paramiko.ServerInterface):
        def __init__(self, app, *, key_only=False, max_bytes=None, max_open_handles=None, max_buffer_bytes=None):
            self.app = app
            self.key_only = key_only
            self.max_bytes = max_bytes
            self.max_open_handles = max_open_handles
            self.max_buffer_bytes = max_buffer_bytes
            self.session_opened = False
            self.username = ""
            self.identity = None
            self.vfs = None
            self.failed_attempts = 0

        def _failed(self):
            self.failed_attempts += 1
            return paramiko.AUTH_FAILED

        def _accept(self, username, identity):
            self.username, self.identity = username, identity
            self.vfs = VirtualFileSystem.from_store(self.app.config["DOCUMENT_ROOT"])
            return paramiko.AUTH_SUCCESSFUL

        def check_auth_password(self, username, password):
            if self.key_only or not _password_authentication_enabled() or self.failed_attempts >= 5:
                return self._failed()
            from .webdav import authenticate_password
            with self.app.app_context():
                identity = authenticate_password(username, password, record_use=True)
                if identity is None:
                    return self._failed()
                return self._accept(username, identity)

        def check_auth_publickey(self, username, key):
            if self.failed_attempts >= 5:
                return self._failed()
            with self.app.app_context():
                identity = authenticate_key(
                    self.app.config["DOCUMENT_ROOT"], username, key.get_name(), key.asbytes(),
                )
                return self._accept(username, identity) if identity is not None else self._failed()

        def get_allowed_auths(self, username):
            return "publickey,password" if not self.key_only and _password_authentication_enabled() else "publickey"

        def check_channel_request(self, kind, chanid):
            if kind != "session" or (self.key_only and self.session_opened):
                return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED
            self.session_opened = True
            return paramiko.OPEN_SUCCEEDED

        def check_channel_subsystem_request(self, channel, name):
            if self.key_only:
                if name != "sftp" or getattr(self, "sftp_subsystem_opened", False):
                    return False
                self.sftp_subsystem_opened = True
            return super().check_channel_subsystem_request(channel, name)

        def check_channel_shell_request(self, channel):
            return False

        def check_channel_exec_request(self, channel, command):
            if self.key_only:
                return False
            if os.environ.get("SIMPLEOFFICE_RSYNC_ENABLED", "false").strip().lower() not in {"1", "true", "yes", "on"}:
                return False
            try:
                from .rsync_server import RestrictedRsyncSession, parse_rsync_command
                request = parse_rsync_command(command)
                # Authorization is checked before accepting the channel and is
                # checked again for every committed filesystem operation.
                target = self.vfs.resolve(request.virtual_path)
                if target.exists():
                    self.vfs.require(f"rsync:{self.username}", target, "read")
                elif request.sender:
                    return False
                else:
                    self.vfs.require(f"rsync:{self.username}", target.parent, "write")
                if not request.sender and self.identity.get("scope") != "write":
                    return False
                RestrictedRsyncSession(self, channel, request).start()
                return True
            except (OSError, RuntimeError, UnicodeError, ValueError):
                return False

        def check_channel_forward_agent_request(self, channel):
            return False

        def check_port_forward_request(self, address, port):
            return False


def _serve_client(client: socket.socket, host_key, app, *, key_only=False, max_bytes=None,
                  max_open_handles=None, max_buffer_bytes=None) -> None:
    library = _require_paramiko()
    transport = library.Transport(client, disabled_algorithms={
        "kex": ["diffie-hellman-group1-sha1", "diffie-hellman-group14-sha1"],
        "macs": ["hmac-md5", "hmac-md5-96", "hmac-sha1-96"],
        "pubkeys": ["ssh-rsa"],
    })
    transport.banner_timeout = 15
    transport.auth_timeout = 30
    transport.channel_timeout = 30
    transport.add_server_key(host_key)
    transport.set_subsystem_handler("sftp", _StatusSFTPServer, RestrictedSFTP)
    server = _AuthenticationServer(
        app, key_only=key_only, max_bytes=max_bytes,
        max_open_handles=max_open_handles, max_buffer_bytes=max_buffer_bytes,
    )
    try:
        transport.start_server(server=server)
        while transport.is_active():
            transport.join(1)
    finally:
        transport.close()
        client.close()


def _create_listener(host: str, port: int, max_clients: int) -> socket.socket:
    # Preserve IPv4/hostname behavior; IPv6 literals need an explicit family.
    # Keep IPv6-only binding rather than silently exposing an IPv4 listener too.
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    return socket.create_server((host, port), family=family, backlog=max_clients)


def serve() -> None:
    """Run the explicitly configured SFTP-only service."""
    library = _require_paramiko()
    key_path = Path(os.environ.get("SIMPLEOFFICE_SFTP_HOST_KEY", "")).expanduser()
    if not key_path.is_file() or key_path.is_symlink():
        raise RuntimeError("SIMPLEOFFICE_SFTP_HOST_KEY must name a protected Ed25519/RSA private key")
    if os.name != "nt" and stat.S_IMODE(key_path.stat().st_mode) & 0o077:
        raise RuntimeError("SFTP host key permissions are too broad; use chmod 600")
    host_key = library.PKey.from_path(str(key_path))
    host = os.environ.get("SIMPLEOFFICE_SFTP_BIND", "127.0.0.1")
    port = _bounded_environment_integer("SIMPLEOFFICE_SFTP_PORT", 2222, 1, 65535)
    from . import app
    max_clients = _bounded_environment_integer("SIMPLEOFFICE_SFTP_MAX_CLIENTS", 32, 1, 512)
    capacity = threading.BoundedSemaphore(max_clients)
    listener = _create_listener(host, port, max_clients)
    try:
        while True:
            client, _address = listener.accept()
            if not capacity.acquire(blocking=False):
                client.close()
                continue
            client.settimeout(30)
            def run_client(connection=client):
                try:
                    _serve_client(connection, host_key, app)
                except (library.SSHException, EOFError, OSError) as exc:
                    app.logger.info("SFTP connection closed during protocol exchange (%s)", type(exc).__name__)
                finally:
                    capacity.release()
            threading.Thread(target=run_client, daemon=True).start()
    finally:
        listener.close()


if __name__ == "__main__":
    serve()
