"""Exercise the Android adapter and client against the real shared SFTP engine."""
import errno
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from flask import Flask

from app import android_sftp_import as importer, android_sftp_server as server, sftp_server, sftp_service
from app.document_store import DocumentStore
from app.ssh_keys import add_key
from app.virtual_filesystem import VirtualFileSystem
from app.v2.catalog import ObjectCatalog
from app.v2.contracts import StorageLocation
from app.v2.cutover import activate_v2, prepare_shadow
from app.v2.migration import create_migration_backup, transfer_legacy_documents
from app.v2.storage_runtime import storage_for

try:
    import paramiko
except ImportError:
    paramiko = None


@unittest.skipUnless(paramiko is not None, "optional SFTP dependency")
class AndroidSftpIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.root = base / "archive"
        self.instance = base / "instance"
        self.app = Flask("android-fixture", instance_path=str(self.instance))
        self.app.config["DOCUMENT_ROOT"] = str(self.root)
        (self.root / "shared").mkdir(parents=True)
        (self.root / "shared" / "fixture.txt").write_bytes(b"synthetic Android SFTP fixture")
        DocumentStore(self.root).scan()
        VirtualFileSystem(self.root, {"admin"}).set_grants(".", {"reader": "read"}, "admin")
        self.addCleanup(server.set_foreground, "fixture", False)
        self.addCleanup(server.stop)
        self.pick_port()
        self.config = sftp_service.validate({**sftp_service.DEFAULTS, "enabled": True, "port": self.port,
                                             "max_bytes": 64, "max_clients": 2})
        key = importer.public_key(self.instance)
        add_key(self.root, "reader", key, label="Android fixture", scope="read", expires_days=1, actor="reader")
        self.store = DocumentStore(self.root)

    def pick_port(self):
        with socket.socket() as candidate:
            candidate.bind(("127.0.0.1", 0))
            self.port = candidate.getsockname()[1]

    def start(self):
        server.set_foreground("fixture", True)
        server.start(self.config, self.app)
        return server.status()[1]

    def fixture_source(self, pin):
        return {"host": "127.0.0.1", "port": self.port, "host_fingerprint": pin,
                "username": "reader", "remote_path": "/shared"}

    def test_pinned_import_and_foreground_shutdown(self):
        pin = self.start()
        self.assertRegex(pin, r"^SHA256:[A-Za-z0-9+/]{43}$")
        destination = Path(self.temp.name) / "download"
        destination.mkdir()
        wrong_pin = "SHA256:" + (("A" if pin[7] != "A" else "B") + pin[8:])
        with patch.object(paramiko.Transport, "auth_publickey") as auth:
            with self.assertRaises(RuntimeError):
                importer.download_source(self.fixture_source(wrong_pin), destination, self.instance)
            auth.assert_not_called()
        self.assertEqual(list(destination.iterdir()), [])
        importer.download_source(self.fixture_source(pin), destination, self.instance)
        self.assertEqual((destination / "fixture.txt").read_bytes(), b"synthetic Android SFTP fixture")
        server.set_foreground("old-ui", False)
        self.assertTrue(server.status()[0])
        server.set_foreground("fixture", False)
        self.assertFalse(server.status()[0])
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", self.port), timeout=.4)
        with self.assertRaises(RuntimeError):
            server.start(self.config, self.app)
        self.assertEqual(self.start(), pin)

    def wait_for_disconnected_client(self):
        # The listener frees a slot only after its worker closes the socket.
        # Wait for the observable state, not for an arbitrary sleep or retry.
        with server._LOCK:
            listener = server._instance
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with listener.lock:
                if not listener.clients:
                    return
            time.sleep(.02)
        self.fail("The embedded SFTP listener did not release its client slot")

    def test_password_shell_and_file_write_are_denied(self):
        pin = self.start()
        device_key = importer._key(self.instance)
        with paramiko.Transport(("127.0.0.1", self.port)) as password_session:
            password_session.start_client()
            with self.assertRaises(paramiko.AuthenticationException):
                password_session.auth_password("reader", "not-a-permitted-method")
        self.wait_for_disconnected_client()
        with paramiko.Transport(("127.0.0.1", self.port)) as session:
            session.start_client()
            self.assertEqual(server.fingerprint(session.get_remote_server_key()), pin)
            session.auth_publickey("reader", device_key)
            with self.assertRaises(paramiko.ChannelException):
                session.open_channel("direct-tcpip", ("127.0.0.1", 9), ("127.0.0.1", 9))
            with session.open_session() as channel:
                with self.assertRaises(paramiko.SSHException):
                    channel.invoke_shell()
        self.wait_for_disconnected_client()
        with paramiko.Transport(("127.0.0.1", self.port)) as session:
            session.connect(username="reader", pkey=device_key)
            with paramiko.SFTPClient.from_transport(session) as client:
                with self.assertRaises(OSError):
                    client.open("/shared/fixture.txt", "wb")
        self.assertEqual((self.root / "shared" / "fixture.txt").read_bytes(), b"synthetic Android SFTP fixture")

    def test_android_policy_clamps_resources_and_rejects_wildcard(self):
        with patch.object(sftp_service, "on_android", return_value=True):
            clean = sftp_service.validate(dict(sftp_service.DEFAULTS, autostart=True, rsync_enabled=True))
            self.assertFalse(clean["enabled"])
            for name in ("autostart", "rsync_enabled", "password_auth_enabled"):
                self.assertFalse(clean[name])
            self.assertEqual(clean["max_clients"], server.MAX_CLIENTS)
            self.assertEqual(clean["max_bytes"], server.MAX_BYTES)
            self.assertEqual(clean["max_open_handles"], server.MAX_OPEN_HANDLES)
            self.assertEqual(clean["max_buffer_bytes"], server.MAX_BUFFERED_BYTES)
            for unsafe in ({"bind": "0.0.0.0"}, {"bind": "::"}, {"mode": "system"}, {"port": 22}):
                with self.subTest(unsafe=unsafe), self.assertRaises(ValueError):
                    sftp_service.validate({**sftp_service.DEFAULTS, **unsafe})

    def test_android_transport_accepts_only_one_sftp_subsystem(self):
        authentication = sftp_server._AuthenticationServer(self.app, key_only=True)
        with patch.object(paramiko.ServerInterface, "check_channel_subsystem_request", return_value=True) as parent:
            self.assertTrue(authentication.check_channel_subsystem_request(object(), "sftp"))
            self.assertFalse(authentication.check_channel_subsystem_request(object(), "sftp"))
            self.assertFalse(authentication.check_channel_subsystem_request(object(), "exec"))
        parent.assert_called_once()

    def test_android_session_releases_aggregate_buffer_capacity_on_close(self):
        (self.root / "shared" / "small-a.txt").write_bytes(b"aa")
        (self.root / "shared" / "small-b.txt").write_bytes(b"bb")
        self.store.scan()
        vfs = VirtualFileSystem(self.root, {"admin"})
        adapter = sftp_server.RestrictedSFTP(SimpleNamespace(
            vfs=vfs, username="reader", identity={"scope": "read"}, app=self.app,
            max_bytes=3, max_open_handles=4, max_buffer_bytes=3,
        ))
        first = adapter.open("/shared/small-a.txt", 0, None)
        self.assertNotIsInstance(first, int)
        self.assertEqual(paramiko.SFTP_FAILURE, adapter.open("/shared/small-b.txt", 0, None))
        self.assertEqual(paramiko.SFTP_OK, first.close())
        second = adapter.open("/shared/small-b.txt", 0, None)
        self.assertNotIsInstance(second, int)
        self.assertEqual(b"bb", second.read(0, 2))
        self.assertEqual(paramiko.SFTP_OK, second.close())

    def test_android_directory_listing_is_bounded_and_releases_budget(self):
        vfs = VirtualFileSystem(self.root, {"admin"})
        adapter = sftp_server.RestrictedSFTP(SimpleNamespace(
            vfs=vfs, username="reader", identity={"scope": "read"}, app=self.app,
            max_bytes=16, max_open_handles=1, max_buffer_bytes=256 * 512,
        ))
        listing = adapter.list_folder("/shared")
        self.assertIsInstance(listing, sftp_server._FolderListing)
        self.assertEqual(1, adapter._open_handles)
        self.assertIsInstance(adapter.list_folder("/shared"), int)
        listing.close()
        self.assertEqual(0, adapter._open_handles)
        self.assertEqual(0, adapter._buffered_bytes)

        for index in range(257):
            (self.root / "shared" / f"entry-{index:03}.txt").touch()
        self.store.scan()
        self.assertEqual(paramiko.SFTP_FAILURE, adapter.list_folder("/shared"))
        self.assertEqual(0, adapter._open_handles)

    def test_transport_interruption_discards_android_upload_buffers(self):
        pin = self.start()
        device_key = importer._key(self.instance)
        add_key(self.root, "editor", importer.public_key(self.instance), label="Android editor",
                scope="write", expires_days=1, actor="editor")
        VirtualFileSystem(self.root, {"admin"}).set_grants("shared", {"editor": "write"}, "admin")

        with paramiko.Transport(("127.0.0.1", self.port)) as session:
            session.start_client()
            session.auth_publickey("editor", device_key)
            with paramiko.SFTPClient.from_transport(session) as client:
                with client.open("/shared/completed.txt", "wb", bufsize=0) as opened:
                    opened.write(b"completed upload")
        self.assertEqual(b"completed upload", (self.root / "shared" / "completed.txt").read_bytes())

        def interrupt_upload(path):
            with paramiko.Transport(("127.0.0.1", self.port)) as session:
                session.start_client()
                self.assertEqual(server.fingerprint(session.get_remote_server_key()), pin)
                session.auth_publickey("editor", device_key)
                client = paramiko.SFTPClient.from_transport(session)
                client.get_channel().settimeout(5)
                opened = client.open(path, "wb", bufsize=0)
                opened.write(b"partial upload")
                client.close()

        original = (self.root / "shared" / "fixture.txt").read_bytes()
        interrupt_upload("/shared/fixture.txt")
        self.wait_for_disconnected_client()
        self.assertEqual(original, (self.root / "shared" / "fixture.txt").read_bytes())
        new_path = self.root / "shared" / "interrupted.txt"
        interrupt_upload("/shared/interrupted.txt")
        self.wait_for_disconnected_client()
        self.assertFalse(new_path.exists())

    def test_android_import_commits_through_authoritative_v2_storage(self):
        backup = Path(self.temp.name) / "legacy-backup"
        create_migration_backup(self.root, backup)
        transfer_legacy_documents(self.root, backup)
        prepare_shadow(self.root, apply=True, acknowledge_local_plaintext=True)
        activate_v2(self.root, apply=True, acknowledge_local_plaintext=True)
        pin = self.start()
        source = self.store.register_ssh_source(
            "Phone peer", "127.0.0.1", "reader", "/shared", "", "admin",
            sftp_options={"port": self.port, "host_fingerprint": pin},
        )
        with patch("app.admin_lists.document_admins", return_value=["admin"]):
            imported = self.store.sync_ssh_source(source["source_id"], "admin", android_instance=self.instance)
            unchanged = self.store.sync_ssh_source(source["source_id"], "admin", android_instance=self.instance)
        self.assertEqual(1, imported)
        self.assertEqual(0, unchanged)
        location = f"imports/SSH-Phone-peer-{source['source_id'][:8]}/fixture.txt"
        entry = ObjectCatalog(self.root).get_by_location(StorageLocation(location))
        self.assertTrue(entry.ok)
        self.assertEqual(b"synthetic Android SFTP fixture",
                         storage_for(self.root, "admin").read_bytes(entry.value.object_id).value)
        self.assertIsNotNone(self.store.ssh_sources()[0]["last_sync_at"])


if __name__ == "__main__":
    unittest.main()


class _ApkSftpFixtureError(Exception):
    def __init__(self, stage, kind, cleanup_code=''):
        self.stage, self.kind = stage, kind
        self.code = f"{stage}/{kind}" + (f";{cleanup_code}" if cleanup_code else "")
        super().__init__(self.code)


class _ApkSftpCleanupError(Exception):
    """Fixed stage codes; original exception messages never cross to Java."""

    def __init__(self, failures):
        self.code = "cleanup/" + ",".join(failures)
        super().__init__(self.code)


_CLEANUP_ERRNOS = frozenset({"EACCES", "EBUSY", "EEXIST", "EIO", "EINVAL", "EMFILE", "ENOENT",
                            "ENOSPC", "ENOTEMPTY", "EPERM", "EROFS", "ESTALE"})


def _cleanup_failure(exc):
    if isinstance(exc, OSError):
        code = errno.errorcode.get(exc.errno)
        return "filesystem-" + (code.lower() if code in _CLEANUP_ERRNOS else "other")
    if isinstance(exc, AssertionError):
        return "assertion"
    if isinstance(exc, RuntimeError):
        return "runtime"
    return "unexpected"


def _temp_cleanup_failure(exc, root):
    kind = _cleanup_failure(exc)
    if kind != "filesystem-enotempty" or root is None:
        return kind
    # Observe only the disposable fixture's immediate namespace. Do not retry
    # deletion, read file contents, or report a filename, path or exception.
    categories = set()
    try:
        with os.scandir(root) as children:
            for index, child in enumerate(children):
                if index == 32:
                    return kind + "-limited"
                if child.name == "archive":
                    categories.add("archive")
                elif child.name in {"auth.sqlite", "auth.sqlite-wal", "auth.sqlite-shm", "auth.sqlite-journal"}:
                    categories.add("database")
                elif child.name == "mini-services.json":
                    categories.add("configuration")
                else:
                    categories.add("other")
    except FileNotFoundError:
        return kind + "-empty"
    except OSError:
        return kind + "-unavailable"
    suffix = "mixed" if len(categories) > 1 else next(iter(categories), "empty")
    return kind + "-" + suffix


class _ApkSftpFixtureHttpError(Exception):
    def __init__(self, status):
        self.status = status


def _expect_fixture_status(response, allowed):
    if response.status_code not in allowed:
        raise _ApkSftpFixtureHttpError(response.status_code)


def _fixture_failure_kind(exc):
    if isinstance(exc, _ApkSftpFixtureHttpError) and 100 <= exc.status <= 599:
        return f"http-{exc.status}"
    for kind in (OSError, ValueError, RuntimeError, AssertionError):
        if isinstance(exc, kind):
            return kind.__name__
    return "exception"


def _fixture_login(client, username, password):
    """Use the real authenticated web form; disclose only a stage and status."""
    import re

    form = client.get("/auth/login")
    try:
        _expect_fixture_status(form, {200})
        token = re.search(rb'name="_csrf_token" value="([^"]+)"', form.data)
        if token is None:
            raise AssertionError("Login form lacks a usable CSRF field")
    except (AssertionError, _ApkSftpFixtureHttpError) as exc:
        raise _ApkSftpFixtureError("login-form", _fixture_failure_kind(exc)) from None

    login = client.post("/auth/login", data={
        "username": username, "password": password, "_csrf_token": token.group(1).decode(),
    })
    try:
        _expect_fixture_status(login, {302, 303})
    except _ApkSftpFixtureHttpError as exc:
        raise _ApkSftpFixtureError("login-submit", _fixture_failure_kind(exc)) from None
    with client.session_transaction() as browser_session:
        token = browser_session.get("_csrf_token")
        if not isinstance(token, str) or not token or not browser_session.get("user_id"):
            raise _ApkSftpFixtureError("login-session", "AssertionError")
        return token


def _setup_failure(stage, exc, close):
    cleanup_code = ""
    try:
        close()
    except _ApkSftpCleanupError as cleanup:
        cleanup_code = cleanup.code
    if not isinstance(exc, Exception):
        return exc
    if isinstance(exc, _ApkSftpFixtureError):
        return _ApkSftpFixtureError(exc.stage, exc.kind, cleanup_code)
    return _ApkSftpFixtureError(stage, _fixture_failure_kind(exc), cleanup_code)


def prepare_apk_sftp_lifecycle():
    """Report only bounded stage and type codes to the disposable test runner."""
    try:
        return ApkSftpLifecycle(), "ok"
    except _ApkSftpFixtureError as exc:
        return None, exc.code


def apk_sftp_fixture_status(action):
    """Report only fixed failure categories across the instrumentation boundary."""
    try:
        action()
    except _ApkSftpCleanupError as exc:
        return exc.code
    except AssertionError:
        return "assertion"
    except OSError:
        return "filesystem"
    except RuntimeError:
        return "runtime"
    except Exception:
        return "unexpected"
    return "ok"


@contextmanager
def _isolate_apk_http(http_server, capacity, timeout=15):
    """Drain admitted requests before exposing disposable global app settings."""
    original = http_server.get_app()
    slots = http_server._request_slots
    acquired = 0
    deadline = time.monotonic() + timeout

    def unavailable(environ, start_response):
        # MainActivity will not publish foreground readiness on HTTP 5xx.
        # Answer its exact local GET / probe without calling Flask at all.
        if (environ.get("REQUEST_METHOD") == "GET" and environ.get("PATH_INFO") == "/"
                and not environ.get("QUERY_STRING")):
            start_response("204 No Content", [])
            return [b""]
        start_response("503 Service Unavailable", [("Content-Type", "text/plain"), ("Content-Length", "0")])
        return [b""]

    try:
        for _ in range(capacity):
            if not slots.acquire(timeout=max(0, deadline - time.monotonic())):
                raise RuntimeError("Live HTTP requests did not drain")
            acquired += 1
        http_server.set_app(unavailable)
    finally:
        for _ in range(acquired):
            slots.release()
    try:
        yield
    finally:
        http_server.set_app(original)


class ApkSftpLifecycle:
    """Disposable APK fixture; Java drives the real Activity into the background."""

    def __init__(self):
        from app import app
        from app.db import ensure_auth_database, get_db
        from app.password_security import hash_password

        self.temp = tempfile.TemporaryDirectory()
        self.previous = {key: app.config.get(key) for key in ("DATABASE", "DOCUMENT_ROOT")}
        self.app = app
        self.listeners = []
        self.http_gate = ExitStack()
        self.configuration = patch.dict(os.environ, {
            "SIMPLEOFFICE_MINI_SERVICES_CONFIG": str(Path(self.temp.name) / "mini-services.json"),
        })
        stage = "configure"
        try:
            if sys.platform == "android":
                # The actual WebView runs concurrently against the same global
                # Flask app. Its requests must not touch the disposable paths.
                from android_runtime import MAX_PENDING_REQUESTS, _SERVER

                self.http_gate.enter_context(_isolate_apk_http(_SERVER, MAX_PENDING_REQUESTS))
            self.configuration.start()
            app.config.update(DATABASE=str(Path(self.temp.name) / "auth.sqlite"),
                              DOCUMENT_ROOT=str(Path(self.temp.name) / "archive"))
            stage = "database"
            with app.app_context():
                ensure_auth_database()
                db = get_db()
                db.execute(
                    "INSERT INTO user(username,password,display_name,is_admin,is_disabled,auth_version,"
                    "created_at,updated_at) VALUES (?,?,?,1,0,1,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                    ("sftp-acceptance", hash_password("disposable-android-fixture"), "SFTP Fixture"),
                )
                db.commit()

            stage = "login"
            self.client = app.test_client()
            self.token = _fixture_login(self.client, "sftp-acceptance", "disposable-android-fixture")
            stage = "permissions"
            _expect_fixture_status(self.client.get("/admin/mini-services/sftp"), {200})
            assert self.client.post("/api/mini-services/sftp/start").status_code == 403
            stage = "port"
            with socket.socket() as candidate:
                candidate.bind(("127.0.0.1", 0))
                self.port = candidate.getsockname()[1]
            stage = "settings"
            response = self.client.post("/api/mini-services/sftp/settings",
                                        json={"enabled": True, "port": self.port},
                                        headers={"X-CSRF-Token": self.token})
            _expect_fixture_status(response, {200})
            stage = "stopped"
            self._assert_stopped()
            stage = "start"
            self.fingerprint = self._start()
        except BaseException as exc:
            raise _setup_failure(stage, exc, self.close) from None

    def _start(self):
        try:
            response = self.client.post("/api/mini-services/sftp/start",
                                        headers={"X-CSRF-Token": self.token})
        finally:
            # Even a failed HTTP response can have started the listener.
            with server._LOCK:
                listener = server._instance
                if listener is not None and listener not in self.listeners:
                    self.listeners.append(listener)
        _expect_fixture_status(response, {200})
        data = response.get_json()
        assert data["state"] == "running" and data["host_fingerprint"].startswith("SHA256:")
        uri = f"sftp://127.0.0.1:{self.port}"
        assert data["connection"] == {"uri": uri, "loopback": True}
        page = self.client.get("/admin/mini-services/sftp")
        assert page.status_code == 200 and uri in page.get_data(as_text=True)
        return data["host_fingerprint"]

    def _assert_stopped(self):
        status = sftp_service.status()
        assert status["state"] == "stopped", "unexpected background SFTP listener"
        assert status["connection"] is None and not status["host_fingerprint"]
        try:
            opened = socket.create_connection(("127.0.0.1", self.port), timeout=.5)
        except ConnectionRefusedError:
            return
        opened.close()
        raise AssertionError("SFTP accepted a connection while stopped")

    def verify_after_foreground_return(self):
        deadline = time.monotonic() + 8
        while not server._foreground_owner and time.monotonic() < deadline:
            time.sleep(.05)
        assert server._foreground_owner, "the second Activity did not resume"
        self._assert_stopped()
        assert self._start() == self.fingerprint, "manual restart changed the SFTP host fingerprint"

    def _stop_and_drain(self, timeout=5):
        # Backgrounding closes sockets and drops the global listener reference,
        # but its client workers may still be unwinding. Wait for every listener
        # started by this fixture, including the one replaced during restart.
        server.stop()
        deadline = time.monotonic() + timeout
        while True:
            active = False
            for listener in self.listeners:
                with listener.lock:
                    active |= bool(listener.clients)
            if not active:
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("SFTP fixture workers did not finish")
            time.sleep(min(.02, remaining))

    def close(self):
        # Keep every restoration step and retain all bounded failures.
        failures = []
        steps = (
            ("listener", self._stop_and_drain, ()),
            ("app-config", self.app.config.update, (self.previous,)),
            ("environment", self.configuration.stop, ()),
            ("temp-dir", self.temp.cleanup, ()),
            ("http-gate", self.http_gate.close, ()),
        )
        def report(name, cleanup, args):
            try:
                cleanup(*args)
            except Exception as exc:
                kind = (_temp_cleanup_failure(exc, getattr(self.temp, "name", None))
                        if name == "temp-dir" else _cleanup_failure(exc))
                failures.append(f"{name}={kind}")

        with ExitStack() as stack:
            for name, cleanup, args in reversed(steps):
                stack.callback(report, name, cleanup, args)
        if failures:
            raise _ApkSftpCleanupError(failures) from None


class ApkSftpFixtureCleanupTest(unittest.TestCase):
    def test_enotempty_reports_only_known_fixture_categories(self):
        exc = OSError(errno.ENOTEMPTY, "fixture detail", "/private/temp")
        cases = {
            (): "empty", ("archive",): "archive", ("auth.sqlite-wal",): "database",
            ("mini-services.json",): "configuration", ("custom-private.txt",): "other",
            ("archive", "auth.sqlite"): "mixed",
            tuple(f"private-{i}" for i in range(33)): "limited",
        }
        for names, suffix in cases.items():
            with self.subTest(suffix=suffix), tempfile.TemporaryDirectory() as root:
                for name in names:
                    (Path(root) / name).touch()
                self.assertEqual(f"filesystem-enotempty-{suffix}", _temp_cleanup_failure(exc, root))
                self.assertEqual(set(names), {path.name for path in Path(root).iterdir()})
        with patch.object(os, "scandir", side_effect=PermissionError("private")):
            self.assertEqual("filesystem-enotempty-unavailable", _temp_cleanup_failure(exc, "fixture"))
            self.assertEqual("filesystem-ebusy", _temp_cleanup_failure(OSError(errno.EBUSY, "busy"), "fixture"))


    def test_cleanup_waits_for_replaced_listener_before_restoring_config(self):
        fixture = ApkSftpLifecycle.__new__(ApkSftpLifecycle)
        fixture.http_gate = ExitStack()
        old = SimpleNamespace(lock=threading.Lock(), clients={object()})
        current = SimpleNamespace(lock=threading.Lock(), clients=set())
        fixture.listeners = [old, current]
        fixture.previous = {"DATABASE": "original-db"}
        fixture.app = SimpleNamespace(config={"DATABASE": "temporary"})
        fixture.configuration = SimpleNamespace(stop=lambda: None)
        fixture.temp = SimpleNamespace(cleanup=lambda: None)
        observed = []

        def release_worker(_delay):
            observed.append(fixture.app.config["DATABASE"])
            with old.lock:
                old.clients.clear()

        with patch.object(server, "stop") as stop, patch.object(time, "sleep", side_effect=release_worker):
            self.assertEqual("ok", apk_sftp_fixture_status(fixture.close))
        stop.assert_called_once_with()
        self.assertEqual(["temporary"], observed)
        self.assertEqual(fixture.previous, fixture.app.config)

    def test_stuck_worker_remains_a_bounded_failure(self):
        fixture = ApkSftpLifecycle.__new__(ApkSftpLifecycle)
        fixture.http_gate = ExitStack()
        fixture.listeners = [SimpleNamespace(lock=threading.Lock(), clients={object()})]
        with patch.object(server, "stop"), patch.object(time, "sleep") as sleep:
            with self.assertRaises(RuntimeError):
                fixture._stop_and_drain(timeout=0)
        sleep.assert_not_called()

    def test_listener_failure_does_not_skip_fixture_restoration(self):
        fixture = ApkSftpLifecycle.__new__(ApkSftpLifecycle)
        fixture.http_gate = ExitStack()
        fixture.listeners = []
        fixture.previous = {"DATABASE": "original-db", "DOCUMENT_ROOT": "original-root"}
        fixture.app = SimpleNamespace(config={"DATABASE": "temporary"})
        steps = []
        fixture.configuration = SimpleNamespace(stop=lambda: steps.append("environment"))
        fixture.temp = SimpleNamespace(cleanup=lambda: steps.append("files"))
        with patch.object(server, "stop", side_effect=OSError("private detail")):
            self.assertEqual("cleanup/listener=filesystem-other", apk_sftp_fixture_status(fixture.close))
        self.assertEqual(fixture.previous, fixture.app.config)
        self.assertEqual(["environment", "files"], steps)

    def test_cleanup_keeps_each_failure_and_attempts_all_five_steps(self):
        calls = []

        def error(name, exc):
            def action(*args):
                calls.append(name)
                raise exc
            return action

        fixture = ApkSftpLifecycle.__new__(ApkSftpLifecycle)
        fixture.http_gate = ExitStack()
        fixture.listeners = []
        fixture.previous = {}
        fixture.app = SimpleNamespace(config=SimpleNamespace(update=error("config", RuntimeError("db.example"))))
        fixture.configuration = SimpleNamespace(stop=error("env", AssertionError("SECRET")))
        fixture.temp = SimpleNamespace(cleanup=error("files", OSError(errno.ENOTEMPTY, "detail", "/private/temp")))
        fixture.http_gate.callback(error("http", RuntimeError("private")))
        with patch.object(server, "stop", side_effect=error("listener", OSError(errno.EBUSY, "private"))):
            status = apk_sftp_fixture_status(fixture.close)
        self.assertEqual("cleanup/listener=filesystem-ebusy,app-config=runtime,environment=assertion,temp-dir=filesystem-enotempty,http-gate=runtime",
                         status)
        self.assertEqual(["listener", "config", "env", "files", "http"], calls)
        self.assertNotIn("private", status)

    def test_restart_and_cleanup_reports_exclude_exception_text(self):
        for error, category in ((AssertionError, "assertion"), (OSError, "filesystem"),
                                (RuntimeError, "runtime"), (TypeError, "unexpected")):
            with self.subTest(category=category):
                with patch.object(server, "stop", side_effect=error("private detail")):
                    self.assertEqual(category, apk_sftp_fixture_status(server.stop))
        self.assertEqual("ok", apk_sftp_fixture_status(lambda: None))


class ApkSftpFixtureDiagnosticsTest(unittest.TestCase):
    def test_setup_failure_retains_safe_cleanup_codes_and_original_stage(self):
        for error, expected in (
            (_ApkSftpFixtureError("login-submit", "http-403"), "login-submit/http-403"),
            (RuntimeError("private setup detail"), "login/RuntimeError"),
        ):
            with self.subTest(expected=expected):
                close = unittest.mock.Mock(side_effect=_ApkSftpCleanupError([
                    "listener=filesystem-ebusy", "temp-dir=filesystem-enotempty",
                ]))
                failure = _setup_failure("login", error, close)
                close.assert_called_once_with()
                with patch(__name__ + ".ApkSftpLifecycle", side_effect=failure):
                    self.assertEqual((None, expected + ";cleanup/listener=filesystem-ebusy,temp-dir=filesystem-enotempty"),
                                     prepare_apk_sftp_lifecycle())

    def test_setup_failure_without_cleanup_error_and_interrupt(self):
        close = unittest.mock.Mock()
        failure = _setup_failure("login", _ApkSftpFixtureError("login-submit", "http-403"), close)
        self.assertEqual("login-submit/http-403", failure.code)
        close.assert_called_once_with()
        interrupt = KeyboardInterrupt()
        close = unittest.mock.Mock(side_effect=_ApkSftpCleanupError(["temp-dir=filesystem-other"]))
        self.assertIs(interrupt, _setup_failure("login", interrupt, close))
        close.assert_called_once_with()


    def test_setup_notice_discards_private_response_and_exception_details(self):
        for status in (401, 403, 503):
            with self.subTest(status=status):
                with self.assertRaises(_ApkSftpFixtureHttpError) as caught:
                    _expect_fixture_status(SimpleNamespace(
                        status_code=status, data=b"not safe to print"
                    ), {200})
                self.assertEqual(f"http-{status}", _fixture_failure_kind(caught.exception))
        self.assertEqual("OSError", _fixture_failure_kind(OSError("not safe to print")))
        self.assertEqual("exception", _fixture_failure_kind(Exception("not safe to print")))

    def test_failed_setup_never_returns_a_lifecycle(self):
        with patch(__name__ + ".ApkSftpLifecycle",
                   side_effect=_ApkSftpFixtureError("start", "http-503")):
            self.assertEqual((None, "start/http-503"), prepare_apk_sftp_lifecycle())

    def test_form_and_submit_status_are_reported_without_response_or_credentials(self):
        def client(form_status, content, submit_status):
            return SimpleNamespace(
                get=lambda *a, **k: SimpleNamespace(status_code=form_status, data=content),
                post=lambda *a, **k: SimpleNamespace(status_code=submit_status, data=b"sensitive mock"),
            )

        for fixture, code in (
            (client(503, b"sensitive mock", 302), "login-form/http-503"),
            (client(200, b"sensitive mock", 302), "login-form/AssertionError"),
            (client(200, b'<input name="_csrf_token" value="synthetic">', 403), "login-submit/http-403"),
            (client(200, b'<input name="_csrf_token" value="synthetic">', 200), "login-submit/http-200"),
        ):
            with self.subTest(code=code):
                with self.assertRaises(_ApkSftpFixtureError) as caught:
                    _fixture_login(fixture, "synthetic", "private detail")
                self.assertEqual(code, str(caught.exception))

    def test_an_actual_login_rotates_csrf_and_preserves_session_identity(self):
        from app import app
        from app.db import ensure_auth_database, get_db
        from app.password_security import hash_password

        with tempfile.TemporaryDirectory() as root, patch.dict(app.config, {
            "DATABASE": str(Path(root) / "auth.sqlite"), "DOCUMENT_ROOT": root,
            "TEST_CSRF_PROTECTION": True,
        }):
            with app.app_context():
                ensure_auth_database()
                db = get_db()
                db.execute(
                    "INSERT INTO user(username,password,display_name,is_admin,is_disabled,auth_version,"
                    "created_at,updated_at) VALUES (?,?,?,1,0,1,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                    ("synthetic", hash_password("disposable fixture password"), "SFTP Fixture"),
                )
                db.commit()
            client = app.test_client()
            self.assertEqual(200, client.get("/auth/login").status_code)
            with client.session_transaction() as before:
                initial = before["_csrf_token"]
            with self.assertRaises(_ApkSftpFixtureError) as caught:
                _fixture_login(client, "synthetic", "incorrect fixture password")
            self.assertEqual("login-submit/http-200", str(caught.exception))
            current = _fixture_login(client, "synthetic", "disposable fixture password")
            self.assertNotEqual(initial, current)
            self.assertEqual(200, client.get("/admin/mini-services/sftp").status_code)
