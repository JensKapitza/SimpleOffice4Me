"""HTTP authorization and read-only contract for IMAP migration inventory."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bs4 import BeautifulSoup

from app import app, db as database
from app.mail_client import MailStore


class FakeInventoryImap:
    def __init__(self):
        self.calls = []

    def list(self):
        self.calls.append(("LIST",))
        return "OK", [b'(\\HasNoChildren) "/" INBOX']

    def status(self, folder, fields):
        self.calls.append(("STATUS", folder, fields))
        return "OK", [b'"INBOX" (MESSAGES 4 UNSEEN 1 UIDVALIDITY 123 UIDNEXT 999)']

    def logout(self):
        self.calls.append(("LOGOUT",))


class MailMigrationInventoryHttpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        keys = ("DATABASE", "DOCUMENT_ROOT", "TESTING", "TEST_CSRF_PROTECTION")
        self.saved = {key: app.config.get(key) for key in keys}
        app.config.update(
            TESTING=True,
            TEST_CSRF_PROTECTION=False,
            DATABASE=str(root / "users.sqlite"),
            DOCUMENT_ROOT=str(root / "documents"),
        )
        with app.app_context():
            database.ensure_auth_database()
        self.client = app.test_client()
        self.client.post("/auth/register", data={"username": "alice", "password": "alice-password-123"})
        self.client.post("/auth/login", data={"username": "alice", "password": "alice-password-123"})
        secret = app.config["SECRET_KEY"]
        secret = secret.encode("utf-8") if isinstance(secret, str) else bytes(secret)
        self.store = MailStore(app.config["DOCUMENT_ROOT"], secret)
        self.source = self._account("alice", "source-password", "source@example.test")
        self.target = self._account("alice", "target-password", "target@example.test")

    def tearDown(self):
        app.config.update(self.saved)

    def _account(self, owner, password, username):
        return self.store.save_account(owner, {
            "host": "imap.example.test", "port": 993, "security": "tls", "username": username,
            "folder": "INBOX",
        }, password, True)

    def test_inventory_requires_login_before_contacting_imap(self):
        client = app.test_client()
        with patch("app.mail_migration_inventory.ImapArchive._connect") as connect:
            response = client.post("/documents/mail/migration/inventory", data={
                "source_account_id": self.source["id"],
            })
        self.assertIn(response.status_code, (302, 401))
        connect.assert_not_called()

    def test_foreign_target_is_rejected_before_source_is_contacted(self):
        foreign = self._account("bob", "foreign-secret", "bob@example.test")
        with patch("app.mail_migration_inventory.ImapArchive._connect") as connect:
            response = self.client.post("/documents/mail/migration/inventory", data={
                "source_account_id": self.source["id"], "target_account_id": foreign["id"],
                "source_password": "source-password", "target_password": "foreign-secret",
            })
        self.assertEqual(302, response.status_code)
        connect.assert_not_called()

    def test_json_inventory_calls_only_list_status_logout_and_hides_credentials(self):
        source, target = FakeInventoryImap(), FakeInventoryImap()
        with patch("app.mail_migration_inventory.ImapArchive._connect", side_effect=[source, target]) as connect:
            response = self.client.post("/documents/mail/migration/inventory", data={
                "source_account_id": self.source["id"], "target_account_id": self.target["id"],
                "source_password": "source-password", "target_password": "target-password", "format": "json",
            })
        self.assertEqual(200, response.status_code)
        self.assertEqual("no-store", response.headers.get("Cache-Control"))
        self.assertEqual(2, connect.call_count)
        for fake in (source, target):
            self.assertEqual(["LIST", "STATUS", "LOGOUT"], [call[0] for call in fake.calls])
        data = response.get_data(as_text=True)
        self.assertIn('"messages":4', data)
        self.assertNotIn("source-password", data)
        self.assertNotIn("target-password", data)

    def test_same_remote_mailbox_is_rejected_without_imap_connection(self):
        same = self._account("alice", "other-local-secret", "source@example.test")
        with patch("app.mail_migration_inventory.ImapArchive._connect") as connect:
            response = self.client.post("/documents/mail/migration/inventory", data={
                "source_account_id": self.source["id"], "target_account_id": same["id"],
                "source_password": "source-password", "target_password": "other-local-secret",
            })
        self.assertEqual(302, response.status_code)
        connect.assert_not_called()

    def test_incomplete_target_is_not_reported_as_an_empty_mailbox(self):
        class IncompleteTarget(FakeInventoryImap):
            def status(self, folder, fields):
                self.calls.append(("STATUS", folder, fields))
                return "OK", [b'"INBOX" (MESSAGES 0 UNSEEN 0 UIDVALIDITY 123)']

        fields = {"source_account_id": self.source["id"], "target_account_id": self.target["id"]}
        clients = [client() for client in (FakeInventoryImap, IncompleteTarget) * 2]
        with patch("app.mail_migration_inventory.ImapArchive._connect", side_effect=clients):
            response = self.client.post("/documents/mail/migration/inventory", data=fields)
            download = self.client.post(
                "/documents/mail/migration/inventory", data={**fields, "format": "json"},
            )
        self.assertEqual(200, response.status_code)
        self.assertIn(b"alert-warning", response.data)
        self.assertTrue(b"Inventory incomplete" in response.data or b"Bestand unvollst" in response.data)
        self.assertEqual(200, download.status_code)
        report = download.get_json()
        self.assertTrue(report["source"]["complete"])
        self.assertFalse(report["target"]["complete"])
        self.assertEqual(0, report["target"]["checked"])
        self.assertEqual(4, report["rows"][0]["source_counts"]["messages"])
        self.assertIsNone(report["rows"][0]["target_counts"])
        self.assertIsNone(report["rows"][0]["difference"])
        for client in clients:
            self.assertEqual(["LIST", "STATUS", "LOGOUT"], [verb for verb, *_ in client.calls])

    def test_inventory_view_embeds_the_already_checked_report_for_download(self):
        class TargetImap(FakeInventoryImap):
            def status(self, folder, fields):
                code, rows = super().status(folder, fields)
                return code, [row.replace(b"MESSAGES 4", b"MESSAGES 2") for row in rows]

        source, target = FakeInventoryImap(), TargetImap()
        with patch("app.mail_migration_inventory.ImapArchive._connect", side_effect=[source, target]) as connect:
            page = self.client.post("/documents/mail/migration/inventory", data={
                "source_account_id": self.source["id"], "target_account_id": self.target["id"],
                "source_password": "source-password", "target_password": "target-password",
            })
        self.assertEqual(200, page.status_code)
        self.assertEqual("no-store", page.headers["Cache-Control"])
        dom = BeautifulSoup(page.data, "html.parser")
        self.assertEqual("-2", dom.select("tbody tr")[0].find_all("td")[4].get_text(strip=True))
        self.assertIsNotNone(dom.select_one("#imap-migration-attention-only"))
        self.assertIsNone(dom.select_one("tr[data-count-match]"))
        embedded = dom.select_one("#imap-migration-report-data")
        self.assertIsNotNone(embedded)
        self.assertEqual("application/json", embedded["type"])
        report = json.loads(embedded.string)
        self.assertIn(report["generated_at"], dom.get_text())
        self.assertEqual(4, report["source"]["messages"])
        self.assertEqual(2, report["target"]["messages"])
        self.assertEqual(-2, report["rows"][0]["difference"])
        self.assertFalse(report["content_verified"])
        self.assertNotIn("source-password", embedded.string)
        self.assertNotIn("target-password", embedded.string)
        self.assertEqual(2, connect.call_count)
        for connection in (source, target):
            self.assertEqual(["LIST", "STATUS", "LOGOUT"], [verb for verb, *_ in connection.calls])


    def test_equal_counts_mark_only_exactly_mapped_folders(self):
        class FixtureImap(FakeInventoryImap):
            def __init__(self, mailboxes):
                super().__init__()
                self.mailboxes = mailboxes

            def list(self):
                self.calls.append(("LIST",))
                return "OK", self.mailboxes

            def status(self, folder, fields):
                self.calls.append(("STATUS", folder, fields))
                return "OK", [
                    folder.encode("ascii") + b" (MESSAGES 4 UNSEEN 1 UIDVALIDITY 123 UIDNEXT 999)",
                ]

        source = FixtureImap([b'() "/" INBOX', b'(\\Sent) "/" Sent', b'() "/" Missing'])
        target = FixtureImap([b'() "/" INBOX', b'(\\Sent) "/" SentItems', b'() "/" Extra'])
        with patch("app.mail_migration_inventory.ImapArchive._connect", side_effect=[source, target]):
            response = self.client.post("/documents/mail/migration/inventory", data={
                "source_account_id": self.source["id"], "target_account_id": self.target["id"],
            })
        self.assertEqual(200, response.status_code)
        dom = BeautifulSoup(response.data, "html.parser")
        rows = {r.td.get_text(strip=True): r for r in dom.select("#imap-migration-rows tr")}
        self.assertEqual({"INBOX", "Sent", "Missing"}, set(rows))
        self.assertTrue(rows["INBOX"].has_attr("data-count-match"))
        for name in ("Sent", "Missing"):
            self.assertFalse(rows[name].has_attr("data-count-match"))
        report = json.loads(dom.select_one("#imap-migration-report-data").string)
        self.assertEqual(["Extra"], report["target_only"])
        self.assertIn("Extra", dom.get_text())
        self.assertEqual(3, len(report["rows"]))
