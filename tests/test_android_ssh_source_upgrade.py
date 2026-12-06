"""Existing SSH source records can acquire Android settings without a transfer."""
import base64
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import app
from app.db import ensure_auth_database, get_db
from app.document_store import DocumentStore


def _fingerprint(value: bytes) -> str:
    return "SHA256:" + base64.b64encode(hashlib.sha256(value).digest()).decode().rstrip("=")


class AndroidSshSourceUpgradeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        config = patch.dict(app.config, {"DATABASE": str(root / "auth.sqlite"), "DOCUMENT_ROOT": str(root / "docs"),
                                         "TESTING": True, "TEST_CSRF_PROTECTION": True})
        config.start()
        self.addCleanup(config.stop)
        android = patch("app.documents_routes_ssh.on_android", return_value=True)
        self.android = android.start()
        self.addCleanup(android.stop)
        with app.app_context():
            ensure_auth_database()
            db = get_db()
            self.users = {}
            for name, admin in (("admin", 1), ("viewer", 0)):
                cursor = db.execute(
                    "INSERT INTO user(username,password,display_name,is_admin,is_disabled,auth_version,"
                    "created_at,updated_at) VALUES (?,?,?, ?,0,1,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                    (name, "disabled-for-password-tests", name, admin),
                )
                self.users[name] = cursor.lastrowid
            db.commit()
        self.store = DocumentStore(root / "docs")
        self.source = self.store.register_ssh_source("Known source", "office.test", "reader",
                                                     "/photos", "/private/desktop-key", "admin")
        with patch.object(DocumentStore, "_sync_rsync_source", return_value=2):
            self.store.sync_ssh_source(self.source["source_id"], "admin")
        self.original = self.store.ssh_sources()[0]
        self.path = f"/documents/sources/ssh/{self.source['source_id']}/android-setup"

    def client(self, name):
        client = app.test_client()
        with client.session_transaction() as session:
            session.update(user_id=self.users[name], auth_version=1, _csrf_token="A" * 40,
                           simpleoffice_language="en")
        return client

    def test_explicit_config_keeps_history_and_never_touches_remote(self):
        browser = self.client("admin")
        page = browser.get("/documents/sources/ssh")
        self.assertIn(b"Set up Android SFTP", page.data)
        self.assertNotIn(f'action="{self.path.removesuffix("android-setup")}sync"'.encode(), page.data)
        with patch("app.android_sftp_import.download_source") as download:
            guessed = browser.post(self.path, data={"_csrf_token": "A" * 40, "port": "2222", "host_fingerprint": ""})
            self.assertEqual(guessed.status_code, 302)
            self.assertEqual(self.store.ssh_sources(), [self.original])
            form = {"_csrf_token": "A" * 40, "port": "2222", "host_fingerprint": _fingerprint(b"known server")}
            self.assertEqual(browser.post(self.path, data=form).status_code, 302)
            self.assertEqual(browser.post(self.path, data=form).status_code, 302)
            self.assertEqual(browser.post(self.path, data={**form, "host_fingerprint": _fingerprint(b"different")}).status_code, 302)
            download.assert_not_called()
        self.assertEqual(self.store.ssh_sources(),
                         [{**self.original, "port": 2222, "host_fingerprint": form["host_fingerprint"]}])
        self.assertIn(f'action="{self.path.removesuffix("android-setup")}sync"'.encode(), browser.get("/documents/sources/ssh").data)

    def test_route_requires_admin_csrf_and_android(self):
        form = {"port": "2222", "host_fingerprint": _fingerprint(b"known server")}
        self.assertEqual(self.client("admin").post(self.path, data=form).status_code, 403)
        form["_csrf_token"] = "A" * 40
        self.assertEqual(self.client("viewer").post(self.path, data=form).status_code, 403)
        self.android.return_value = False
        self.assertEqual(self.client("admin").post(self.path, data=form).status_code, 404)
        self.assertEqual(self.store.ssh_sources(), [self.original])
