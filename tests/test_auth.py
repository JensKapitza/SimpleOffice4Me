import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import (
    MIB,
    app,
    configured_upload_limit_bytes,
    configured_webdav_quarantine_bytes,
    configured_webdav_quota_bytes,
    configured_webdav_upload_scan,
    google_oauth_credentials,
)
from app import app_config_store
from app import auth
from app import db as database
from app.secret_key import load_or_create_secret_key
from app.settings_store import SettingsStore


class _Response:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return json.dumps(self.payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class AuthTest(unittest.TestCase):
    def test_local_session_key_is_strong_persistent_and_private(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {}, clear=True):
            key_file = Path(temp) / "instance" / "session-secret"
            first = load_or_create_secret_key(key_file)
            second = load_or_create_secret_key(key_file)

            self.assertEqual(first, second)
            self.assertGreaterEqual(len(first), 64)
            self.assertEqual(first, key_file.read_text(encoding="utf-8").strip())
            if os.name == "posix":
                self.assertEqual(0, stat.S_IMODE(key_file.stat().st_mode) & 0o077)

    def test_environment_key_is_migrated_once_into_mandatory_file(self):
        legacy_key = "managed-key-that-is-long-enough-for-migration"
        with tempfile.TemporaryDirectory() as temp, patch.dict(
            os.environ, {"SIMPLEOFFICE_SECRET_KEY": legacy_key}, clear=True
        ):
            key_file = Path(temp) / "session-secret"
            self.assertEqual(legacy_key, load_or_create_secret_key(key_file))
            self.assertTrue(key_file.is_file())
            self.assertEqual(legacy_key, key_file.read_text(encoding="utf-8").strip())
            if os.name == "posix":
                self.assertEqual(0, stat.S_IMODE(key_file.stat().st_mode) & 0o077)

            # The persisted file becomes authoritative. A later environment
            # change must never silently invalidate sessions or encrypted data.
            os.environ["SIMPLEOFFICE_SECRET_KEY"] = "different-key-that-must-never-win-over-the-file"
            self.assertEqual(legacy_key, load_or_create_secret_key(key_file))

    def test_invalid_environment_key_is_not_persisted(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(
            os.environ, {"SIMPLEOFFICE_SECRET_KEY": "too-short"}, clear=True
        ):
            key_file = Path(temp) / "session-secret"
            with self.assertRaisesRegex(RuntimeError, "shorter"):
                load_or_create_secret_key(key_file)
            self.assertFalse(key_file.exists())

    def test_invalid_persisted_session_key_is_not_replaced(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {}, clear=True):
            key_file = Path(temp) / "session-secret"
            key_file.write_text("too-short\n", encoding="utf-8")
            if os.name == "posix":
                key_file.chmod(0o600)
            with self.assertRaisesRegex(RuntimeError, "shorter"):
                load_or_create_secret_key(key_file)
            self.assertEqual("too-short\n", key_file.read_text(encoding="utf-8"))

    def test_upload_limit_comes_from_settings_file_not_environment(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store = SettingsStore(root)
            self.assertEqual(512 * MIB, configured_upload_limit_bytes(root))
            store.save({"media": {"upload_limit_mib": 1024}}, "auth-test")
            self.assertEqual(1024 * MIB, configured_upload_limit_bytes(root))
            with patch.dict("os.environ", {"SIMPLEOFFICE_MAX_UPLOAD_MIB": "2048"}, clear=True):
                self.assertEqual(1024 * MIB, configured_upload_limit_bytes(root))
            self.assertEqual(512 * MIB, configured_upload_limit_bytes())
            store.save({"media": {"upload_limit_mib": 0}}, "auth-test")
            self.assertEqual(512 * MIB, configured_upload_limit_bytes(root))

    def test_webdav_quota_comes_from_settings_file_not_environment(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store = SettingsStore(root)
            self.assertEqual(0, configured_webdav_quota_bytes(root))
            store.save({"network": {"webdav_quota_mib": 2048}}, "auth-test")
            self.assertEqual(2048 * MIB, configured_webdav_quota_bytes(root))
            with patch.dict("os.environ", {"SIMPLEOFFICE_WEBDAV_QUOTA_MIB": "1024"}, clear=True):
                self.assertEqual(2048 * MIB, configured_webdav_quota_bytes(root))
            self.assertEqual(0, configured_webdav_quota_bytes())

    def test_webdav_clamav_is_opt_in_from_settings_file_not_environment(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store = SettingsStore(root)
            self.assertFalse(configured_webdav_upload_scan(root))
            store.save({"network": {"webdav_clamav_enabled": True}}, "auth-test")
            self.assertTrue(configured_webdav_upload_scan(root))
            with patch.dict("os.environ", {"SIMPLEOFFICE_WEBDAV_CLAMAV": "0"}, clear=True):
                self.assertTrue(configured_webdav_upload_scan(root))
            self.assertFalse(configured_webdav_upload_scan())

    def test_webdav_quarantine_capacity_is_bounded_from_settings_file(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store = SettingsStore(root)
            store.save({"network": {"webdav_quarantine_mib": 2048}}, "auth-test")
            self.assertEqual(2048 * MIB, configured_webdav_quarantine_bytes(root))
            with patch.dict("os.environ", {"SIMPLEOFFICE_WEBDAV_QUARANTINE_MIB": "1"}, clear=True):
                self.assertEqual(2048 * MIB, configured_webdav_quarantine_bytes(root))
            for raw in ("invalid", 0, 999999999):
                path = root / ".simpleoffice-meta" / "settings.json"
                path.write_text(json.dumps({"network": {"webdav_quarantine_mib": raw}}), encoding="utf-8")
                with self.subTest(raw=raw):
                    self.assertEqual(1024 * MIB, configured_webdav_quarantine_bytes(root))

    def test_google_web_oauth_json_is_loaded_from_protected_file(self):
        with tempfile.TemporaryDirectory() as temp:
            credentials_file = Path(temp) / "google-client.json"
            credentials_file.write_text(json.dumps({"web": {"client_id": "json-client", "client_secret": "json-secret", "redirect_uris": ["https://office.example.test/auth/google/callback"]}}), encoding="utf-8")
            with patch.object(
                app_config_store, "settings_path",
                return_value=Path(temp) / "app-config.json",
            ):
                app_config_store.put("marketplace", {"google_credentials_file": str(credentials_file)})
                self.assertEqual(("json-client", "json-secret"), google_oauth_credentials())

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.saved = {key: app.config.get(key) for key in ("DATABASE", "DOCUMENT_ROOT", "GOOGLE_OAUTH_REDIRECT_URI", "GOOGLE_OAUTH_REDIRECT_URIS", "MAX_CONTENT_LENGTH", "TESTING")}
        app.config.update(TESTING=True, DATABASE=str(Path(self.temp.name) / "auth.sqlite"), DOCUMENT_ROOT=str(Path(self.temp.name) / "documents"), GOOGLE_OAUTH_REDIRECT_URI="https://example.test/auth/google/callback", GOOGLE_OAUTH_REDIRECT_URIS=())
        patcher = patch.object(
            app_config_store, "settings_path",
            return_value=Path(self.temp.name) / "app-config.json",
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        with app.app_context():
            database.ensure_auth_database()
            app_config_store.put("marketplace", {"google_client_id": "test.apps.googleusercontent.com"})
            app_config_store.put_secret("marketplace", "google_client_secret", "secret")
        self.client = app.test_client()

    def tearDown(self):
        app.config.update(self.saved)
        self.temp.cleanup()

    def test_responses_expose_request_duration_for_slow_request_diagnosis(self):
        response = self.client.get("/auth/login")
        self.assertRegex(response.headers.get("Server-Timing", ""), r"^app;dur=\d+\.\d$")
        self.assertTrue(response.headers.get("X-Request-ID"))

    def test_google_json_callback_is_used_when_request_url_is_not_configured(self):
        app.config.update(GOOGLE_OAUTH_REDIRECT_URI="", GOOGLE_OAUTH_REDIRECT_URIS=("https://office.example.test/auth/google/callback",))
        with app.test_request_context("/auth/google", base_url="http://127.0.0.1:8080"):
            self.assertEqual("https://office.example.test/auth/google/callback", auth._google_config()["redirect_uri"])

    def test_oversized_request_returns_413_with_configured_limit(self):
        app.config["MAX_CONTENT_LENGTH"] = 64
        response = self.client.post(
            "/auth/register",
            data={"username": "j" * 100, "password": "sicheres-passwort"},
        )
        self.assertEqual(413, response.status_code)
        self.assertIn("Upload-Limit", response.get_data(as_text=True))

    def test_local_registration_and_google_registration(self):
        response = self.client.post("/auth/register", data={"username": "jens", "password": "sicheres-passwort"})
        self.assertEqual(302, response.status_code)
        self.assertEqual(302, self.client.post("/auth/login", data={"username": "jens", "password": "sicheres-passwort"}).status_code)

        start = self.client.get("/auth/google")
        self.assertEqual(302, start.status_code)
        with self.client.session_transaction() as session:
            state = session["google_oauth_state"]
        responses = iter([
            {"access_token": "access"},
            {"sub": "google-subject", "email": "jens@example.test", "name": "Jens Google", "email_verified": True},
        ])
        with patch.object(auth, "_google_json_request", side_effect=lambda *args, **kwargs: next(responses)), patch.object(auth, "sync_google_account", return_value={"contacts": 0, "events": 0, "calendars": 0}):
            callback = self.client.get(f"/auth/google/callback?code=code&state={state}")
        self.assertEqual(302, callback.status_code)
        with app.app_context():
            identity = database.get_db().execute("SELECT provider, subject, email FROM oauth_identity").fetchone()
            profile = database.get_db().execute("SELECT display_name, email FROM user WHERE username = ?", ("jens-2",)).fetchone()
            oauth_token = database.get_db().execute("SELECT access_token, refresh_token FROM oauth_token").fetchone()
        self.assertEqual(("google", "google-subject", "jens@example.test"), tuple(identity))
        self.assertEqual(("Jens Google", "jens@example.test"), tuple(profile))
        self.assertTrue(oauth_token["access_token"].startswith("enc:v1:"))
        self.assertNotIn("access", oauth_token["access_token"])

    def test_clock_login_language_switch_preserves_only_the_fixed_clock_view(self):
        credentials = {"username": "clock-language-user", "password": "language-fixture-password"}
        self.assertEqual(302, self.client.post("/auth/register", data=credentials).status_code)
        visitor = app.test_client()
        first = visitor.get("/personnel?pwa=clock")
        self.assertEqual("/auth/login?view=clock", first.location)
        login = visitor.get(first.location)
        self.assertTrue(b'action="/auth/language?view=clock"' in login.data, "clock language form")

        translated = visitor.post("/auth/language?view=clock", data={"language": "en"})
        self.assertEqual("/auth/login?view=clock", translated.location)
        with visitor.session_transaction() as state:
            self.assertEqual("en", state["simpleoffice_language"])
        self.assertEqual("/personnel?pwa=clock", visitor.post(translated.location, data=credentials).location)

        visitor = app.test_client()
        login = visitor.get("/auth/login")
        self.assertTrue(b'action="/auth/language"' in login.data, "ordinary language form")
        self.assertEqual("/auth/login", visitor.post(
            "/auth/language", data={"language": "de"},
        ).location)
        self.assertEqual("/auth/login", visitor.post(
            "/auth/language?view=https://example.invalid", data={"language": "en"},
        ).location)
        self.assertEqual("/", visitor.post("/auth/login", data=credentials).location)

    def test_google_clock_return_is_scoped_to_the_verified_login_attempt(self):
        login = self.client.get("/auth/login?view=clock")
        self.assertIn(b'/auth/google?view=clock', login.data)
        self.client.get("/auth/google?view=clock")
        with self.client.session_transaction() as session:
            state = session["google_oauth_state"]
        profile = {"sub": "clock-subject", "email": "clock@example.test", "name": "Clock",
                   "email_verified": True}
        def mock_exchange(url, **kwargs):
            if url == auth.GOOGLE_TOKEN_URL:
                return {"access_token": "fixture-token", "expires_in": 3600}
            return profile
        with patch.object(auth, "_google_json_request", side_effect=mock_exchange) as exchange, patch.object(
            auth, "sync_google_account", return_value={"contacts": 0, "events": 0, "calendars": 0},
        ):
            result = self.client.get(f"/auth/google/callback?code=fixture&state={state}")
            self.assertEqual("/personnel?pwa=clock", result.location)
            self.assertEqual(2, exchange.call_count)
        with self.client.session_transaction() as session:
            self.assertNotIn("google_oauth_clock_return", session)
        self.client.get("/auth/google?view=clock")
        with patch.object(auth, "_google_json_request") as exchange:
            invalid = self.client.get("/auth/google/callback?code=fixture&state=invalid")
        self.assertEqual("/auth/login", invalid.location)
        exchange.assert_not_called()
        with self.client.session_transaction() as session:
            self.assertNotIn("google_oauth_clock_return", session)

    def test_registration_requires_twelve_character_password(self):
        with self.client.session_transaction() as session:
            session["simpleoffice_language"] = "de"
        response = self.client.post("/auth/register", data={"username": "short", "password": "only-eight"})
        self.assertEqual(200, response.status_code)
        self.assertIn("mindestens 12 Zeichen", response.get_data(as_text=True))
        with app.app_context():
            self.assertIsNone(database.get_db().execute("SELECT id FROM user WHERE username='short'").fetchone())

    def test_startup_migrates_legacy_plaintext_database_secrets(self):
        # TEST ONLY: the plaintext password and OAuth values below deliberately
        # model legacy insecure storage. They must never be used in a live system.
        with app.app_context():
            db = database.get_db()
            db.execute("INSERT INTO user(username,password,created_at,updated_at) VALUES(?,?,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)", ("legacy", "legacy-password"))
            user_id = db.execute("SELECT id FROM user WHERE username='legacy'").fetchone()[0]
            db.execute("INSERT INTO oauth_token(provider,user_id,access_token,refresh_token) VALUES(?,?,?,?)", ("google", user_id, "plain-access-secret", "plain-refresh-secret"))
            db.commit()
            database.ensure_auth_database()
            user = db.execute("SELECT password FROM user WHERE id=?", (user_id,)).fetchone()
            oauth = db.execute("SELECT access_token,refresh_token FROM oauth_token WHERE user_id=?", (user_id,)).fetchone()
            self.assertTrue(user["password"].startswith("$argon2id$"))
            self.assertNotIn("legacy-password", user["password"])
            self.assertTrue(oauth["access_token"].startswith("enc:v1:"))
            self.assertTrue(oauth["refresh_token"].startswith("enc:v1:"))
            self.assertNotIn("plain-access-secret", oauth["access_token"])
            self.assertNotIn("plain-refresh-secret", oauth["refresh_token"])

    # This security check temporarily uses production flags. The mail retry worker
    # must not outlive the disposable auth fixture or race its directory cleanup.
    @patch("app.mail_case_federation_runtime._enabled", return_value=False)
    def test_public_registration_requires_approval_after_bootstrap(self, _worker_enabled):
        self.client.post("/auth/register", data={"username": "owner", "password": "sicheres-passwort"})
        previous = {key: app.config.get(key) for key in ("TESTING", "TEST_CSRF_PROTECTION", "ALLOW_PUBLIC_REGISTRATION")}
        app.config.update(TESTING=False, TEST_CSRF_PROTECTION=False, ALLOW_PUBLIC_REGISTRATION=False)
        try:
            with self.client.session_transaction() as browser_session:
                browser_session["_csrf_token"] = "x" * 43
            response = self.client.post(
                "/auth/register",
                data={"username": "intruder", "password": "sicheres-passwort", "_csrf_token": "x" * 43},
            )
            self.assertEqual(302, response.status_code)
            self.assertEqual("/auth/account-requests/new", response.headers["Location"])
            response = self.client.get("/auth/profile")
            self.assertEqual("/auth/login", response.headers["Location"])
        finally:
            app.config.update(previous)

    def test_repeated_login_failures_return_429_with_retry_after(self):
        self.client.post("/auth/register", data={"username": "owner", "password": "sicheres-passwort"})
        for _ in range(5):
            response = self.client.post("/auth/login", data={"username": "owner", "password": "falsch"})
            self.assertEqual(200, response.status_code)
        blocked = self.client.post("/auth/login", data={"username": "owner", "password": "sicheres-passwort"})
        self.assertEqual(429, blocked.status_code)
        self.assertGreater(int(blocked.headers["Retry-After"]), 0)
