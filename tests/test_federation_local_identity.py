"""Local federation identity store, profile fields and admin identity UI (no environment)."""
import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from flask import Flask
from werkzeug.security import generate_password_hash

from app import app, app_config_store, db as database
from app import federation_local_identity as identity
from app.federation_store import FederationStore


class LocalIdentityStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.flask = Flask(__name__)
        self.flask.config.update(SECRET_KEY="local-identity-test-secret")
        self.context = self.flask.app_context()
        self.context.push()
        self.addCleanup(self.context.pop)
        patcher = patch.object(
            app_config_store, "settings_path", return_value=self.root / "app-config.json",
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.temp.cleanup()

    def test_peer_id_falls_back_to_hostname(self):
        self.assertEqual(socket.gethostname(), identity.peer_id())

    def test_profile_fields_roundtrip(self):
        identity.save({
            "peer_id": "office-a",
            "label": "Office A",
            "country": "de",
            "public_url": "https://office-a.example/simpleoffice",
            "public_key": "public-key-material",
            "fingerprint": "sha256:test",
        })
        self.assertEqual("office-a", identity.peer_id())
        self.assertEqual("Office A", identity.label())
        self.assertEqual("DE", identity.country())
        self.assertEqual("https://office-a.example/simpleoffice", identity.public_url())
        self.assertEqual("public-key-material", identity.public_key())
        self.assertEqual("sha256:test", identity.fingerprint())
        status = identity.status()
        self.assertEqual("Office A", status["label"])
        self.assertFalse(status["token_configured"])
        self.assertFalse(status["directory_token_configured"])

    def test_country_validation(self):
        for bad in ("D", "DEU", "1A", "A ", "12"):
            with self.subTest(country=bad), self.assertRaises(ValueError):
                identity.validate({"peer_id": "x", "country": bad})
        with self.assertRaises(ValueError) as german:
            identity.validate({"peer_id": "x", "country": "USA"})
        self.assertIn("Profil", str(german.exception))
        with self.assertRaises(ValueError) as english:
            identity.validate({"peer_id": "x", "country": "USA"}, "en")
        self.assertIn("profile", str(english.exception).lower())

    def test_token_roundtrip_and_status_hides_values(self):
        identity.save({"peer_id": "office-a", "token": "shared-secret", "directory_token": "dir-secret"})
        self.assertEqual("shared-secret", identity.shared_token())
        self.assertEqual("dir-secret", identity.directory_token())
        status = identity.status()
        self.assertTrue(status["token_configured"])
        self.assertTrue(status["directory_token_configured"])
        self.assertNotIn("shared-secret", json.dumps(status))
        self.assertNotIn("dir-secret", json.dumps(status))

    def test_empty_token_discards_stored_secret(self):
        identity.save({"peer_id": "office-a", "token": "shared-secret"})
        self.assertTrue(identity.token_configured())
        identity.save({"peer_id": "office-a", "token": ""})
        self.assertFalse(identity.token_configured())
        self.assertEqual("", identity.shared_token())

    def test_clear_token_preserves_other_identity_fields_and_ciphertext(self):
        identity.save({"peer_id": "office-a", "label": "Office A", "token": "shared-secret", "directory_token": "dir-secret"})
        before = app_config_store.section("federation")
        identity.clear_token("directory_token")
        self.assertEqual("", identity.directory_token())
        self.assertFalse(identity.directory_token_configured())
        self.assertEqual("shared-secret", identity.shared_token())
        self.assertEqual(before["token_enc"], app_config_store.section("federation")["token_enc"])
        self.assertEqual("Office A", identity.label())
        self.assertEqual("office-a", identity.peer_id())
        identity.clear_token("directory_token")
        self.assertEqual("", identity.directory_token())
        with self.assertRaises(ValueError):
            identity.clear_token("peer_id")
        self.assertEqual("office-a", identity.peer_id())

    def test_rotate_token_returns_fresh_secret(self):
        first = identity.rotate_token()
        second = identity.rotate_token()
        self.assertNotEqual(first, second)
        self.assertEqual(second, identity.shared_token())
        self.assertTrue(identity.token_configured())


class LocalIdentityAdminTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.root = base / "documents"
        self.saved = {
            key: app.config.get(key)
            for key in ("DATABASE", "DOCUMENT_ROOT", "TESTING", "TEST_CSRF_PROTECTION")
        }
        app.config.update(
            TESTING=True,
            TEST_CSRF_PROTECTION=False,
            DATABASE=str(base / "users.sqlite"),
            DOCUMENT_ROOT=str(self.root),
        )
        self.root.mkdir(parents=True, exist_ok=True)
        patcher = patch.object(
            app_config_store, "settings_path", return_value=base / "app-config.json",
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        with app.app_context():
            database.ensure_auth_database()
            db = database.get_db()
            db.execute(
                "INSERT INTO user(username,password,is_admin,created_at,updated_at) "
                "VALUES (?,?,1,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                ("identity-admin", generate_password_hash("identity-admin-password")),
            )
            db.execute(
                "INSERT INTO user(username,password,is_admin,created_at,updated_at) "
                "VALUES (?,?,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                ("identity-user", generate_password_hash("identity-user-password")),
            )
            db.commit()
        self.client = app.test_client()
        response = self.client.post(
            "/auth/login",
            data={"username": "identity-admin", "password": "identity-admin-password"},
        )
        self.assertLess(response.status_code, 400)
        with self.client.session_transaction() as session:
            session["simpleoffice_language"] = "de"

    def tearDown(self):
        app.config.update(self.saved)
        self.temp.cleanup()

    def test_dashboard_shows_identity_section_without_token_values(self):
        with app.app_context():
            identity.save({"peer_id": "office-a", "token": "hidden-shared"})
        response = self.client.get("/admin/federation/peer-discovery")
        self.assertEqual(200, response.status_code)
        body = response.get_data(as_text=True)
        self.assertIn('id="local-identity"', body)
        self.assertIn("Server-Token", body)
        self.assertIn("Hinterlegt", body)
        self.assertNotIn("hidden-shared", body)

    def test_save_identity_stores_profile_and_token_marker(self):
        response = self.client.post(
            "/admin/federation/peer-discovery/identity",
            data={
                "peer_id": "office-a",
                "label": "Office A",
                "country": "de",
                "public_url": "https://office-a.example/simpleoffice",
                "public_key": "public-key-material",
                "fingerprint": "sha256:test",
                "token": "saved-shared",
                "directory_token": "",
            },
        )
        self.assertEqual(302, response.status_code)
        self.assertIn("#local-identity", response.headers["Location"])
        with app.app_context():
            self.assertEqual("Office A", identity.label())
            self.assertEqual("DE", identity.country())
            self.assertEqual("saved-shared", identity.shared_token())
            self.assertFalse(identity.directory_token_configured())

    def test_background_read_only_assets_cannot_overwrite_saved_identity_feedback(self):
        from werkzeug.http import parse_cookie

        path = "/admin/federation/peer-discovery"
        session_name = app.config["SESSION_COOKIE_NAME"]
        before = self.client.get_cookie(session_name).value
        assets = ("/static/css/app.css", "/static/js/pwa.js", "/service-worker.js")
        # Capture read-only responses using the cookie that was current before
        # form submit; apply responses as if the browser received them late.
        background = app.test_client()
        background.set_cookie(session_name, before)
        in_flight = [background.get(asset) for asset in assets]
        for asset, reply in zip(assets, in_flight):
            self.assertEqual(200, reply.status_code, asset)

        posted = self.client.post(path + "/identity", data={"peer_id": "updated-peer", "token": "synthetic-token"})
        self.assertEqual(302, posted.status_code)
        self.assertIn(session_name, parse_cookie(posted.headers["Set-Cookie"]))
        for reply in in_flight:
            for header in reply.headers.getlist("Set-Cookie"):
                if session_name in (parsed := parse_cookie(header)):
                    self.client.set_cookie(session_name, parsed[session_name])
        landing = self.client.get(posted.headers["Location"])
        self.assertEqual(200, landing.status_code)
        page = landing.get_data(as_text=True)
        self.assertIn('value="updated-peer"', page)
        self.assertIn("Eigene Federation-Identität gespeichert.", page)
        self.assertNotIn("synthetic-token", page)
        self.assertEqual([], [header for reply in in_flight for header in reply.headers.getlist("Set-Cookie")])
        for reply in in_flight:
            reply.close()
        # Ordinary authenticated navigation still refreshes the session.
        revisit = self.client.get(path)
        self.assertIn(session_name, parse_cookie(revisit.headers["Set-Cookie"]))
        self.assertNotIn("Eigene Federation-Identität gespeichert.", revisit.get_data(as_text=True))

    def test_reenter_server_token_preserves_blank_directory_token(self):
        with app.app_context():
            identity.save({"peer_id": "office-a", "token": "old-token", "directory_token": "directory-fixture"})
            old_directory = app_config_store.section("federation")["directory_token_enc"]
        response = self.client.post("/admin/federation/peer-discovery/identity", data={
            "peer_id": "office-a", "token": "replacement-token", "directory_token": "",
        })
        self.assertEqual(302, response.status_code)
        with app.app_context():
            self.assertEqual("replacement-token", identity.shared_token())
            self.assertEqual("directory-fixture", identity.directory_token())
            self.assertEqual(old_directory, app_config_store.section("federation")["directory_token_enc"])

    def test_clear_identity_token_requires_admin_csrf_confirmation_and_known_kind(self):
        path = "/admin/federation/peer-discovery/identity"
        with app.app_context():
            identity.save({"peer_id": "office-a", "label": "Office A", "token": "shared-fixture", "directory_token": "directory-fixture"})
            before = app_config_store.section("federation")
        self.assertIn('name="confirm_clear_token"', self.client.get("/admin/federation/peer-discovery").get_data(as_text=True))
        data = {"identity_action": "clear_token", "token_kind": "token", "confirm_clear_token": "1"}
        user_client = app.test_client()
        user_client.post("/auth/login", data={"username": "identity-user", "password": "identity-user-password"})
        self.assertEqual(403, user_client.post(path, data=data).status_code)
        app.config["TEST_CSRF_PROTECTION"] = True
        self.assertEqual(403, self.client.post(path, data=data).status_code)
        with self.client.session_transaction() as session:
            session["_csrf_token"] = "csrf-clear-fixture"
        data["_csrf_token"] = "csrf-clear-fixture"
        for changes in ({"confirm_clear_token": ""}, {"token_kind": "peer_id"}, {"identity_action": "unknown"}):
            self.assertEqual(302, self.client.post(path, data={**data, **changes}).status_code)
            self.assertEqual(before, app_config_store.section("federation"))
        response = self.client.post(path, data=data)
        self.assertEqual(302, response.status_code)
        with app.app_context():
            self.assertEqual("", identity.shared_token())
            self.assertEqual("directory-fixture", identity.directory_token())
            self.assertEqual("Office A", identity.label())
        after = app_config_store.section("federation")
        self.assertEqual(before["directory_token_enc"], after["directory_token_enc"])
        events = FederationStore(self.root).events(20)
        cleared = [event for event in events if event["action"] == "identity_token_cleared"]
        self.assertEqual(1, len(cleared))
        self.assertEqual("token", cleared[0]["detail"]["token_kind"])
        self.assertNotIn("shared-fixture", json.dumps(events))
        self.assertNotIn("directory-fixture", json.dumps(events))

    def test_save_identity_rejects_bad_country(self):
        response = self.client.post(
            "/admin/federation/peer-discovery/identity",
            data={"peer_id": "office-a", "country": "USA"},
        )
        self.assertEqual(302, response.status_code)
        with app.app_context():
            self.assertEqual("", identity.country())

    def test_rotate_token_shows_secret_once_without_storing_it_in_events(self):
        response = self.client.post("/admin/federation/peer-discovery/identity/rotate-token")
        self.assertEqual(200, response.status_code)
        self.assertEqual("no-store", response.headers["Cache-Control"])
        body = response.get_data(as_text=True)
        with app.app_context():
            fresh = identity.shared_token()
        self.assertTrue(fresh)
        self.assertIn(fresh, body)
        self.assertIn("<svg", body)
        self.assertIn("QR-Code des neuen Federation-Tokens", body)
        events = FederationStore(self.root).events(20)
        self.assertTrue(any(event["action"] == "identity_token_rotated" for event in events))
        self.assertNotIn(fresh, json.dumps(events))

    def test_identity_routes_need_admin(self):
        user_client = app.test_client()
        user_client.post(
            "/auth/login",
            data={"username": "identity-user", "password": "identity-user-password"},
        )
        for path in (
            "/admin/federation/peer-discovery/identity",
            "/admin/federation/peer-discovery/identity/rotate-token",
        ):
            response = user_client.post(path, data={})
            self.assertEqual(403, response.status_code)


if __name__ == "__main__":
    unittest.main()
