"""CSV record boundaries must not alter source transaction fields."""
import unittest

from app.finance_schema import confirmed_csv_counterparty_iban
from app.finance_statements import parse_statement_bytes


class FinanceStatementCsvRawTests(unittest.TestCase):
    def test_quoted_raw_fields_preserve_line_endings(self):
        for sep in ("\n", "\r\n", "\r"):
            with self.subTest(sep=repr(sep)):
                purpose = "first" + sep + "second\u2028third"
                raw = sep.join((
                    "IBAN: DE89370400440532013000",
                    "Buchungstag;Betrag;Verwendungszweck",
                    f'2026-09-01;10,00;"{purpose}"',
                    "2026-09-02;20,00;plain",
                    "",
                )).encode()
                statement = parse_statement_bytes(raw, "quoted.csv")[0]
                self.assertEqual("DE89370400440532013000", statement.account_iban)
                self.assertEqual(2, len(statement.transactions))
                self.assertEqual(purpose, statement.transactions[0]["raw"]["Verwendungszweck"])
                self.assertEqual("first second third", statement.transactions[0]["purpose"])

    def test_unquoted_unicode_separator_is_not_a_record_boundary(self):
        raw = (
            "Buchungstag;Betrag;Verwendungszweck\n"
            "2026-09-01;10,00;first\u2028second\n"
            "2026-09-02;20,00;plain\n"
        ).encode()
        rows = parse_statement_bytes(raw, "unicode.csv")[0].transactions
        self.assertEqual([1000, 2000], [row["amount_cents"] for row in rows])
        self.assertEqual("first\u2028second", rows[0]["raw"]["Verwendungszweck"])
        self.assertEqual("first second", rows[0]["purpose"])

    def test_explicit_counterparty_fallback_only_for_blank_directional_cell(self):
        own = "DE89370400440532013000"
        iban = "DE12500105170648489890"
        other = "DE44500105175407324931"
        for amount, sender, recipient, counterparty, expected, confirmed in (
            ("10,00", "", own, iban, iban, iban),
            ("-10,00", own, " ", iban, iban, iban),
            ("10,00", "invalid", own, iban, "", ""),
            ("-10,00", own, "invalid", iban, "", ""),
            ("10,00", other, own, iban, other, ""),
            ("-10,00", own, other, iban, other, ""),
            ("10,00", "", own, "", "", ""),
            ("-10,00", own, "", "", "", ""),
        ):
            with self.subTest(amount=amount, sender=sender, recipient=recipient, counterparty=counterparty):
                raw = ("Buchungstag;Betrag;Auftraggeber-IBAN;Empfänger-IBAN;Gegenkonto-IBAN;IBAN\n"
                       f"2026-09-01;{amount};{sender};{recipient};{counterparty};{other}\n").encode()
                row = parse_statement_bytes(raw, "fallback.csv")[0].transactions[0]
                self.assertEqual(expected, row["counterparty_iban"])
                self.assertEqual(confirmed, confirmed_csv_counterparty_iban(row))
                self.assertEqual(sender, row["raw"]["Auftraggeber-IBAN"])
                self.assertEqual(recipient, row["raw"]["Empfänger-IBAN"])
                self.assertEqual(counterparty, row["raw"]["Gegenkonto-IBAN"])
