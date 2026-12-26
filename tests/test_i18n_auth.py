"""i18n batch 0: EN default, catalog parity, login selector, profile switch.

Covers the translation catalog (every de key has a non-empty en twin
and vice versa), the EN-first login page with its public DE/EN
selector, and the session-language switch (login page + settings
profile section). Live browsers are NOT verified here.
"""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

from app import app
from app.db import ensure_auth_database, get_db
from app.password_security import hash_password
from app.settings_store import TRANSLATIONS, translate


class CatalogParityTest(unittest.TestCase):
    def test_every_key_exists_in_both_languages(self) -> None:
        de_keys = set(TRANSLATIONS["de"])
        en_keys = set(TRANSLATIONS["en"])
        self.assertEqual([], sorted(de_keys - en_keys))
        self.assertEqual([], sorted(en_keys - de_keys))

    def test_no_empty_values(self) -> None:
        for language in ("de", "en"):
            for key, value in TRANSLATIONS[language].items():
                self.assertTrue(str(value).strip(), f"{language}:{key}")

    def test_unknown_language_falls_back_to_english(self) -> None:
        self.assertEqual(
            TRANSLATIONS["en"]["auth.login.heading"], translate("fr", "auth.login.heading")
        )

    def test_missing_key_returns_key(self) -> None:
        self.assertEqual("auth.missing.xyz", translate("en", "auth.missing.xyz"))


class AuthLanguageWebTest(unittest.TestCase):
    password = "i18n-auth-test-password"

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.saved = {
            key: app.config.get(key)
            for key in (
                "DATABASE", "DOCUMENT_ROOT", "TESTING",
                "TEST_CSRF_PROTECTION", "CONTEXTFLOW_ENABLED",
            )
        }
        app.config.update(
            DATABASE=str(Path(self.temp.name) / "auth.sqlite"),
            DOCUMENT_ROOT=str(Path(self.temp.name) / "documents"),
            TESTING=True,
            TEST_CSRF_PROTECTION=True,
            CONTEXTFLOW_ENABLED=True,
        )
        with app.app_context():
            ensure_auth_database()
            db = get_db()
            db.execute(
                "INSERT INTO user(username,password,display_name,is_admin,"
                "is_disabled,auth_version,created_at,updated_at)"
                " VALUES (?,?,?, ?,0,1,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                ("admin", hash_password(self.password), "Admin", 1),
            )
            db.commit()
        self.root = Path(self.temp.name) / "documents"
        self.client = app.test_client()

    def tearDown(self) -> None:
        app.config.update(self.saved)
        self.temp.cleanup()

    def csrf(self, client, path="/auth/login") -> str:
        response = client.get(path)
        match = re.search(rb'name="_csrf_token" value="([^"]+)"', response.data)
        self.assertIsNotNone(match, response.data[:300])
        assert match is not None
        return match.group(1).decode()

    def login(self):
        self.client.post(
            "/auth/login",
            data={"username": "admin", "password": self.password,
                  "_csrf_token": self.csrf(self.client)},
        )
        return self.client

    def test_login_defaults_to_english_with_selector(self) -> None:
        body = self.client.get("/auth/login").data.decode("utf-8")
        self.assertIn("<h1>Sign in</h1>", body)
        self.assertIn('action="/auth/language"', body)
        self.assertIn('value="de"', body)
        self.assertIn('value="en"', body)
        self.assertNotIn("<h1>Anmelden</h1>", body)

    def test_public_language_switch_turns_login_german(self) -> None:
        token = self.csrf(self.client)
        response = self.client.post(
            "/auth/language", data={"_csrf_token": token, "language": "de"},
            follow_redirects=True,
        )
        self.assertEqual(200, response.status_code)
        body = response.data.decode("utf-8")
        self.assertIn("<h1>Anmelden</h1>", body)
        self.assertNotIn("<h1>Sign in</h1>", body)

    def test_login_error_message_follows_session_language(self) -> None:
        token = self.csrf(self.client)
        self.client.post(
            "/auth/language", data={"_csrf_token": token, "language": "de"})
        token = self.csrf(self.client)
        response = self.client.post(
            "/auth/login",
            data={"username": "admin", "password": "wrong",
                  "_csrf_token": token},
        )
        self.assertIn("Benutzername oder Passwort ist falsch",
                      response.data.decode("utf-8"))

    def test_selected_language_survives_successful_login(self) -> None:
        token = self.csrf(self.client)
        self.client.post(
            "/auth/language",
            data={"_csrf_token": token, "language": "de"},
        )
        token = self.csrf(self.client)
        response = self.client.post(
            "/auth/login",
            data={"username": "admin", "password": self.password,
                  "_csrf_token": token},
            follow_redirects=True,
        )
        self.assertEqual(200, response.status_code)
        self.assertIn('aria-label="Hauptnavigation"', response.data.decode("utf-8"))

    def _bootstrap_client(self):
        with app.app_context():
            db = get_db()
            db.execute("DELETE FROM user")
            db.commit()
        return app.test_client()

    def test_register_page_english_then_german(self) -> None:
        fresh = self._bootstrap_client()
        body = fresh.get("/auth/register").data.decode("utf-8")
        self.assertIn("<h1>Create account</h1>", body)
        match = re.search(rb'name="_csrf_token" value="([^"]+)"', body.encode())
        self.assertIsNotNone(match)
        assert match is not None
        fresh.post("/auth/language",
                   data={"_csrf_token": match.group(1).decode(), "language": "de"})
        body = fresh.get("/auth/register").data.decode("utf-8")
        self.assertIn("<h1>Konto erstellen</h1>", body)

    def test_register_error_message_german(self) -> None:
        fresh = self._bootstrap_client()
        match = re.search(rb'name="_csrf_token" value="([^"]+)"',
                          fresh.get("/auth/register").data)
        assert match is not None
        fresh.post("/auth/language",
                   data={"_csrf_token": match.group(1).decode(), "language": "de"})
        match = re.search(rb'name="_csrf_token" value="([^"]+)"',
                          fresh.get("/auth/register").data)
        assert match is not None
        response = fresh.post(
            "/auth/register",
            data={"username": "", "password": "short",
                  "_csrf_token": match.group(1).decode()},
        )
        self.assertIn("Benutzername fehlt",
                      response.data.decode("utf-8"))

    def test_settings_offers_session_language_switch(self) -> None:
        client = self.login()
        body = client.get("/documents/settings").data.decode("utf-8")
        self.assertIn('id="session-language"', body)
        self.assertIn("Interface language", body)

    def test_settings_switch_turns_german(self) -> None:
        client = self.login()
        token = self.csrf(client, "/documents/settings")
        response = client.post(
            "/documents/settings/language",
            data={"_csrf_token": token, "language": "de"},
            follow_redirects=True,
        )
        self.assertEqual(200, response.status_code)
        self.assertIn("Oberflächensprache", response.data.decode("utf-8"))


    def test_account_language_survives_logout_and_fresh_browser_without_affecting_other_account(self):
        client = self.login()
        token = self.csrf(client, "/documents/settings")
        switched = client.post("/documents/settings/language", data={
            "_csrf_token": token, "language": "de-DE", "return_to": "/documents/settings?section=general",
        })
        self.assertEqual("/documents/settings", switched.headers["Location"])
        german = client.get("/documents/settings").get_data(as_text=True)
        self.assertIn('<html lang="de"', german)
        self.assertIn("🇩🇪 Deutsch · Deutsch", german)
        self.assertIn("🇬🇧 English · Englisch", german)
        client.post("/auth/logout", data={"_csrf_token": self.csrf(client, "/documents/settings")})
        self.assertIn("Anmelden", client.get("/auth/login").get_data(as_text=True))
        with client.session_transaction() as state:
            self.assertNotIn("user_id", state)
        fresh = app.test_client()
        self.assertIn("Sign in", fresh.get("/auth/login").get_data(as_text=True))
        fresh.post("/auth/login", data={"username": "admin", "password": self.password,
                                      "_csrf_token": self.csrf(fresh)})
        self.assertIn('<html lang="de"', fresh.get("/documents/settings").get_data(as_text=True))
        with app.app_context():
            db = get_db()
            db.execute("INSERT INTO user(username,password) VALUES (?,?)", ("other", hash_password(self.password)))
            db.commit()
        other = app.test_client()
        other.post("/auth/login", data={"username":"other", "password":self.password,
                                      "_csrf_token":self.csrf(other)})
        self.assertIn('<html lang="en"', other.get("/", follow_redirects=True).get_data(as_text=True))

    def test_same_browser_distinguishes_logout_hint_from_explicit_login_choice(self):
        client = self.login()
        client.post("/documents/settings/language", data={
            "_csrf_token": self.csrf(client, "/documents/settings"), "language": "de",
        })
        client.post("/auth/logout", data={"_csrf_token": self.csrf(client, "/documents/settings")})
        self.assertIn("<h1>Anmelden</h1>", client.get("/auth/login").get_data(as_text=True))
        with app.app_context():
            db = get_db()
            db.execute("INSERT INTO user(username,password) VALUES (?,?)", ("other", hash_password(self.password)))
            db.commit()

        def login_other():
            client.post("/auth/login", data={"username": "other", "password": self.password,
                                            "_csrf_token": self.csrf(client)})
            return client.get("/", follow_redirects=True).get_data(as_text=True)

        self.assertIn('<html lang="en"', login_other())
        client.post("/auth/logout", data={"_csrf_token": self.csrf(client, "/auth/login")})
        self.login()
        client.post("/auth/logout", data={"_csrf_token": self.csrf(client, "/documents/settings")})
        login_page = client.get("/auth/login").get_data(as_text=True)
        self.assertIn("<h1>Anmelden</h1>", login_page)
        german_button = re.search(r'<button[^>]* name="language" value="de"[^>]*>', login_page)
        self.assertIsNotNone(german_button)
        self.assertNotIn(" disabled", german_button.group(0))
        client.post("/auth/language", data={"_csrf_token": self.csrf(client), "language": "de"})
        self.assertIn('<html lang="de"', login_other())
        with app.app_context():
            self.assertIsNone(get_db().execute(
                "SELECT interface_language FROM user WHERE username=?", ("other",)
            ).fetchone()[0])

    def test_navigation_language_update_returns_no_redirect_and_needs_csrf(self):
        client = self.login()
        url = "/documents/settings/language"
        headers = {"X-SimpleOffice-Language-Reload": "1"}
        self.assertEqual(403, client.post(url, data={"language": "de"}, headers=headers).status_code)
        token = self.csrf(client, "/documents/settings")
        switched = client.post(url, data={"_csrf_token": token, "language": "de", "return_to": "https://example.test/"},
                               headers=headers)
        self.assertEqual(204, switched.status_code)
        self.assertNotIn("Location", switched.headers)
        page = client.get("/documents/settings").get_data(as_text=True)
        self.assertIn('<html lang="de"', page)
        self.assertIn("data-interface-language-change", page)
        invalid = client.post(url, data={"_csrf_token": token, "language": "fr"}, headers=headers)
        self.assertEqual(400, invalid.status_code)
        self.assertNotIn("Location", invalid.headers)

    def test_receipt_language_guard_status_is_accurate_and_native_in_both_languages(self):
        from bs4 import BeautifulSoup

        client = self.login()
        url = "/documents/settings/language"
        receipt_url = "/documents/accounting/receipts?language-guard-fixture=1"
        headers = {"X-SimpleOffice-Language-Reload": "1"}
        for language, submit, pending, failure in (
            ("de", "Übernehmen",
             "Speichere oder verwirf deine offenen Änderungen, bevor du die Sprache wechselst.",
             "Der Sprachwechsel konnte nicht bestätigt werden. Schließe erst offene Änderungen ab und versuche dann erneut, die Sprache zu wechseln."),
            ("en", "Apply",
             "Save or discard your unsaved changes before switching languages.",
             "Could not confirm the language change. Finish any unsaved edits, then try changing the language again."),
        ):
            with self.subTest(language=language):
                token = self.csrf(client, "/documents/settings")
                changed = client.post(url, data={"_csrf_token": token, "language": language}, headers=headers)
                self.assertEqual(204, changed.status_code)
                response = client.get(receipt_url)
                self.assertEqual(200, response.status_code)
                page = BeautifulSoup(response.data, "html.parser")
                self.assertEqual(language, page.html["lang"])
                guard = page.select_one("form[data-interface-language-change]")
                self.assertEqual(url, guard["action"])
                self.assertEqual("post", guard["method"])
                self.assertTrue(guard.select_one('input[name="_csrf_token"]')["value"])
                choice = guard.select_one('select[name="language"]')
                self.assertEqual(language, choice.select_one("option[selected]")["value"])
                button = guard.select_one('button[type="submit"]')
                self.assertEqual(submit, button.get_text(strip=True))
                for field in (choice, button):
                    self.assertFalse(field.has_attr("disabled"))
                    self.assertFalse(field.has_attr("tabindex"))
                for marker, expected in (("pending", pending), ("error", failure)):
                    hint = guard.select_one(f"[data-interface-language-{marker}]")
                    self.assertTrue(hint.has_attr("hidden"))
                    self.assertEqual("status", hint["role"])
                    self.assertEqual(expected, hint.get_text(strip=True))
                gross = page.select_one("#gross")
                receipt_file = page.select_one("#receipt-file")
                self.assertIsNotNone(gross)
                self.assertEqual("file", receipt_file["type"])
                self.assertIsNot(gross.find_parent("form"), guard)
                self.assertIs(gross.find_parent("form"), receipt_file.find_parent("form"))

    def test_invalid_language_and_external_destination_do_not_change_preference(self):
        client = self.login()
        token = self.csrf(client, "/documents/settings")
        client.post("/documents/settings/language", data={"_csrf_token":token, "language":"de"})
        for target in ("https://example.test/x", "//example.test/x", "/%2fexample.test/x", "/\\example.test/x"):
            response = client.post("/documents/settings/language", data={
                "_csrf_token":token, "language":"fr-FR", "return_to":target})
            self.assertEqual("/documents/settings", response.headers["Location"])
        self.assertIn('<html lang="de"', client.get("/documents/settings").get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
