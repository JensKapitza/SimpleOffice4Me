import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.finance_match_adapters import invoice_candidates, obligation_candidates, proposals_for_transaction, rental_candidates
from app.finance_store import FinanceStore


class FinanceMatchAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = FinanceStore(self.root)
        self.account = self.store.create_account({"name": "Giro"}, "jens")

    def tearDown(self):
        self.temp.cleanup()

    @patch("app.finance_match_adapters.invoices")
    @patch("app.finance_match_adapters.invoice_state")
    @patch("app.finance_match_adapters.ContactStore")
    def test_open_invoice_becomes_candidate(self, contact_store, state, rows):
        rows.return_value = [{
            "invoice_id": "inv-1", "invoice_number": "RE-2026-0042",
            "contact_id": "c-1",
            "due_date": "2026-09-20", "buyer": {"name": "Kunde GmbH"},
            "totals": {"gross": "119.00"}, "status": "final"
        }]
        state.return_value = {"status": "open", "outstanding": "119.00"}
        contact_store.return_value.get.return_value = {"contact_id": "c-1"}
        contact_store.return_value.can_manage_contact.return_value = True
        candidates = invoice_candidates(self.root, "jens")
        self.assertEqual(1, len(candidates))
        self.assertEqual(11900, candidates[0].amount_cents)
        self.assertEqual("RE-2026-0042", candidates[0].reference)

    @patch("app.finance_match_adapters.ContactStore")
    @patch("app.finance_match_adapters.invoice_state")
    @patch("app.finance_match_adapters.invoices")
    def test_invoice_candidates_exclude_contacts_user_cannot_manage(self, rows, state, contact_store):
        rows.return_value = [
            {
                "invoice_id": "visible-invoice", "invoice_number": "RE-1",
                "contact_id": "visible", "due_date": "2026-09-20",
                "buyer": {"name": "Visible Customer"}, "totals": {"gross": "119.00"},
            },
            {
                "invoice_id": "hidden-invoice", "invoice_number": "RE-2",
                "contact_id": "hidden", "due_date": "2026-09-20",
                "buyer": {"name": "Hidden Customer"}, "totals": {"gross": "119.00"},
            },
        ]
        state.return_value = {"status": "open", "outstanding": "119.00"}
        contact_store.return_value.get.side_effect = lambda contact_id, actor: {"contact_id": contact_id}
        contact_store.return_value.can_manage_contact.side_effect = lambda contact, actor: contact["contact_id"] == "visible"

        candidates = invoice_candidates(self.root, "jens")

        self.assertEqual(["visible-invoice"], [candidate.source_id for candidate in candidates])
        self.assertEqual(
            [("visible", "jens"), ("hidden", "jens")],
            [call.args + (call.kwargs["actor"],) for call in contact_store.return_value.get.call_args_list],
        )

    def test_obligation_and_transaction_produce_explainable_proposal(self):
        obligation = self.store.create_obligation({
            "name": "Kita", "kind": "childcare", "direction": "expense",
            "amount_cents": 18500, "recurrence_unit": "monthly",
            "starts_on": "2026-01-01", "counterparty_name": "Kita Muster",
            "reference": "KITA-4711"
        }, "jens")
        tx, _ = self.store.import_bank_transaction({
            "account_id": self.account["account_id"], "booking_date": "2026-09-18",
            "amount_cents": -18500, "counterparty_name": "Kita Muster",
            "purpose": "KITA-4711 September"
        }, "jens")
        with patch("app.finance_match_adapters.invoices", return_value=[]):
            proposals = proposals_for_transaction(self.root, self.store, tx["transaction_id"], "jens")
        self.assertEqual(obligation["obligation_id"], proposals[0]["source_id"])
        self.assertGreaterEqual(proposals[0]["score"], 80)
        self.assertTrue(proposals[0]["reasons"])


    def test_csv_match_score_requires_explicit_directional_iban_evidence(self):
        iban = "DE89370400440532013000"
        obligation = self.store.create_obligation({
            "name": "Fixture", "kind": "subscription", "direction": "expense",
            "amount_cents": 1000, "recurrence_unit": "monthly",
            "starts_on": "2026-01-01", "counterparty_iban": iban,
        }, "jens")
        batch, _ = self.store.create_import_batch(
            self.account["account_id"], {"source_type": "csv", "source_name": "fixture.csv"}, "jens",
        )
        for index, (amount, raw, expected) in enumerate((
            (1000, {"IBAN": iban}, False),
            (-1000, {"IBAN": iban}, False),
            (1000, {"Auftraggeber-IBAN": iban}, True),
            (-1000, {"Empfänger-IBAN": iban}, True),
            (1000, {"Empfänger-IBAN": iban}, False),
            (1000, {"Auftraggeber-IBAN": iban, "Gegenkonto-IBAN": "DE12500105170648489890"}, False),
            (1000, {"Auftraggeber-IBAN": iban, "Z": "a" * 100000}, False),
        )):
            with self.subTest(index=index):
                tx, _ = self.store.import_bank_transaction({
                    "account_id": self.account["account_id"], "import_batch_id": batch["batch_id"],
                    "booking_date": "2026-09-18", "amount_cents": amount,
                    "bank_transaction_id": f"fixture-{index}", "counterparty_iban": iban, "raw": raw,
                }, "jens")
                before = self.store.bank_transaction(tx["transaction_id"], "jens")
                with patch("app.finance_match_adapters.invoices", return_value=[]):
                    proposals = proposals_for_transaction(self.root, self.store, tx["transaction_id"], "jens")
                proposal = next(p for p in proposals if p["source_id"] == obligation["obligation_id"])
                self.assertEqual(expected, "IBAN stimmt überein" in proposal["reasons"])
                self.assertEqual(70 if expected else 50, proposal["score"])
                self.assertEqual(before, self.store.bank_transaction(tx["transaction_id"], "jens"))

    @patch("app.finance_match_adapters.RentalBillingStore")
    @patch("app.finance_match_adapters.ContactStore")
    def test_rental_candidates_respect_contact_acl(self, contact_store, rental_store):
        rental_store.return_value.ledger.return_value = [
            {"ledger_id": "rent-1", "contact_id": "c-visible", "booked_on": "2026-09-01", "kind": "payment", "amount": "-500.00", "note": "Miete"},
            {"ledger_id": "rent-2", "contact_id": "c-hidden", "booked_on": "2026-09-01", "kind": "payment", "amount": "-500.00", "note": "Miete"},
        ]
        def get_contact(contact_id, actor=""):
            if contact_id == "c-hidden":
                raise ValueError("contact is not shared with this user")
            return {"fields": {"display_name": "Sichtbarer Mieter"}}
        contact_store.return_value.get.side_effect = get_contact
        candidates = rental_candidates(self.root, "jens")
        self.assertEqual(["rent-1"], [item.source_id for item in candidates])
        self.assertEqual("Sichtbarer Mieter", candidates[0].counterparty_name)



if __name__ == "__main__":
    unittest.main()
