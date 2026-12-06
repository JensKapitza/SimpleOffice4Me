from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from floor_access import ButtonBinding, Scope
from ring_ledger import MAX_COUNTER, RingLedger


class RingLedgerTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "synthetic.db"
        self.ledger = RingLedger(self.database)
        floor = Scope("test-site", "floor-1")
        self.bind = ButtonBinding("fixture-button", floor, ("entry", "hall"), "entry", 1)

    def test_exact_repeat_returns_original_receipt_after_restart_and_deadline(self):
        welcome = self.ledger.accept(self.bind, self.bind.device, 1, 100)
        reopened = RingLedger(self.database)
        repeated = reopened.accept(self.bind, self.bind.device, 1, 500)
        self.assertEqual((welcome.event, 100, False), (repeated.event, repeated.received, repeated.created))
        self.assertTrue(welcome.created)
        self.assertTrue(reopened.accept(self.bind, self.bind.device, 2, 501).created)
        self.assertIsNone(reopened.accept(self.bind, self.bind.device, 1, 501))

    def test_concurrent_retransmit_creates_one_receipt(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            receipts = list(pool.map(lambda unused: self.ledger.accept(self.bind, self.bind.device, 1, 360), range(12)))
        self.assertEqual(1, sum(row.created for row in receipts))
        self.assertEqual(1, len({row.event for row in receipts}))

    def test_reassign_never_retargets_a_repeat(self):
        self.ledger.accept(self.bind, self.bind.device, 1, 100)
        new_scope = Scope("test-site", "floor-2")
        updated = replace(self.bind, scope=new_scope, revision=2)
        self.assertIsNone(self.ledger.accept(updated, self.bind.device, 1, 101))
        self.assertTrue(self.ledger.accept(updated, self.bind.device, 2, 101).created)

    def test_invalid_counter_revoked_identity_and_backward_clock(self):
        for counter in (0, True, 1.0, MAX_COUNTER + 1):
            self.assertIsNone(self.ledger.accept(self.bind, self.bind.device, counter, 100))
        self.assertIsNone(self.ledger.accept(self.bind, "wrong", 1, 100))
        self.assertIsNone(self.ledger.accept(replace(self.bind, enabled=False), self.bind.device, 1, 100))
        self.assertTrue(self.ledger.accept(self.bind, self.bind.device, 1, 100).created)
        self.assertIsNone(self.ledger.accept(self.bind, self.bind.device, 2, 99))

    def test_two_paired_buttons_have_independent_high_water(self):
        other = replace(self.bind, device="fixture-button-2", scope=Scope("test-site", "floor-2"))
        a = self.ledger.accept(self.bind, self.bind.device, 8, 100)
        b = self.ledger.accept(other, other.device, 1, 100)
        self.assertTrue(a.created and b.created)
        self.assertNotEqual(a.event, b.event)

    def test_arrival_and_reconciliation_have_one_consistent_transaction_order(self):
        for counter in range(1, 21):
            with ThreadPoolExecutor(max_workers=2) as pool:
                arrival = pool.submit(self.ledger.accept, self.bind, self.bind.device, counter, 100)
                resolve = pool.submit(self.ledger.reconcile_after_disconnect, self.bind, self.bind.device, counter)
                booked, result = arrival.result(), resolve.result()
            if booked is not None:
                self.assertEqual(booked.event, result.receipt.event)
                self.assertFalse(result.receipt.created)
            else:
                self.assertIsNone(result.receipt)
                self.assertIsNone(self.ledger.accept(self.bind, self.bind.device, counter, 101))

    def test_reassignment_and_revocation_do_not_reveal_a_previous_receipt(self):
        self.ledger.accept(self.bind, self.bind.device, 1, 100)
        changed = replace(self.bind, scope=Scope("test-site", "floor-2"), revision=2)
        disabled = replace(self.bind, enabled=False)
        for binding, device in ((changed, changed.device), (disabled, disabled.device), (self.bind, "foreign")):
            self.assertIsNone(self.ledger.reconcile_after_disconnect(binding, device, 1))


if __name__ == "__main__":
    unittest.main()
