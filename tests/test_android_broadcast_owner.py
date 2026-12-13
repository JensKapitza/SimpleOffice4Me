"""The native audio owner snapshot must not turn a remote/browser caller into a local owner."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from flask import Flask

from app import android_auth, auth, db
from app.security_controls import protect_browser_mutation


class _NativeOwnerFixture:
    root = "http://127.0.0.1:8765"
    native = {"X-SimpleOffice-Android-Token": "n" * 64}

    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.app = Flask(__name__)
        self.app.config.update(TESTING=True, TEST_CSRF_PROTECTION=True, SECRET_KEY="synthetic-owner-test",
                               DATABASE=str(Path(home) / "database.sqlite"), DOCUMENT_ROOT=str(Path(home) / "root"))
        db.init_app(self.app)
        self.app.register_blueprint(auth.bp)
        self.app.register_blueprint(android_auth.bp)
        self.app.before_request(protect_browser_mutation)
        with self.app.app_context():
            db.ensure_auth_database()
        self.enterContext(patch.dict("os.environ", {"SIMPLEOFFICE_ANDROID": "1",
            "SIMPLEOFFICE_ANDROID_BOOTSTRAP_TOKEN": "n" * 64, "SIMPLEOFFICE_ANDROID_ACCOUNT": "owner@example.test"}))

    def sign_in(self, client):
        challenge = client.get("/auth/android/challenge", headers=self.native, base_url=self.root)
        self.assertEqual(200, challenge.status_code)
        headers = {**self.native, "X-CSRF-Token": challenge.json["csrf_token"]}
        boot = client.post("/auth/android/bootstrap", headers=headers, json={}, base_url=self.root)
        self.assertEqual(200, boot.status_code)
        # Native bootstrap rotates CSRF when it binds the logged-in user.
        with client.session_transaction(base_url=self.root) as current:
            headers["X-CSRF-Token"] = current["_csrf_token"]
        return headers

    def request_owner(self, client, headers, **options):
        return client.post(self.route, headers=headers, base_url=options.pop("base_url", self.root), **options)

class BroadcastOwnerTest(_NativeOwnerFixture, unittest.TestCase):
    route = "/auth/android/audio-owner"

    def test_owner_is_stable_across_native_relogin_but_generation_changes(self):
        first, second = self.app.test_client(), self.app.test_client()
        one = self.request_owner(first, self.sign_in(first))
        two = self.request_owner(second, self.sign_in(second))
        self.assertEqual((200, 200), (one.status_code, two.status_code))
        self.assertEqual(one.json["owner"], two.json["owner"])
        self.assertNotEqual(one.json["generation"], two.json["generation"])
        self.assertEqual({"owner", "generation"}, set(one.json))
        self.assertEqual("private, no-store", one.headers["Cache-Control"])
        self.assertNotIn("owner@", one.get_data(as_text=True))

    def test_only_direct_native_current_admin_and_no_request_body(self):
        client = self.app.test_client()
        headers = self.sign_in(client)
        cases = (
            ({**headers, "X-CSRF-Token": "wrong"}, {}),
            ({"X-CSRF-Token": headers["X-CSRF-Token"]}, {}),
            ({**headers, "X-Forwarded-Prefix": "/"}, {}),
            ({**headers, "Forwarded": "for=127.0.0.1"}, {}),
            (headers, {"environ_overrides": {"REMOTE_ADDR": "192.168.11.9"}}),
        )
        for changed, opts in cases:
            with self.subTest(opts=opts, keys=sorted(changed)):
                self.assertEqual(403, self.request_owner(client, changed, **opts).status_code)
        self.assertEqual(400, self.request_owner(client, headers, json={"owner": "self-selected"}).status_code)
        with patch.dict("os.environ", {"SIMPLEOFFICE_ANDROID": "0"}):
            self.assertEqual(404, self.request_owner(client, headers).status_code)
        with self.app.app_context():
            connection = db.get_db()
            connection.execute("UPDATE user SET is_admin = 0")
            connection.commit()
        self.assertEqual(403, self.request_owner(client, headers).status_code)


class FolderImportOwnerTest(_NativeOwnerFixture, unittest.TestCase):
    route = "/auth/android/folder-import-owner"

    def test_cold_login_preserves_owner_without_preserving_csrf(self):
        first, second = self.app.test_client(), self.app.test_client()
        first_headers, second_headers = self.sign_in(first), self.sign_in(second)
        self.assertNotEqual(first_headers["X-CSRF-Token"], second_headers["X-CSRF-Token"])
        one = self.request_owner(first, first_headers)
        two = self.request_owner(second, second_headers)
        self.assertEqual((200, 200), (one.status_code, two.status_code))
        self.assertEqual(one.json, two.json)
        self.assertEqual({"owner"}, set(one.json))
        self.assertEqual("private, no-store", one.headers["Cache-Control"])
        self.assertEqual(403, self.request_owner(second, first_headers).status_code)

    def test_foreign_or_revoked_session_gets_no_old_owner(self):
        first = self.app.test_client()
        headers = self.sign_in(first)
        initial = self.request_owner(first, headers)
        self.assertEqual(200, initial.status_code)
        with patch.dict("os.environ", {"SIMPLEOFFICE_ANDROID_ACCOUNT": "different@example.test"}):
            self.assertEqual(403, self.request_owner(first, headers).status_code)
            second = self.app.test_client()
            different = self.request_owner(second, self.sign_in(second))
            self.assertEqual(200, different.status_code)
            self.assertNotEqual(initial.json, different.json)
        with self.app.app_context():
            connection = db.get_db()
            connection.execute("UPDATE user SET is_admin = 0, auth_version = auth_version + 1")
            connection.commit()
        self.assertNotEqual(200, self.request_owner(first, headers).status_code)
        third = self.app.test_client()
        renewed = self.request_owner(third, self.sign_in(third))
        self.assertEqual(200, renewed.status_code)
        self.assertNotEqual(initial.json, renewed.json)

    def test_no_owner_without_direct_native_authentication(self):
        client = self.app.test_client()
        headers = self.sign_in(client)
        self.assertEqual(403, self.request_owner(client, {"X-CSRF-Token": headers["X-CSRF-Token"]}).status_code)
        self.assertEqual(403, self.request_owner(client, {**headers, "Forwarded": "for=127.0.0.1"}).status_code)
        self.assertEqual(400, self.request_owner(client, headers, json={"owner": "self-selected"}).status_code)
