"""MT940 counterparty identities must not depend on the order of IBAN candidates."""
import unittest

from app.finance_statements import parse_statement_bytes


class FinanceStatementMt940PartyTests(unittest.TestCase):
    @staticmethod
    def _row(details):
        raw = (
            ":20:FIXTURE\n:25:DE89370400440532013000\n"
            ":61:2609010901C10,00NTRFNONREF\n"
            f":86:{details}\n"
        ).encode()
        return parse_statement_bytes(raw, "party.sta")[0].transactions[0]

    def test_structured_account_wins_over_free_text_candidate(self):
        first = "DE12500105170648489890"
        second = "DE44500105175407324931"
        for a, b in ((first, second), (second, first)):
            with self.subTest(a=a, b=b):
                details = f"105?20Ref:{a}?31:{b}?32Sender"
                row = self._row(details)
                # ?31 is the structured counterparty account; the ?20
                # free-text IBAN is not sender provenance.
                self.assertEqual(b, row["counterparty_iban"])
                self.assertEqual("Sender", row["counterparty_name"])
                self.assertEqual(f"105 Ref:{a}", row["purpose"])
                self.assertEqual(details, row["raw"]["mt940_86"])

    def test_single_or_repeated_candidate_is_preserved(self):
        iban = "DE12500105170648489890"
        for details in (
            f"105?20Ref?31:{iban}?32Sender",
            f"105?20Ref:{iban}?31:{iban.lower()}?32Sender",
            f"105?20Ref?31:{iban[:4]} {iban[4:]}?32Sender",
        ):
            with self.subTest(details=details):
                self.assertEqual(iban, self._row(details)["counterparty_iban"])
        self.assertEqual("", self._row("105?20Ref?32Sender")["counterparty_iban"])

    def test_free_text_or_checksum_invalid_iban_is_not_a_known_sender(self):
        valid = "DE12500105170648489890"
        invalid = "DE12500105170648489891"
        # A purpose free-text IBAN can name anyone; only ?31 proves sender.
        row = self._row(f"105?20Ref:{valid}?32Sender")
        self.assertEqual("", row["counterparty_iban"])
        self.assertIn(valid, row["purpose"])
        # Checksum-invalid structured account stays unknown, never distinct.
        self.assertEqual("", self._row(f"105?20Ref?31:{invalid}?32Sender")["counterparty_iban"])

    def test_conflicting_structured_occurrences_stay_unknown(self):
        valid = "DE12500105170648489890"
        for other in ("DE12500105170648489891", "DE3600000000000000000",
                      "DE58A00000000000000000", "", "DE44500105175407324931"):
            for first, second in ((valid, other), (other, valid)):
                with self.subTest(first=first, second=second):
                    details = f"105?20Ref?31:{first}?31:{second}?32Sender"
                    row = self._row(details)
                    self.assertEqual("", row["counterparty_iban"])
                    self.assertEqual(details, row["raw"]["mt940_86"])
        self.assertEqual(valid, self._row(
            f"105?20Ref?31:{valid}?31:{valid.lower()}?32Sender"
        )["counterparty_iban"])
