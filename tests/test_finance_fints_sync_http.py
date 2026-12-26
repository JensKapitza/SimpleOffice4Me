"""HTTP contracts for resumable, read-only FinTS transaction synchronization."""
from __future__ import annotations

import base64
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from werkzeug.security import generate_password_hash

from app import app, db
from app.finance_fints import FinTSAuthenticationRequired
from app.finance_store import FinanceStore


class FinTSTransactionSyncHTTPTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        config = ("DATABASE", "DOCUMENT_ROOT", "SECRET_KEY", "TESTING", "TEST_CSRF_PROTECTION")
        self.previous = {key: app.config.get(key) for key in config}
        self.addCleanup(lambda: app.config.update(self.previous))
        app.config.update(
            DATABASE=str(self.root / "auth.sqlite3"),
            DOCUMENT_ROOT=str(self.root),
            SECRET_KEY="fints-transaction-sync-test",
            TESTING=True,
            TEST_CSRF_PROTECTION=False,
        )
        with app.app_context():
            db.ensure_auth_database()
            connection = db.get_db()
            connection.execute(
                "INSERT INTO user(username,password,is_admin,created_at,updated_at) "
                "VALUES(?,?,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                ("sync-user", generate_password_hash("synthetic-sync-password")),
            )
            connection.commit()
        self.store = FinanceStore(self.root)
        account = self.store.create_account({"name": "Read-only", "kind": "bank"}, "sync-user")
        self.connection = self.store.save_bank_connection({
            "provider": "fints", "institution": "Testbank", "bank_code": "12345678",
            "endpoint": "https://fints.example.invalid/", "login_id": "test-login",
        }, "sync-user")
        self.mapping = self.store.map_remote_account(
            self.connection["connection_id"], "iban:DE02120300000000202051",
            account["account_id"], "DE02120300000000202051", "sync-user",
        )
        self.client = app.test_client()
        self.client.post("/auth/login", data={"username": "sync-user", "password": "synthetic-sync-password"})
        with self.client.session_transaction() as session:
            session["_csrf_token"] = "f" * 40
        app.config["TEST_CSRF_PROTECTION"] = True
        self.url = f"/documents/business/bookkeeping/finances/bank-connections/{self.connection['connection_id']}/sync"
        self.challenge_state = {
            "version": 1,
            "operation": "transactions",
            "step": "transactions",
            "client_data": base64.b64encode(b"client-state").decode("ascii"),
            "dialog_data": base64.b64encode(b"dialog-state").decode("ascii"),
            "challenge_data": base64.b64encode(b"retry-state").decode("ascii"),
            "remote_account_id": self.mapping["remote_account_id"],
            "account_currency": "EUR",
            "challenge_text": "Freigabe für Umsatzabruf",
            "decoupled": False,
            "start_date": "2026-10-01",
            "end_date": "2026-10-31",
            "local_account_id": account["account_id"],
            "completed_mappings": [],
        }

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_FINANCE_SCAN_BROWSER") == "1",
                         "run on the prepared Chromium runner")
    def test_finance_report_keyboard_account_links_at_mobile_and_desktop(self):
        import threading
        from urllib.parse import parse_qs, urlsplit

        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        first = self.mapping["account_id"]
        second = self.store.create_account({"name": "Second account", "kind": "bank"}, "sync-user")["account_id"]
        self.store.map_remote_account(self.connection["connection_id"], "second", second, "", "sync-user")
        foreign = self.store.create_account({"name": "Foreign fixture", "kind": "bank"}, "other")["account_id"]

        def booking(account, date, marker, actor="sync-user"):
            row, _ = self.store.import_bank_transaction({
                "account_id": account, "booking_date": date, "amount_cents": -123,
                "counterparty_name": marker, "bank_transaction_id": marker,
            }, actor)
            return row["transaction_id"]

        included = booking(first, "2026-10-10", "Synthetic included")
        excluded_date = booking(first, "2026-11-01", "Synthetic wrong date")
        excluded_account = booking(second, "2026-10-10", "Synthetic wrong account")
        booking(foreign, "2026-10-10", "Synthetic foreign", "other")
        report = {"connection_id": self.connection["connection_id"], "fetched": 0, "created": 0,
                  "existing": 0, "possible_duplicates": 0, "previously_synced_account_ids": [],
                  "coverage": "not_verified", "accounts": [
                      {"account_id": identifier, "start_date": start, "end_date": end,
                       "fetched": 0, "created": 0, "existing": 0, "possible_duplicates": 0,
                       "transactions": [], "coverage": "not_verified"}
                      for identifier, start, end in ((first, "2026-10-01", "2026-10-31"),
                                                    (second, "2026-11-01", "2026-11-30"))]}
        server = make_server("127.0.0.1", 0, app, threaded=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def stop_server():
            server.shutdown()
            thread.join(timeout=5)
            server.server_close()

        self.addCleanup(stop_server)
        base = f"http://127.0.0.1:{server.server_port}"
        name = app.config.get("SESSION_COOKIE_NAME", "session")
        with patch("app.finance_web.FinTSSyncService.sync_connection", return_value=report) as sync:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(executable_path=os.environ.get("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH") or None)
                try:
                    for width, lang, label, action in (
                        (390, "de", "Buchungen dieses Kontos", "Umsätze abrufen"),
                        (1280, "en", "Bookings for this account", "Retrieve transactions"),
                    ):
                        with self.subTest(width=width, lang=lang):
                            with self.client.session_transaction() as state:
                                state["simpleoffice_language"] = lang
                            cookie = self.client.get_cookie(name)
                            self.assertIsNotNone(cookie)
                            context = browser.new_context(viewport={"width": width, "height": 850})
                            try:
                                context.add_cookies([{"name": name, "value": cookie.value, "url": base}])
                                page = context.new_page()
                                page.goto(base + "/documents/business/bookkeeping/finances")
                                form = page.locator(f'form[action="{self.url}"]')
                                form.locator('input[name="pin"]').fill("synthetic-pin")
                                submit = form.get_by_role("button", name=action, exact=True)
                                submit.focus()
                                page.keyboard.press("Enter")
                                links = page.locator("[data-sync-account-bookings]")
                                expect(links).to_have_count(2)
                                expect(page.locator("main")).not_to_contain_text("Foreign fixture")
                                first_link = page.get_by_role("link", name=f"{label}: Read-only", exact=True)
                                expect(first_link).to_be_visible()
                                first_link.focus()
                                expect(first_link).to_be_focused()
                                page.keyboard.press("Enter")
                                expect(page.locator("#booking-from")).to_have_value("2026-10-01")
                                expect(page.locator("#booking-to")).to_have_value("2026-10-31")
                                expect(page.locator(f"#bank-booking-{included}")).to_have_count(1)
                                expect(page.locator(f"#bank-booking-{excluded_date}")).to_have_count(0)
                                expect(page.locator(f"#bank-booking-{excluded_account}")).to_have_count(0)
                                expect(page.locator("#bank-bookings")).not_to_contain_text("Synthetic foreign")
                                self.assertEqual("bank-bookings", urlsplit(page.url).fragment)
                                self.assertEqual([first], parse_qs(urlsplit(page.url).query)["account_id"])
                            finally:
                                context.close()
                finally:
                    browser.close()
            self.assertEqual(2, sync.call_count)
        self.assertEqual(2, len(self.store.bank_transactions(first, "sync-user")))
        self.assertEqual(1, len(self.store.bank_transactions(second, "sync-user")))

    def test_report_labels_and_return_links_are_bound_to_own_accounts(self):
        from bs4 import BeautifulSoup
        from urllib.parse import parse_qs, urlsplit

        first = self.mapping["account_id"]
        second = self.store.create_account({"name": "Read-only", "kind": "bank"}, "sync-user")["account_id"]
        self.store.map_remote_account(self.connection["connection_id"], "second", second, "", "sync-user")
        foreign = self.store.create_account({"name": "Foreign confidential account", "kind": "bank"}, "other")["account_id"]
        def summary(identifier, start, end):
            return {"account_id": identifier, "start_date": start, "end_date": end,
                    "fetched": 0, "created": 0, "existing": 0, "possible_duplicates": 0,
                    "transactions": [], "coverage": "not_verified"}
        own = [summary(first, "2026-10-01", "2026-10-31"),
               summary(second, "2026-11-01", "2026-11-30")]
        result = {"connection_id": self.connection["connection_id"], "accounts": own,
                  "fetched": 0, "created": 0, "existing": 0, "possible_duplicates": 0,
                  "coverage": "not_verified", "previously_synced_account_ids": []}
        headers = {"X-CSRF-Token": "f" * 40}
        for lang in ("de", "en"):
            with self.subTest(lang=lang):
                with self.client.session_transaction() as session:
                    session["simpleoffice_language"] = lang
                with patch("app.finance_web.FinTSSyncService.sync_connection", return_value=result) as sync:
                    response = self.client.post(self.url, data={"pin": "synthetic-pin"}, headers=headers)
                self.assertEqual(200, response.status_code)
                self.assertEqual("no-store", response.headers["Cache-Control"])
                sync.assert_called_once()
                soup = BeautifulSoup(response.data, "html.parser")
                labels = [tag.get_text(strip=True) for tag in soup.select("[data-sync-account-label]")]
                self.assertEqual(2, len(labels))
                self.assertTrue(all("Read-only" in name for name in labels))
                self.assertNotEqual(labels[0], labels[1])
                links = soup.select("a[data-sync-account-bookings]")
                self.assertEqual(2, len(links))
                names = [link["aria-label"] for link in links]
                self.assertNotEqual(names[0], names[1])
                for name, label, link, account in zip(names, labels, links, own):
                    visible = " ".join(link.get_text().split())
                    self.assertTrue(name.startswith(visible))
                    self.assertIn(label, name)
                    parts = urlsplit(link["href"])
                    self.assertEqual("bank-bookings", parts.fragment)
                    self.assertEqual({"account_id": [account["account_id"]],
                                      "booking_from": [account["start_date"]],
                                      "booking_to": [account["end_date"]]}, parse_qs(parts.query))
                    opened = self.client.get(link["href"])
                    self.assertEqual(200, opened.status_code)
                    target = BeautifulSoup(opened.data, "html.parser")
                    self.assertEqual(account["start_date"], target.select_one("#booking-from")["value"])
                    self.assertEqual(account["end_date"], target.select_one("#booking-to")["value"])
                    form = target.select_one("#booking-from").find_parent("form")
                    self.assertEqual(account["account_id"], form.select_one('input[name="account_id"]')["value"])
                self.assertNotIn("DE02120300000000202051", response.get_data(as_text=True))
        invalid = {**result, "accounts": [summary(foreign, "2026-10-01", "2026-10-31")]}
        with patch("app.finance_web.FinTSSyncService.sync_connection", return_value=invalid):
            rejected = self.client.post(self.url, data={"pin": "synthetic-pin"}, headers=headers)
        self.assertEqual(409, rejected.status_code)
        self.assertEqual("no-store", rejected.headers["Cache-Control"])
        self.assertNotIn(foreign, rejected.get_data(as_text=True))
        self.assertNotIn("Foreign confidential account", rejected.get_data(as_text=True))
        self.assertFalse(BeautifulSoup(rejected.data, "html.parser").select("a[data-sync-account-bookings]"))

    def test_report_links_show_only_bookings_in_the_report_account_and_range(self):
        from bs4 import BeautifulSoup
        first = self.mapping["account_id"]
        other = self.store.create_account({"name": "Second account", "kind": "bank"}, "sync-user")["account_id"]
        def booking(account, date, marker):
            row, _ = self.store.import_bank_transaction({
                "account_id": account, "booking_date": date, "amount_cents": -123,
                "counterparty_name": marker, "bank_transaction_id": marker,
            }, "sync-user")
            return row["transaction_id"]
        included = booking(first, "2026-10-10", "Synthetic included")
        excluded_date = booking(first, "2026-11-01", "Synthetic wrong date")
        excluded_account = booking(other, "2026-10-10", "Synthetic wrong account")
        report = {"connection_id": self.connection["connection_id"], "fetched": 0, "created": 0,
                  "existing": 0, "possible_duplicates": 0, "previously_synced_account_ids": [],
                  "coverage": "not_verified", "accounts": [
                      {"account_id": first, "start_date": "2026-10-01", "end_date": "2026-10-31",
                       "fetched": 0, "created": 0, "existing": 0, "possible_duplicates": 0,
                       "transactions": [], "coverage": "not_verified"}]}
        headers = {"X-CSRF-Token": "f" * 40}
        with patch("app.finance_web.FinTSSyncService.sync_connection", return_value=report) as sync:
            response = self.client.post(self.url, data={"pin": "synthetic-pin"}, headers=headers)
            self.assertEqual(200, response.status_code)
            link = BeautifulSoup(response.data, "html.parser").select_one("a[data-sync-account-bookings]")
            self.assertIsNotNone(link)
            target = BeautifulSoup(self.client.get(link["href"]).data, "html.parser")
            self.assertIsNotNone(target.select_one(f"#bank-booking-{included}"))
            for identifier in (excluded_date, excluded_account):
                self.assertIsNone(target.select_one(f"#bank-booking-{identifier}"))
            sync.assert_called_once()
            with self.store._db() as connection:
                connection.execute("UPDATE finance_account SET active=0 WHERE account_id=?", (first,))
            unavailable = self.client.post(self.url, data={"pin": "synthetic-pin"}, headers=headers)
            self.assertEqual(409, unavailable.status_code)
            self.assertEqual("no-store", unavailable.headers["Cache-Control"])
            self.assertFalse(BeautifulSoup(unavailable.data, "html.parser").select("a[data-sync-account-bookings]"))
            self.assertNotIn(first, unavailable.get_data(as_text=True))
            self.assertEqual(2, sync.call_count)

    def test_report_accessible_link_preserves_account_punctuation_and_locale(self):
        from bs4 import BeautifulSoup
        from urllib.parse import parse_qs, urlsplit

        name = 'Giro "Rücklage" & Familie'
        bank = "Musterbank Süd"
        account = self.store.create_account({"name": name, "institution": bank, "kind": "bank"}, "sync-user")
        report = {"connection_id": self.connection["connection_id"], "fetched": 0, "created": 0,
                  "existing": 0, "possible_duplicates": 0, "previously_synced_account_ids": [],
                  "coverage": "not_verified", "accounts": [
                      {"account_id": account["account_id"], "start_date": "2026-10-01", "end_date": "2026-10-31",
                       "fetched": 0, "created": 0, "existing": 0, "possible_duplicates": 0,
                       "transactions": [], "coverage": "not_verified"}]}
        for lang, visible in (("de", "Buchungen dieses Kontos"), ("en", "Bookings for this account")):
            with self.subTest(lang=lang):
                with self.client.session_transaction() as session:
                    session["simpleoffice_language"] = lang
                with patch("app.finance_web.FinTSSyncService.sync_connection", return_value=report):
                    response = self.client.post(self.url, data={"pin": "synthetic-pin"},
                                                headers={"X-CSRF-Token": "f" * 40})
                self.assertEqual(200, response.status_code)
                dom = BeautifulSoup(response.data, "html.parser")
                link = dom.select_one("a[data-sync-account-bookings]")
                expected = f"{name} · {bank}"
                self.assertEqual(expected, dom.select_one("[data-sync-account-label]").get_text(strip=True))
                self.assertEqual(visible, link.get_text(strip=True))
                self.assertEqual(f"{visible}: {expected}", link["aria-label"])
                self.assertEqual([account["account_id"]], parse_qs(urlsplit(link["href"]).query)["account_id"])

    def test_completed_accounts_are_relabelled_from_current_active_own_accounts(self):
        from bs4 import BeautifulSoup
        old_id = self.mapping["account_id"]
        current_id = self.store.create_account({"name": "Current retrieval", "kind": "bank"}, "sync-user")["account_id"]
        report = {"connection_id": self.connection["connection_id"], "fetched": 0, "created": 0,
                  "existing": 0, "possible_duplicates": 0, "previously_synced_account_ids": [old_id],
                  "coverage": "not_verified", "accounts": [
                      {"account_id": current_id, "start_date": "2026-10-01", "end_date": "2026-10-31",
                       "fetched": 0, "created": 0, "existing": 0, "possible_duplicates": 0,
                       "transactions": [], "coverage": "not_verified"}]}
        headers = {"X-CSRF-Token": "f" * 40}
        with self.store._db() as connection:
            connection.execute("UPDATE finance_account SET name=? WHERE account_id=?", ("Renamed completed account", old_id))
        with patch("app.finance_web.FinTSSyncService.sync_connection", return_value=report) as sync:
            response = self.client.post(self.url, data={"pin": "synthetic-pin"}, headers=headers)
            self.assertEqual(200, response.status_code)
            self.assertIn("Renamed completed account", response.get_data(as_text=True))
            self.assertNotIn("Read-only", response.get_data(as_text=True))
            self.assertNotIn(old_id, response.get_data(as_text=True))
            with self.store._db() as connection:
                connection.execute("UPDATE finance_account SET active=0 WHERE account_id=?", (old_id,))
            unavailable = self.client.post(self.url, data={"pin": "synthetic-pin"}, headers=headers)
            self.assertEqual(409, unavailable.status_code)
            self.assertEqual("no-store", unavailable.headers["Cache-Control"])
            self.assertNotIn("Renamed completed account", unavailable.get_data(as_text=True))
            self.assertFalse(BeautifulSoup(unavailable.data, "html.parser").select("a[data-sync-account-bookings]"))
            self.assertEqual(2, sync.call_count)

    def test_report_does_not_render_foreign_completed_account_or_partial_totals(self):
        foreign = self.store.create_account({"name": "Private foreign test account", "kind": "bank"}, "other")
        current_id = self.mapping["account_id"]
        report = {"connection_id": self.connection["connection_id"], "fetched": 0, "created": 0,
                  "existing": 0, "possible_duplicates": 0,
                  "previously_synced_account_ids": [foreign["account_id"]], "coverage": "not_verified",
                  "accounts": [{"account_id": current_id, "start_date": "2026-10-01", "end_date": "2026-10-31",
                                "fetched": 0, "created": 0, "existing": 0, "possible_duplicates": 0,
                                "transactions": [], "coverage": "not_verified"}]}
        with patch("app.finance_web.FinTSSyncService.sync_connection", return_value=report) as sync:
            response = self.client.post(self.url, data={"pin": "synthetic-pin"},
                                        headers={"X-CSRF-Token": "f" * 40})
        self.assertEqual(409, response.status_code)
        self.assertEqual("no-store", response.headers["Cache-Control"])
        self.assertNotIn(foreign["account_id"], response.get_data(as_text=True))
        self.assertNotIn(foreign["name"], response.get_data(as_text=True))
        self.assertNotIn("data-sync-account-bookings", response.get_data(as_text=True))
        sync.assert_called_once()

    def test_report_rechecks_actor_after_long_retrieval(self):
        account_id = self.mapping["account_id"]
        report = {"connection_id": self.connection["connection_id"], "fetched": 0, "created": 0,
                  "existing": 0, "possible_duplicates": 0, "previously_synced_account_ids": [],
                  "coverage": "not_verified", "accounts": [
                      {"account_id": account_id, "start_date": "2026-10-01", "end_date": "2026-10-31",
                       "fetched": 0, "created": 0, "existing": 0, "possible_duplicates": 0,
                       "transactions": [], "coverage": "not_verified"}]}
        with app.app_context():
            actor_id, auth_version = db.get_db().execute("SELECT id, auth_version FROM user WHERE username='sync-user'").fetchone()
        headers = {"X-CSRF-Token": "f" * 40}
        for change in ("documents", "contacts", "disabled", "auth_version"):
            with self.subTest(change=change):
                def finish(*args, **kwargs):
                    conn = db.get_db()
                    if change in ("contacts", "documents"):
                        conn.execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES (?,?,0,CURRENT_TIMESTAMP)",
                                     (actor_id, change))
                    elif change == "disabled":
                        conn.execute("UPDATE user SET is_disabled=1 WHERE id=?", (actor_id,))
                    else:
                        conn.execute("UPDATE user SET auth_version=auth_version+1 WHERE id=?", (actor_id,))
                    conn.commit()
                    return report
                try:
                    with patch("app.finance_web.FinTSSyncService.sync_connection", side_effect=finish) as sync:
                        response = self.client.post(self.url, data={"pin": "synthetic-pin"}, headers=headers)
                    self.assertEqual(200 if change == "documents" else 403, response.status_code)
                    self.assertEqual("no-store", response.headers["Cache-Control"])
                    if change != "documents":
                        self.assertNotIn(account_id, response.get_data(as_text=True))
                        self.assertNotIn("Read-only", response.get_data(as_text=True))
                    sync.assert_called_once()
                finally:
                    with app.app_context():
                        conn = db.get_db()
                        conn.execute("DELETE FROM user_permission WHERE user_id=?", (actor_id,))
                        conn.execute("UPDATE user SET is_disabled=0, auth_version=? WHERE id=?", (auth_version, actor_id))
                        conn.commit()
                    with self.client.session_transaction() as state:
                        state["auth_version"] = auth_version

    def test_sync_challenge_is_encrypted_then_resumed_once_with_tan(self):
        challenge = FinTSAuthenticationRequired(
            "TAN required", challenge_state=self.challenge_state,
            challenge_text=self.challenge_state["challenge_text"],
        )
        with patch("app.finance_web.FinTSSyncService.sync_connection", side_effect=challenge):
            initial = self.client.post(
                self.url, data={"pin": "temporary-pin"}, headers={"X-CSRF-Token": "f" * 40},
            )
        self.assertEqual(
            200, initial.status_code,
            f"location={initial.headers.get('Location')}; body={initial.get_data(as_text=True)[:1000]}",
        )
        self.assertEqual("no-store", initial.headers["Cache-Control"])
        self.assertIn("Freigabe für Umsatzabruf", initial.get_data(as_text=True))
        token_match = re.search(
            r'name="challenge_token" value="([A-Za-z0-9_-]{43})"',
            initial.get_data(as_text=True),
        )
        self.assertIsNotNone(token_match)
        token = token_match.group(1)
        with app.app_context():
            with self.store._db() as finance_db:
                stored = finance_db.execute(
                    "SELECT operation,payload FROM finance_fints_challenge WHERE operation='transactions'",
                ).fetchone()
            self.assertEqual("transactions", stored["operation"])
            self.assertTrue(stored["payload"].startswith("enc:v1:"))
            self.assertNotIn("temporary-pin", stored["payload"])

        result = {
            "connection_id": self.connection["connection_id"], "accounts": [],
            "fetched": 0, "created": 0, "existing": 0, "possible_duplicates": 0,
            "coverage": "not_verified", "previously_synced_account_ids": [],
        }
        with patch("app.finance_web.FinTSSyncService.sync_connection", return_value=result) as resume:
            response = self.client.post(
                self.url + "/challenge",
                data={"challenge_token": token, "pin": "temporary-pin", "tan": "123456"},
                headers={"X-CSRF-Token": "f" * 40},
            )
        self.assertEqual(
            200, response.status_code,
            f"location={response.headers.get('Location')}; body={response.get_data(as_text=True)[:1000]}",
        )
        self.assertEqual("no-store", response.headers["Cache-Control"])
        self.assertNotIn("123456", response.get_data(as_text=True))
        resume.assert_called_once_with(
            self.connection["connection_id"], "temporary-pin", "sync-user",
            challenge_state=self.challenge_state, tan="123456",
        )
        with app.app_context():
            with self.assertRaisesRegex(ValueError, "ungültig oder abgelaufen"):
                self.store.consume_fints_challenge(
                    token, self.connection["connection_id"], "sync-user",
                )

    def test_continuation_rechecks_access_and_does_not_repeat_consumed_token(self):
        with app.app_context():
            actor_id = db.get_db().execute("SELECT id FROM user WHERE username='sync-user'").fetchone()[0]
            token = self.store.create_fints_challenge(
                self.connection["connection_id"], self.challenge_state, "sync-user")
        account_id = self.mapping["account_id"]
        result = {"connection_id": self.connection["connection_id"], "fetched": 0, "created": 0,
                  "existing": 0, "possible_duplicates": 0, "previously_synced_account_ids": [],
                  "coverage": "not_verified", "accounts": [
                      {"account_id": account_id, "start_date": "2026-10-01", "end_date": "2026-10-31",
                       "fetched": 0, "created": 0, "existing": 0, "possible_duplicates": 0,
                       "transactions": [], "coverage": "not_verified"}]}
        def finish(*args, **kwargs):
            conn = db.get_db()
            conn.execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES (?,?,0,CURRENT_TIMESTAMP)",
                         (actor_id, "contacts"))
            conn.commit()
            return result
        data = {"challenge_token": token, "pin": "synthetic-pin", "tan": "123456"}
        headers = {"X-CSRF-Token": "f" * 40}
        with patch("app.finance_web.FinTSSyncService.sync_connection", side_effect=finish) as resume:
            response = self.client.post(self.url + "/challenge", data=data, headers=headers)
        self.assertEqual(403, response.status_code)
        self.assertEqual("no-store", response.headers["Cache-Control"])
        for value in (account_id, token, "Read-only", "123456"):
            self.assertNotIn(value, response.get_data(as_text=True))
        resume.assert_called_once()
        with app.app_context():
            conn = db.get_db()
            conn.execute("DELETE FROM user_permission WHERE user_id=? AND feature='contacts'", (actor_id,))
            conn.commit()
        with patch("app.finance_web.FinTSSyncService.sync_connection") as repeat:
            second = self.client.post(self.url + "/challenge", data=data, headers=headers)
        self.assertEqual(302, second.status_code)
        repeat.assert_not_called()

    def test_revoked_actor_does_not_receive_a_new_transaction_challenge(self):
        headers = {"X-CSRF-Token": "f" * 40}
        with app.app_context():
            actor_id = db.get_db().execute("SELECT id FROM user WHERE username='sync-user'").fetchone()[0]
        for continuing in (False, True):
            with self.subTest(continuing=continuing):
                url = self.url
                data = {"pin": "synthetic-pin"}
                if continuing:
                    with app.app_context():
                        token = self.store.create_fints_challenge(
                            self.connection["connection_id"], self.challenge_state, "sync-user")
                    url += "/challenge"
                    data.update(challenge_token=token, tan="123456")
                def interrupted(*args, **kwargs):
                    conn = db.get_db()
                    conn.execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES (?,?,0,CURRENT_TIMESTAMP)",
                                 (actor_id, "contacts"))
                    conn.commit()
                    raise FinTSAuthenticationRequired("TAN required", challenge_state=dict(self.challenge_state),
                                                      challenge_text=self.challenge_state["challenge_text"])
                try:
                    with patch("app.finance_web.FinTSSyncService.sync_connection", side_effect=interrupted) as sync:
                        response = self.client.post(url, data=data, headers=headers)
                    self.assertEqual(403, response.status_code)
                    self.assertEqual("no-store", response.headers["Cache-Control"])
                    self.assertNotIn("Freigabe für Umsatzabruf", response.get_data(as_text=True))
                    self.assertNotIn('name="challenge_token"', response.get_data(as_text=True))
                    with self.store._db() as conn:
                        self.assertEqual(0, conn.execute("SELECT COUNT(*) FROM finance_fints_challenge").fetchone()[0])
                    sync.assert_called_once()
                finally:
                    with app.app_context():
                        conn = db.get_db()
                        conn.execute("DELETE FROM user_permission WHERE user_id=? AND feature='contacts'", (actor_id,))
                        conn.commit()
                    with self.store._db() as conn:
                        conn.execute("DELETE FROM finance_fints_challenge")

    def test_transaction_challenge_rechecks_access_after_token_storage(self):
        with app.app_context():
            actor_id = db.get_db().execute("SELECT id FROM user WHERE username='sync-user'").fetchone()[0]
        original = FinanceStore.create_fints_challenge
        captured = []
        def create_then_revoke(store, *args, **kwargs):
            token = original(store, *args, **kwargs)
            captured.append(token)
            conn = db.get_db()
            conn.execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES (?,?,0,CURRENT_TIMESTAMP)",
                         (actor_id, "contacts"))
            conn.commit()
            return token
        challenge = FinTSAuthenticationRequired(
            "TAN required", challenge_state=dict(self.challenge_state),
            challenge_text=self.challenge_state["challenge_text"],
        )
        with patch("app.finance_web.FinTSSyncService.sync_connection", side_effect=challenge) as sync, \
                patch.object(FinanceStore, "create_fints_challenge", create_then_revoke):
            response = self.client.post(self.url, data={"pin": "synthetic-pin"},
                                        headers={"X-CSRF-Token": "f" * 40})
        self.assertEqual(403, response.status_code)
        self.assertEqual("no-store", response.headers["Cache-Control"])
        self.assertEqual("no-referrer", response.headers["Referrer-Policy"])
        self.assertEqual(1, len(captured))
        for value in (captured[0], self.challenge_state["challenge_text"], "Read-only"):
            self.assertNotIn(value, response.get_data(as_text=True))
        with self.store._db() as conn:
            rows = conn.execute("SELECT payload,created_at,expires_at FROM finance_fints_challenge").fetchall()
        self.assertEqual(1, len(rows))
        self.assertTrue(rows[0]["payload"].startswith("enc:v1:"))
        self.assertGreater(rows[0]["expires_at"], rows[0]["created_at"])
        sync.assert_called_once()

    def test_report_duplicate_label_suffix_collision_is_unambiguous(self):
        from app.finance_sync_report import label_own_report_accounts
        first, second = 'acct-aaaaaaaa01234567', 'acct-bbbbbbbb01234567'
        accounts = [{'account_id': identifier, 'name': 'Same', 'active': 1}
                    for identifier in (first, second)]
        report = label_own_report_accounts(
            {'accounts': [{'account_id': identifier} for identifier in (first, second)],
             'previously_synced_account_ids': []}, accounts)
        labels = [row['display_account'] for row in report['accounts']]
        self.assertEqual(len(set(labels)), 2)
        for identifier, label in zip((first, second), labels):
            self.assertTrue(label.startswith('Same · '))
            self.assertNotIn(identifier, label)

    def _render_revocation_cases(self, challenge_mode):
        from flask import render_template
        account_id = self.mapping['account_id']
        other = self.store.create_account({'name': 'Alternate', 'kind': 'bank'}, 'sync-user')['account_id']
        with app.app_context():
            actor_id = db.get_db().execute("SELECT id FROM user WHERE username='sync-user'").fetchone()[0]
        marker = 'Private synthetic account purpose'
        report = {'connection_id': self.connection['connection_id'], 'fetched': 1,
                  'created': 0, 'existing': 1, 'possible_duplicates': 0,
                  'previously_synced_account_ids': [], 'coverage': 'not_verified', 'accounts': [
                      {'account_id': account_id, 'remote_account_id': self.mapping['remote_account_id'],
                       'start_date': '2026-10-01', 'end_date': '2026-10-31',
                       'fetched': 1, 'created': 0, 'existing': 1, 'possible_duplicates': 0,
                       'coverage': 'not_verified', 'transactions': [{'booking_date': '2026-10-02',
                           'counterparty_name': marker, 'purpose': marker, 'amount_cents': 100,
                           'currency': 'EUR', 'state': 'existing'}]}]}
        target = 'app.finance_web.render_template' if challenge_mode else 'app.finance_sync_report.render_template'
        for change in ('contacts', 'inactive', 'rename', 'reassign', 'owner'):
            with self.subTest(challenge=challenge_mode, change=change):
                rendered = []
                def render_then_change(template, **context):
                    body = render_template(template, **context)
                    if template != ('finance/sync_challenge.html' if challenge_mode else 'finance/sync_report.html'):
                        return body
                    if not challenge_mode and context.get('result') is None:
                        return body
                    rendered.append(context.get('challenge_token', marker))
                    if change == 'contacts':
                        conn = db.get_db()
                        conn.execute('INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES (?,?,0,CURRENT_TIMESTAMP)',
                                     (actor_id, 'contacts'))
                        conn.commit()
                    elif change == 'reassign':
                        self.store.map_remote_account(self.connection['connection_id'], self.mapping['remote_account_id'],
                                                      other, self.mapping['remote_iban'], 'sync-user')
                    else:
                        with self.store._db() as conn:
                            if change == 'inactive':
                                conn.execute('UPDATE finance_account SET active=0 WHERE account_id=?', (account_id,))
                            elif change == 'rename':
                                conn.execute('UPDATE finance_account SET name=? WHERE account_id=?', ('Renamed', account_id))
                            else:
                                conn.execute('UPDATE finance_account SET owner=? WHERE account_id=?', ('other', account_id))
                    return body
                interrupted = FinTSAuthenticationRequired('TAN required', challenge_state=dict(self.challenge_state),
                                                          challenge_text=self.challenge_state['challenge_text'])
                service_args = {'side_effect': interrupted} if challenge_mode else {'return_value': report}
                try:
                    with patch('app.finance_web.FinTSSyncService.sync_connection', **service_args) as service, \
                            patch(target, side_effect=render_then_change):
                        response = self.client.post(self.url, data={'pin': 'synthetic-pin'},
                                                    headers={'X-CSRF-Token': 'f' * 40})
                    self.assertEqual(1, len(rendered))
                    self.assertEqual(403 if challenge_mode or change == 'contacts' else 409, response.status_code)
                    self.assertEqual('no-store', response.headers['Cache-Control'])
                    self.assertEqual('no-referrer', response.headers['Referrer-Policy'])
                    body = response.get_data(as_text=True)
                    for value in (rendered[0], marker, 'Read-only', 'Freigabe für Umsatzabruf', 'data-sync-account-bookings', 'name="challenge_token"'):
                        self.assertNotIn(value, body)
                    service.assert_called_once()
                finally:
                    with app.app_context():
                        conn = db.get_db()
                        conn.execute("DELETE FROM user_permission WHERE user_id=? AND feature='contacts'", (actor_id,))
                        conn.commit()
                    with self.store._db() as conn:
                        conn.execute('UPDATE finance_account SET active=1,name=?,owner=? WHERE account_id=?',
                                     ('Read-only', 'sync-user', account_id))
                        conn.execute('DELETE FROM finance_fints_challenge')
                    self.store.map_remote_account(self.connection['connection_id'], self.mapping['remote_account_id'],
                                                  account_id, self.mapping['remote_iban'], 'sync-user')

    def test_report_rechecks_session_and_account_after_render(self):
        self._render_revocation_cases(False)

    def test_transaction_challenge_rechecks_session_and_account_after_render(self):
        self._render_revocation_cases(True)

    def test_transaction_resume_route_rejects_csrf_and_single_use(self):
        with app.app_context():
            token = self.store.create_fints_challenge(
                self.connection["connection_id"], self.challenge_state, "sync-user",
            )
        with patch("app.finance_web.FinTSSyncService.sync_connection") as sync:
            response = self.client.post(
                self.url + "/challenge",
                data={"challenge_token": token, "pin": "temporary-pin", "tan": "123456"},
            )
        self.assertEqual(403, response.status_code)
        sync.assert_not_called()

        result = {
            "connection_id": self.connection["connection_id"], "accounts": [],
            "fetched": 0, "created": 0, "existing": 0, "possible_duplicates": 0,
            "coverage": "not_verified", "previously_synced_account_ids": [],
        }
        with patch("app.finance_web.FinTSSyncService.sync_connection", return_value=result) as sync:
            response = self.client.post(
                self.url + "/challenge",
                data={"challenge_token": token, "pin": "temporary-pin", "tan": "123456"},
                headers={"X-CSRF-Token": "f" * 40},
            )
        self.assertEqual(200, response.status_code)
        sync.assert_called_once()
        with patch("app.finance_web.FinTSSyncService.sync_connection") as sync:
            response = self.client.post(
                self.url + "/challenge",
                data={"challenge_token": token, "pin": "temporary-pin", "tan": "123456"},
                headers={"X-CSRF-Token": "f" * 40},
            )
        self.assertEqual(302, response.status_code)
        sync.assert_not_called()


if __name__ == "__main__":
    unittest.main()
