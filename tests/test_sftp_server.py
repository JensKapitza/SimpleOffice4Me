import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import socket
import threading

from app.document_store import DocumentStore
from app.settings_store import SettingsStore
from app.virtual_filesystem import VirtualFileSystem

try:
    import paramiko
    from app.sftp_server import RestrictedSFTP, _AuthenticationServer, _BufferedWriteHandle
    from app.ssh_keys import add_key
    from app.rsync_server import RestrictedRsyncSession, parse_rsync_command
except ImportError:  # The production SFTP service is an optional installation.
    paramiko = None


@unittest.skipUnless(paramiko is not None, "install the optional sftp extra to test its adapter")
class SftpVirtualFilesystemTest(unittest.TestCase):
    def test_real_paramiko_transport_reads_writes_and_refuses_shell(self):
        from flask import Flask
        from app.sftp_server import _serve_client
        application = Flask(__name__)
        application.config["DOCUMENT_ROOT"] = str(self.root)
        server_socket, client_socket = socket.socketpair()
        key = paramiko.RSAKey.generate(2048)
        errors = []
        def run():
            try:
                _serve_client(server_socket, key, application)
            except (EOFError, OSError, paramiko.SSHException) as exc:
                errors.append(type(exc).__name__)
        with patch("app.webdav.authenticate_password", return_value={"username": "editor", "scope": "write"}):
            thread = threading.Thread(target=run, daemon=True)
            thread.start()
            transport = paramiko.Transport(client_socket)
            try:
                transport.connect(username="editor", password="test-app-password")
                client = paramiko.SFTPClient.from_transport(transport)
                with client.open("/shared/notes.txt", "rb") as handle:
                    self.assertEqual(b"one", handle.read())
                with client.open("/shared/wire.txt", "wb") as handle:
                    handle.write(b"wire-content")
                self.assertEqual(b"wire-content", (self.root / "shared" / "wire.txt").read_bytes())
                client.posix_rename("/shared/wire.txt", "/shared/notes.txt")
                self.assertEqual(b"wire-content", (self.root / "shared" / "notes.txt").read_bytes())
                channel = transport.open_session()
                with self.assertRaises(paramiko.SSHException):
                    channel.invoke_shell()
                client.close()
            finally:
                transport.close()
                thread.join(timeout=3)
                server_socket.close()
                client_socket.close()
            self.assertFalse(thread.is_alive())
            self.assertEqual([], errors)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "shared").mkdir()
        (self.root / "shared" / "notes.txt").write_bytes(b"one")
        DocumentStore(self.root).scan()
        self.vfs = VirtualFileSystem(self.root, {"admin"})
        self.vfs.set_grants(".", {"reader": "read", "editor": "write"}, "admin")

    def tearDown(self):
        self.temp.cleanup()

    def adapter(self, username, scope="write"):
        server = SimpleNamespace(
            vfs=self.vfs, username=username, identity={"scope": scope},
        )
        return RestrictedSFTP(server)

    def test_directory_listing_failure_releases_android_session_budget(self):
        adapter = RestrictedSFTP(SimpleNamespace(
            vfs=self.vfs, username="reader", identity={"scope": "read"},
            max_open_handles=1, max_buffer_bytes=256 * 512,
        ))
        for failure in (RuntimeError("storage unavailable"), OSError("entry limit"),
                        TypeError("unexpected failure")):
            with self.subTest(failure=type(failure).__name__):
                with patch.object(self.vfs, "entries", side_effect=failure):
                    if isinstance(failure, TypeError):
                        with self.assertRaises(TypeError):
                            adapter.list_folder("/shared")
                    else:
                        self.assertEqual(paramiko.SFTP_FAILURE, adapter.list_folder("/shared"))
                self.assertEqual((0, 0), (adapter._open_handles, adapter._buffered_bytes))
                listing = adapter.list_folder("/shared")
                self.assertEqual(["notes.txt"], [item.filename for item in listing])
                self.assertEqual((1, 256 * 512), (adapter._open_handles, adapter._buffered_bytes))
                self.assertEqual(paramiko.SFTP_FAILURE, adapter.list_folder("/shared"))
                listing.close()
                listing.close()
                self.assertEqual((0, 0), (adapter._open_handles, adapter._buffered_bytes))

    def test_failed_file_open_releases_session_budget(self):
        adapter = RestrictedSFTP(SimpleNamespace(
            vfs=self.vfs, username="editor", identity={"scope": "write"},
            max_bytes=16, max_open_handles=1, max_buffer_bytes=16,
        ))
        for flags, reserved in ((os.O_RDONLY, 3), (os.O_WRONLY, 16)):
            for failure in (TypeError("unexpected failure"), RuntimeError("storage unavailable"),
                            OSError("read failed")):
                with self.subTest(flags=flags, failure=type(failure).__name__):
                    with patch("app.sftp_server._read_document", side_effect=failure):
                        if isinstance(failure, TypeError):
                            with self.assertRaises(TypeError):
                                adapter.open("/shared/notes.txt", flags, None)
                        else:
                            self.assertEqual(paramiko.SFTP_FAILURE,
                                             adapter.open("/shared/notes.txt", flags, None))
                    self.assertEqual((0, 0), (adapter._open_handles, adapter._buffered_bytes))
                    handle = adapter.open("/shared/notes.txt", flags, None)
                    self.assertEqual((1, reserved), (adapter._open_handles, adapter._buffered_bytes))
                    self.assertEqual(paramiko.SFTP_FAILURE,
                                     adapter.open("/shared/notes.txt", flags, None))
                    handle.close()
                    handle.close()
                    self.assertEqual((0, 0), (adapter._open_handles, adapter._buffered_bytes))
                    self.assertEqual(b"one", (self.root / "shared" / "notes.txt").read_bytes())

    def test_read_role_can_list_and_read_but_not_open_for_writing(self):
        adapter = self.adapter("reader")
        self.assertEqual(["shared"], [item.filename for item in adapter.list_folder("/")])
        handle = adapter.open("/shared/notes.txt", os.O_RDONLY, None)
        self.assertEqual(b"one", handle.read(0, 20))
        self.assertEqual(
            paramiko.SFTP_PERMISSION_DENIED,
            adapter.open("/shared/notes.txt", os.O_WRONLY | os.O_TRUNC, None),
        )

    def test_editor_write_is_versioned_and_guarded_against_lost_updates(self):
        first = _BufferedWriteHandle(
            self.vfs, "sftp:editor", "/shared/notes.txt", os.O_WRONLY | os.O_TRUNC,
        )
        second = _BufferedWriteHandle(
            self.vfs, "sftp:editor", "/shared/notes.txt", os.O_WRONLY | os.O_TRUNC,
        )
        self.assertEqual(paramiko.SFTP_OK, first.write(0, b"two"))
        self.assertEqual(paramiko.SFTP_OK, first.commit())
        self.assertEqual(paramiko.SFTP_OK, second.write(0, b"stale"))
        self.assertEqual(paramiko.SFTP_FAILURE, second.commit())
        self.assertEqual(b"two", (self.root / "shared" / "notes.txt").read_bytes())

    def test_truncate_is_versioned_and_zero_extends(self):
        adapter = self.adapter("editor")
        self.assertEqual(paramiko.SFTP_OK, adapter.chattr("/shared/notes.txt", SimpleNamespace(st_size=5)))
        self.assertEqual(b"one\0\0", (self.root / "shared" / "notes.txt").read_bytes())
        self.assertEqual(paramiko.SFTP_OK, adapter.chattr("/shared/notes.txt", SimpleNamespace(st_size=1)))
        self.assertEqual(b"o", (self.root / "shared" / "notes.txt").read_bytes())

    def test_freefilesync_timestamp_and_atomic_temp_file_sequence(self):
        adapter = self.adapter("editor")
        temporary = "/shared/report.txt.ffs_tmp"
        handle = adapter.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, None)
        self.assertEqual(paramiko.SFTP_OK, handle.write(0, b"office"))
        self.assertEqual(paramiko.SFTP_OK, handle.commit())
        timestamp = 1_700_000_000
        self.assertEqual(
            paramiko.SFTP_OK,
            adapter.chattr(temporary, SimpleNamespace(st_size=None, st_atime=timestamp, st_mtime=timestamp)),
        )
        self.assertEqual(paramiko.SFTP_OK, adapter.rename(temporary, "/shared/report.txt"))
        self.assertEqual(b"office", (self.root / "shared" / "report.txt").read_bytes())
        self.assertEqual(timestamp, int((self.root / "shared" / "report.txt").stat().st_mtime))

    def test_goodsync_control_folder_and_replace_sequence(self):
        adapter = self.adapter("editor")
        self.assertEqual(paramiko.SFTP_OK, adapter.mkdir("/shared/_gsdata_", None))
        state = adapter.open(
            "/shared/_gsdata_/job-state.tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, None,
        )
        self.assertEqual(paramiko.SFTP_OK, state.write(0, b"state"))
        self.assertEqual(paramiko.SFTP_OK, state.commit())
        self.assertEqual(
            paramiko.SFTP_OK,
            adapter.posix_rename("/shared/_gsdata_/job-state.tmp", "/shared/notes.txt"),
        )
        self.assertEqual(b"state", (self.root / "shared" / "notes.txt").read_bytes())

    def test_posix_rename_replaces_destination_and_keeps_it_recoverable(self):
        (self.root / "shared" / "incoming.txt").write_bytes(b"replacement")
        DocumentStore(self.root).scan()
        adapter = self.adapter("editor")
        self.assertEqual(
            paramiko.SFTP_OK,
            adapter.posix_rename("/shared/incoming.txt", "/shared/notes.txt"),
        )
        self.assertEqual(b"replacement", (self.root / "shared" / "notes.txt").read_bytes())
        self.assertFalse((self.root / "shared" / "incoming.txt").exists())

    def test_public_key_authentication_and_shell_requests(self):
        from flask import Flask
        app = Flask(__name__)
        app.config["DOCUMENT_ROOT"] = str(self.root)
        key = paramiko.RSAKey.generate(2048)
        add_key(
            self.root, "editor", f"{key.get_name()} {key.get_base64()}",
            label="Test", scope="write", expires_days=30, actor="editor",
        )
        server = _AuthenticationServer(app)
        self.assertEqual(paramiko.AUTH_SUCCESSFUL, server.check_auth_publickey("editor", key))
        self.assertEqual("publickey", server.get_allowed_auths("editor").split(",")[0])
        self.assertFalse(server.check_channel_shell_request(None))
        self.assertFalse(server.check_channel_exec_request(None, b"id"))
        self.assertFalse(server.check_port_forward_request("127.0.0.1", 80))

    def test_password_authentication_can_be_disabled_without_blocking_keys(self):
        from flask import Flask
        app = Flask(__name__)
        app.config["DOCUMENT_ROOT"] = str(self.root)
        server = _AuthenticationServer(app)
        with patch.dict(os.environ, {"SIMPLEOFFICE_SFTP_PASSWORD_AUTH": "false"}), \
                patch("app.webdav.authenticate_password") as authenticate:
            self.assertEqual("publickey", server.get_allowed_auths("editor"))
            self.assertEqual(
                paramiko.AUTH_FAILED,
                server.check_auth_password("editor", "app-password"),
            )
        authenticate.assert_not_called()

    def test_rsync_command_parser_accepts_protocol_but_rejects_shell(self):
        request = parse_rsync_command(b"rsync --server --sender -logDtpre.iLsfxCIvu . /shared/")
        self.assertTrue(request.sender)
        self.assertEqual("/shared", request.virtual_path)
        for command in (
            b"id", b"rsync --server -e sh . /shared", b"rsync --server --daemon . /shared",
            b"rsync --server -r . ../../etc",
        ):
            with self.assertRaises(ValueError):
                parse_rsync_command(command)

    def test_rsync_staging_commit_uses_vfs_versions_and_acl(self):
        from flask import Flask
        app = Flask(__name__)
        app.config.update(DOCUMENT_ROOT=str(self.root), WEBDAV_UPLOAD_SCAN=False)
        server = SimpleNamespace(
            vfs=self.vfs, username="editor", identity={"scope": "write"}, app=app,
        )
        request = parse_rsync_command("rsync --server -logDtpre.iLsfxCIvu --delete . /shared/")
        channel = SimpleNamespace()
        session = RestrictedRsyncSession(server, channel, request)
        with tempfile.TemporaryDirectory() as temporary:
            staging = Path(temporary)
            initial = session._materialize("/shared", staging)
            (staging / "notes.txt").write_bytes(b"changed")
            (staging / "new.txt").write_bytes(b"new")
            session._commit(staging, initial)
        self.assertEqual(b"changed", (self.root / "shared" / "notes.txt").read_bytes())
        self.assertEqual(b"new", (self.root / "shared" / "new.txt").read_bytes())
        versions = DocumentStore(self.root).content_recovery_versions(
            DocumentStore(self.root).get_document(self.root / "shared" / "notes.txt")["document_id"]
        )
        self.assertTrue(versions)

    def test_rsync_size_limit_checks_entry_size_before_reading_file(self):
        from flask import Flask

        server = SimpleNamespace(
            vfs=self.vfs, username="editor", identity={"scope": "read"},
            app=Flask(__name__),
        )
        request = parse_rsync_command(
            "rsync --server --sender -logDtpre.iLsfxCIvu . /shared/",
        )
        session = RestrictedRsyncSession(server, SimpleNamespace(), request)
        session.max_bytes = 2
        with tempfile.TemporaryDirectory() as temporary, patch.object(
            self.vfs, "read_bytes", wraps=self.vfs.read_bytes,
        ) as read_bytes:
            with self.assertRaisesRegex(RuntimeError, "staging limit"):
                session._materialize("/shared", Path(temporary))
        read_bytes.assert_not_called()

    def test_rsync_file_count_limit_checks_before_reading_file(self):
        from flask import Flask

        server = SimpleNamespace(
            vfs=self.vfs, username="editor", identity={"scope": "read"},
            app=Flask(__name__),
        )
        request = parse_rsync_command(
            "rsync --server --sender -logDtpre.iLsfxCIvu . /shared/",
        )
        session = RestrictedRsyncSession(server, SimpleNamespace(), request)
        session.max_files = 0
        with tempfile.TemporaryDirectory() as temporary, patch.object(
            self.vfs, "read_bytes", wraps=self.vfs.read_bytes,
        ) as read_bytes:
            with self.assertRaisesRegex(RuntimeError, "staging limit"):
                session._materialize("/shared", Path(temporary))
        read_bytes.assert_not_called()

    def test_rsync_session_uses_persisted_timeout_over_legacy_environment(self):
        from flask import Flask

        SettingsStore(self.root).save(
            {
                "network": {
                    "rsync_timeout_seconds": 480,
                    "rsync_max_bytes": 512 * 1024 * 1024,
                    "rsync_max_files": 400,
                },
            },
            "admin",
        )
        server = SimpleNamespace(
            vfs=self.vfs, username="reader", identity={"scope": "read"},
            app=Flask(__name__),
        )
        request = parse_rsync_command(
            "rsync --server --sender -logDtpre.iLsfxCIvu . /shared/",
        )
        with patch.dict(os.environ, {
            "SIMPLEOFFICE_RSYNC_TIMEOUT": "7200",
            "SIMPLEOFFICE_RSYNC_MAX_BYTES": str(2 * 1024 * 1024 * 1024),
            "SIMPLEOFFICE_RSYNC_MAX_FILES": str(100000),
        }):
            session = RestrictedRsyncSession(server, SimpleNamespace(), request)
        self.assertEqual(480, session.timeout)
        self.assertEqual(512 * 1024 * 1024, session.max_bytes)
        self.assertEqual(400, session.max_files)

    def test_rsync_timeout_terminates_then_kills_child_before_staging_cleanup(self):
        from flask import Flask

        class TimedOutChild:
            def __init__(self):
                self.pid = 12345
                self.returncode = None
                self.terminated = False
                self.killed = False
                self.stdin = io.BytesIO()
                self.stdout = io.BytesIO()
                self.stderr = io.BytesIO()

            def poll(self):
                return self.returncode

            def wait(self, timeout=None):
                if self.returncode is None:
                    raise subprocess.TimeoutExpired(["rsync"], timeout)
                return self.returncode

            def terminate(self):
                self.terminated = True

            def kill(self):
                self.killed = True
                self.returncode = -9

        server = SimpleNamespace(
            vfs=self.vfs, username="reader", identity={"scope": "read"},
            app=Flask(__name__),
        )
        request = parse_rsync_command(
            "rsync --server --sender -logDtpre.iLsfxCIvu . /shared/",
        )
        channel = Mock()
        channel.recv.return_value = b""
        process = TimedOutChild()
        session = RestrictedRsyncSession(server, channel, request)
        with patch.object(session, "_materialize", return_value={}), patch(
            "app.rsync_server.shutil.which", return_value="/usr/bin/rsync",
        ), patch("app.rsync_server.subprocess.Popen", return_value=process):
            session.run()

        self.assertTrue(process.terminated)
        self.assertTrue(process.killed)
        channel.send_exit_status.assert_called_once_with(1)
        channel.close.assert_called_once()

    def test_rsync_receiver_is_denied_for_read_only_key(self):
        from flask import Flask
        app = Flask(__name__)
        app.config["DOCUMENT_ROOT"] = str(self.root)
        server = _AuthenticationServer(app)
        server.username = "reader"
        server.identity = {"scope": "read"}
        server.vfs = self.vfs
        with unittest.mock.patch.dict(os.environ, {"SIMPLEOFFICE_RSYNC_ENABLED": "true"}):
            self.assertFalse(server.check_channel_exec_request(
                SimpleNamespace(), b"rsync --server -logDtpre.iLsfxCIvu . /shared/",
            ))


if __name__ == "__main__":
    unittest.main()
