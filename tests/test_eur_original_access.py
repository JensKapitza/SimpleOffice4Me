"""The EÜR original guard must stay on the request-scoped document path."""

import sqlite3
import unittest
from contextlib import closing
from unittest.mock import Mock

from flask import Flask, g

from app.document_store import DocumentStore
from app.eur_original_access import receipt_original_visible


class EurOriginalAccessTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.documents = Mock(spec=DocumentStore)
        self.original = {"document_id": "original-fixture", "document_sha256": "a" * 64}
        self.documents.get_document.return_value = {
            "document_id": self.original["document_id"],
            "sha256": self.original["document_sha256"],
        }

    def test_absent_or_malformed_actor_cannot_trigger_canonical_lookup(self):
        self.assertFalse(receipt_original_visible(self.documents, self.original))
        with closing(sqlite3.connect(":memory:")) as db:
            db.row_factory = sqlite3.Row
            row_missing_role = db.execute("SELECT 'owner' AS username").fetchone()
            for user in (
                None, {}, {"unrelated": True}, row_missing_role,
                {"username": "owner"}, {"is_admin": 0},
                {"username": "", "is_admin": 0}, {"username": "  ", "is_admin": 0},
                {"username": " owner", "is_admin": 0},
                {"username": 42, "is_admin": 0}, {"username": "owner", "is_admin": None},
                {"username": "owner", "is_admin": "0"}, {"username": "owner", "is_admin": 2},
            ):
                with self.subTest(user=repr(user)), self.app.test_request_context():
                    g.user = user
                    self.assertFalse(receipt_original_visible(self.documents, self.original))
        self.documents.get_document.assert_not_called()

    def test_normal_sqlite_users_and_boolean_roles_use_the_canonical_lookup(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.row_factory = sqlite3.Row
            users = [
                db.execute("SELECT 'owner' AS username, ? AS is_admin", (role,)).fetchone()
                for role in (0, 1)
            ]
        for user in (*users, {"username": "owner", "is_admin": False}, {"username": "owner", "is_admin": True}):
            with self.subTest(user=repr(user)), self.app.test_request_context():
                self.documents.reset_mock()
                g.user = user
                self.assertTrue(receipt_original_visible(self.documents, self.original))
                self.documents.get_document.assert_called_once_with(self.original["document_id"])
