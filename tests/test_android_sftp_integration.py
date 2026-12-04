"""Exercise the Android adapter and client against the real shared SFTP engine."""
import os
import socket
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from flask import Flask

from app import android_sftp_import as importer, android_sftp_server as server, sftp_service
from app.document_store import DocumentStore
from app.ssh_keys import add_key
from app.virtual_filesystem import VirtualFileSystem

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
            for unsafe in ({"bind": "0.0.0.0"}, {"bind": "::"}, {"mode": "system"}, {"port": 22}):
                with self.subTest(unsafe=unsafe), self.assertRaises(ValueError):
                    sftp_service.validate({**sftp_service.DEFAULTS, **unsafe})


if __name__ == "__main__":
    unittest.main()


class ApkSftpLifecycle:
    """Disposable APK fixture; Java drives the real Activity into the background."""

    def __init__(self):
        from app import app
        from app.db import ensure_auth_database, get_db
        from app.password_security import hash_password
        import re

        self.temp = tempfile.TemporaryDirectory()
        self.previous = {key: app.config.get(key) for key in ("DATABASE", "DOCUMENT_ROOT")}
        self.app = app
        self.configuration = patch.dict(os.environ, {
            "SIMPLEOFFICE_MINI_SERVICES_CONFIG": str(Path(self.temp.name) / "mini-services.json"),
        })
        try:
            self.configuration.start()
            app.config.update(DATABASE=str(Path(self.temp.name) / "auth.sqlite"),
                              DOCUMENT_ROOT=str(Path(self.temp.name) / "archive"))
            with app.app_context():
                ensure_auth_database()
                db = get_db()
                db.execute(
                    "INSERT INTO user(username,password,display_name,is_admin,is_disabled,auth_version,"
                    "created_at,updated_at) VALUES (?,?,?,1,0,1,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                    ("sftp-acceptance", hash_password("disposable-android-fixture"), "SFTP Fixture"),
                )
                db.commit()

            self.client = app.test_client()
            token = re.search(rb'name="_csrf_token" value="([^"]+)"', self.client.get("/auth/login").data)
            assert token is not None, "login form lacks CSRF token"
            login = self.client.post("/auth/login", data={
                "username": "sftp-acceptance", "password": "disposable-android-fixture",
                "_csrf_token": token.group(1).decode(),
            })
            assert login.status_code in {302, 303}, "fixture account could not sign in"
            with self.client.session_transaction() as browser_session:
                self.token = browser_session["_csrf_token"]
            assert self.client.get("/admin/mini-services/sftp").status_code == 200
            assert self.client.post("/api/mini-services/sftp/start").status_code == 403
            with socket.socket() as candidate:
                candidate.bind(("127.0.0.1", 0))
                self.port = candidate.getsockname()[1]
            response = self.client.post("/api/mini-services/sftp/settings",
                                        json={"enabled": True, "port": self.port},
                                        headers={"X-CSRF-Token": self.token})
            assert response.status_code == 200, "saving through Mini Services failed"
            self._assert_stopped()
            self.fingerprint = self._start()
        except BaseException:
            self.close()
            raise

    def _start(self):
        response = self.client.post("/api/mini-services/sftp/start",
                                    headers={"X-CSRF-Token": self.token})
        assert response.status_code == 200, "starting through Mini Services failed"
        data = response.get_json()
        assert data["state"] == "running" and data["host_fingerprint"].startswith("SHA256:")
        return data["host_fingerprint"]

    def _assert_stopped(self):
        assert sftp_service.status()["state"] == "stopped", "unexpected background SFTP listener"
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

    def close(self):
        server.stop()
        self.app.config.update(self.previous)
        self.configuration.stop()
        self.temp.cleanup()
