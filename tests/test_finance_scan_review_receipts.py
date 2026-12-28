"""Offline receipt contract; no finance association route or stored user data."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
import hashlib
import secrets
import sqlite3
import unittest
from unittest.mock import patch

from flask import Flask, g, session

from app.finance_scan_archived_source import ScanSource
from app.finance_scan_evidence_links import ReviewedScanRow
from app.finance_scan_review_receipts import (
    REVIEW_TTL_SECONDS, ScanReviewReceipts, review_request_identity, review_target,
)
from app.finance_store import FinanceStore


class MemoryFinance(FinanceStore):
    def __init__(self):
        self.connection = sqlite3.connect(":memory:")
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.initialize()

    @contextmanager
    def _db(self):
        with self.connection:
            yield self.connection


class ScanReviewReceiptsTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config.update(SECRET_KEY=secrets.token_urlsafe(32),
                               DATABASE="/synthetic/auth.sqlite3", DOCUMENT_ROOT="/synthetic/documents")
        self.auth = sqlite3.connect(":memory:")
        self.auth.row_factory = sqlite3.Row
        self.addCleanup(self.auth.close)
        self.auth.executescript("""
            CREATE TABLE user(id INTEGER,username TEXT,is_admin INTEGER,is_disabled INTEGER,auth_version INTEGER);
            INSERT INTO user VALUES(1,'analyst',0,0,1),(2,'owner',1,0,1);
            CREATE TABLE user_permission(user_id INTEGER,feature TEXT,enabled INTEGER);
        """)
        for module in ("app.finance_web_response", "app.access_control"):
            self.addCleanup(self._patch(module + ".get_db", return_value=self.auth).stop)
        self.csrf = secrets.token_urlsafe(32)
        self.identity = self.request_identity()
        self.finance = MemoryFinance()
        self.addCleanup(self.finance.connection.close)
        self.account = self.finance.create_account({"name": "Synthetic", "currency": "EUR"}, "analyst")["account_id"]
        self.foreign = self.finance.create_account({"name": "Foreign", "currency": "EUR"}, "owner")["account_id"]
        self.tx1 = self.booking("one")
        self.tx2 = self.booking("two")
        self.profile = hashlib.sha256(b"synthetic profile").hexdigest()[:32]
        digest = hashlib.sha256(b"synthetic evidence").hexdigest()
        self.row = ReviewedScanRow(self.account, "EUR", ScanSource("synthetic-document", digest, 1),
                                    2, digest, digest, digest, (2,), "2026-11-01", -500)
        self.target = self.build()
        self.now = 10.0
        self.receipts = ScanReviewReceipts(clock=lambda: self.now)

    def _patch(self, path, **kwargs):
        patcher = patch(path, **kwargs)
        patcher.start()
        return patcher

    def request_identity(self, *, csrf=None, supplied=None, user=1, version=1, method="POST", form=None):
        csrf = self.csrf if csrf is None else csrf
        supplied = csrf if supplied is None else supplied
        with self.app.test_request_context("/synthetic-review", method=method,
                                           headers={"X-CSRF-Token": supplied}, data=form):
            g.user = self.auth.execute("SELECT * FROM user WHERE id=?", (user,)).fetchone()
            session.update(user_id=user, auth_version=version, _csrf_token=csrf)
            return review_request_identity()

    def booking(self, ref, *, account=None, actor="analyst", amount=-500):
        account = account or self.account
        batch, _ = self.finance.create_import_batch(account, {"source_type": "csv", "source_name": "synthetic.csv"}, actor)
        tx, _ = self.finance.import_bank_transaction({"account_id": account, "import_batch_id": batch["batch_id"],
                    "booking_date": "2026-11-01", "amount_cents": amount, "currency": "EUR",
                    "bank_transaction_id": ref, "purpose": "Synthetic"}, actor)
        return tx["transaction_id"]

    def build(self, row=None, tx=None, profile=None, identity=None):
        return review_target(self.finance, identity or self.identity, profile or self.profile,
                             row or self.row, tx or self.tx1)

    def fresh(self, target):
        return self.request_identity(), self.build(target.selection.row, target.selection.transaction_id, target.profile_id)

    def issue(self):
        return self.receipts.issue(self.identity, self.target, current=self.fresh)

    def take(self, token, identity=None, current=None, confirmed=True):
        return self.receipts.consume(token, identity or self.identity, confirmed=confirmed,
                                     current=current or self.fresh)

    def money(self):
        return tuple(self.finance.connection.iterdump())

    def test_exact_canonical_booking_physical_page_and_one_use_no_write(self):
        before = self.money()
        second = self.build(tx=self.tx2)
        self.assertNotEqual(self.target, second)
        token = self.issue()
        self.assertEqual(self.target, self.take(token))
        with self.assertRaises(PermissionError):
            self.take(token)
        self.assertEqual(before, self.money())

    def test_cross_session_foreign_owner_and_installation_cannot_burn(self):
        token = self.issue()
        for identity in (self.request_identity(csrf=secrets.token_urlsafe(32)),
                         self.request_identity(user=2), replace(self.identity, installation="other")):
            with self.assertRaises(PermissionError):
                self.take(token, identity=identity)
        self.assertEqual(self.target, self.take(token))

    def test_csrf_get_and_auth_or_feature_revocation(self):
        for kwargs in ({"supplied": "wrong"}, {"method": "GET"}, {"version": 2},
                       {"form": {"_csrf_token": "wrong"}}):
            with self.assertRaises(PermissionError):
                self.request_identity(**kwargs)
        token = self.issue()
        self.auth.execute("INSERT INTO user_permission VALUES(1,'documents',0)")
        with self.assertRaises(PermissionError):
            self.take(token)
        self.auth.execute("DELETE FROM user_permission")
        with self.assertRaises(PermissionError):
            self.take(token)
        self.auth.execute("UPDATE user SET is_disabled=1 WHERE id=1")
        with self.assertRaises(PermissionError):
            self.request_identity()

    def test_profile_source_row_and_canonical_transaction_revalidation(self):
        variants = [
            self.build(profile=hashlib.sha256(b"other").hexdigest()[:32]),
            self.build(row=replace(self.row, profile_version=3)),
            self.build(row=replace(self.row, source=replace(self.row.source, physical_page=2))),
            self.build(row=replace(self.row, source=replace(self.row.source, revision_sha256="b" * 64))),
            self.build(row=replace(self.row, row_numbers=(3,))),
            self.build(tx=self.tx2),
        ]
        for changed in variants:
            token = self.issue()
            with self.assertRaises(PermissionError):
                self.take(token, current=lambda _: (self.identity, changed))
            with self.assertRaises(PermissionError):
                self.take(token)
        token = self.issue()
        self.finance.connection.execute("UPDATE finance_account SET name='Renamed' WHERE account_id=?", (self.account,))
        with self.assertRaises(PermissionError):
            self.take(token)
        token = self.receipts.issue(self.identity, self.build(), current=self.fresh)
        self.finance.connection.execute("UPDATE finance_bank_transaction SET purpose='Changed' WHERE transaction_id=?", (self.tx1,))
        with self.assertRaises(PermissionError):
            self.take(token)

    def test_foreign_wrong_or_inactive_account_never_resolves(self):
        foreign = self.booking("foreign", account=self.foreign, actor="owner")
        wrong = self.booking("wrong", amount=-501)
        for tx in (foreign, wrong, "absent"):
            with self.assertRaises(PermissionError):
                self.build(tx=tx)
        self.finance.connection.execute("UPDATE finance_account SET active=0 WHERE account_id=?", (self.account,))
        with self.assertRaises(PermissionError):
            self.build()

    def test_missing_ambiguous_callback_fails_closed(self):
        before = self.money()
        for callback in (None, lambda _: None, lambda _: (self.identity, (self.target, self.target))):
            with self.assertRaises(PermissionError):
                self.receipts.issue(self.identity, self.target, current=callback)
        token = self.issue()
        with self.assertRaises(PermissionError):
            self.take(token, current=lambda _: None)
        with self.assertRaises(PermissionError):
            self.take(token)
        self.assertEqual(before, self.money())

    def test_ttl_restart_capacity_and_failed_confirmation(self):
        token = self.issue()
        with self.assertRaises(PermissionError):
            self.take(token, confirmed=False)
        self.assertEqual(self.target, self.take(token))
        tokens = [self.issue() for _ in range(3)]
        with self.assertRaises(PermissionError):
            self.issue()
        restarted = ScanReviewReceipts(clock=lambda: self.now)
        with self.assertRaises(PermissionError):
            restarted.consume(tokens[0], self.identity, confirmed=True, current=self.fresh)
        self.now += REVIEW_TTL_SECONDS
        with self.assertRaises(PermissionError):
            self.take(tokens[0])
        self.assertEqual(self.target, self.take(self.issue()))

    def test_concurrent_same_token_only_one_receives_it(self):
        token = self.issue()

        def contender():
            try:
                return self.take(token, current=lambda _: (self.identity, self.target))
            except PermissionError:
                return None

        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(lambda _: contender(), range(16)))
        self.assertEqual(1, outcomes.count(self.target))
        self.assertEqual(15, outcomes.count(None))

    def test_callback_latency_cannot_extend_expiry(self):
        token = self.issue()

        def delayed(target):
            self.now += REVIEW_TTL_SECONDS
            return self.identity, target

        with self.assertRaises(PermissionError):
            self.take(token, current=delayed)

    def test_global_bound_opaque_token_and_callback_error(self):
        token = self.issue()
        self.assertRegex(token, r"^[A-Za-z0-9_-]{43}$")
        self.assertNotIn(token, self.receipts._pending)
        with patch("app.finance_scan_review_receipts.MAX_RECEIPTS", 1):
            with self.assertRaises(PermissionError):
                self.issue()

        def unavailable(_):
            raise RuntimeError("synthetic callback unavailable")

        with self.assertRaisesRegex(PermissionError, "^scan review unavailable$"):
            self.take(token, current=unavailable)
        with self.assertRaises(PermissionError):
            self.take(token)
        self.assertEqual(self.target, self.take(self.issue()))
