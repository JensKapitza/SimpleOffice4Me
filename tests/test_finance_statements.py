import tempfile
import unittest
from pathlib import Path

from app.finance_statements import FinanceStatementImporter, parse_statement_bytes
from app.finance_store import FinanceStore


class FinanceStatementTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = FinanceStore(self.root)
        self.account = self.store.create_account({
            "name": "Girokonto", "kind": "bank", "institution": "Testbank",
            "iban": "DE89370400440532013000", "currency": "EUR",
        }, "jens")
        self.importer = FinanceStatementImporter(self.store)

    def tearDown(self):
        self.temp.cleanup()

    def test_csv_preview_and_commit_are_idempotent(self):
        raw = (
            "IBAN: DE89370400440532013000\n"
            "Buchungstag;Valuta;Auftraggeber/Empfänger;IBAN;Verwendungszweck;Betrag;Währung;EndToEndId\n"
            "01.09.2026;01.09.2026;Stadtwerke;DE12500105170648489890;Strom September;-85,40;EUR;E2E-1\n"
            "02.09.2026;02.09.2026;Arbeitgeber;;Gehalt;2500,00;EUR;E2E-2\n"
        ).encode()
        preview = self.importer.preview(raw, "konto.csv", "jens")
        self.assertEqual({"new": 2, "existing": 0, "possible_duplicate": 0, "unmatched_account": 0}, preview["summary"])
        result = self.importer.commit(raw, "konto.csv", "jens")
        self.assertEqual((2, 0), (result["created"], result["possible_duplicates"]))
        again = self.importer.commit(raw, "konto.csv", "jens")
        self.assertEqual("already_imported", again["status"])
        self.assertEqual(2, len(self.store.bank_transactions(self.account["account_id"], "jens")))

    def test_csv_uses_the_party_for_the_direction_not_own_iban(self):
        own, sender, recipient = "DE89370400440532013000", "DE12500105170648489890", "DE44500105175407324931"
        raw = (
            f"IBAN: {own}\n"
            "Buchungstag;Betrag;IBAN;Auftraggeber;Auftraggeber-IBAN;Empfänger;Empfänger-IBAN\n"
            f"30.09.2026;119,00;{own};Kunde A;{sender};Eigener Name;{own}\n"
            f"01.10.2026;-35,00;{own};Eigener Name;{own};Lieferant B;{recipient}\n"
            f"02.10.2026;42,00;{own};Kunde C;;Eigener Name;{own}\n"
        ).encode()
        parsed = parse_statement_bytes(raw, "multiple-ibans.csv")[0]
        self.assertEqual(own, parsed.account_iban)
        self.assertEqual([("Kunde A", sender), ("Lieferant B", recipient), ("Kunde C", "")],
                         [(row["counterparty_name"], row["counterparty_iban"]) for row in parsed.transactions])
        self.assertEqual(own, parsed.transactions[0]["raw"]["IBAN"])
        self.assertEqual(sender, parsed.transactions[0]["raw"]["Auftraggeber-IBAN"])
        self.assertEqual(3, self.importer.commit(raw, "multiple-ibans.csv", "jens")["created"])
        saved = self.store.bank_transactions(self.account["account_id"], "jens")
        self.assertEqual(["", recipient, sender], [row["counterparty_iban"] for row in saved])

    def test_csv_generic_iban_remains_compatible_except_known_own_account(self):
        own, sender = "DE89370400440532013000", "DE12500105170648489890"
        raw = (f"IBAN: {own}\nBuchungstag;Betrag;IBAN\n"
               f"30.09.2026;119,00;{sender}\n01.10.2026;30,00;{own}\n").encode()
        rows = parse_statement_bytes(raw, "legacy.csv")[0].transactions
        self.assertEqual([sender, ""], [row["counterparty_iban"] for row in rows])

    def test_camt_total_has_no_single_sender_or_component_reference(self):
        raw = b"""<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.08"><Stmt>
<Acct><Id><IBAN>DE89370400440532013000</IBAN></Id><Ccy>EUR</Ccy></Acct>
<Ntry><Amt Ccy="EUR">119.00</Amt><CdtDbtInd>CRDT</CdtDbtInd><BookgDt><Dt>2026-09-30</Dt></BookgDt>
<AcctSvcrRef>TOTAL-1</AcctSvcrRef><AddtlNtryInf>Two incoming credits</AddtlNtryInf><NtryDtls>
<TxDtls><Refs><AcctSvcrRef>PART-1</AcctSvcrRef><EndToEndId>PART-E2E</EndToEndId></Refs>
<RltdPties><Dbtr><Nm>Sender One</Nm></Dbtr><DbtrAcct><Id><IBAN>DE12500105170648489890</IBAN></Id></DbtrAcct>
</RltdPties><RmtInf><Ustrd>Invoice 581</Ustrd></RmtInf></TxDtls>
<TxDtls><RltdPties><Dbtr><Nm>Sender Two</Nm></Dbtr></RltdPties></TxDtls>
</NtryDtls></Ntry></Stmt></Document>"""
        statement = parse_statement_bytes(raw, "aggregate.xml")[0]
        self.assertEqual("DE89370400440532013000", statement.account_iban)
        self.assertEqual(1, len(statement.transactions))
        row = statement.transactions[0]
        self.assertEqual((11900, "TOTAL-1", "Two incoming credits"),
                         (row["amount_cents"], row["bank_transaction_id"], row["purpose"]))
        self.assertEqual(("", "", ""), (row["counterparty_name"], row["counterparty_iban"], row["end_to_end_id"]))
        self.assertIs(row["raw"]["camt_aggregate"], True)

    def test_csv_preamble_iban_accepts_long_separator_whitespace(self):
        raw = (
            "IBAN" + (" " * 100_000) + "DE89370400440532013000\n"
            "Buchungstag;Betrag;Verwendungszweck\n"
            "01.09.2026;-10,00;Test\n"
        ).encode()
        statement = parse_statement_bytes(raw, "long-preamble.csv")[0]
        self.assertEqual("DE89370400440532013000", statement.account_iban)

    def test_csv_preamble_preserves_spaces_in_long_iban(self):
        iban = "MT84 MALT 0110 0001 2345 MTLC AST0 01S"
        raw = (
            f"IBAN: {iban}\n"
            "Buchungstag;Betrag;Verwendungszweck\n"
            "01.09.2026;-10,00;Test\n"
        ).encode()

        statement = parse_statement_bytes(raw, "long-iban.csv")[0]

        self.assertEqual("".join(iban.split()), statement.account_iban)

    def test_csv_requires_explicit_account_when_statement_has_no_iban(self):
        raw = b"Buchungsdatum;Betrag;Verwendungszweck\n2026-09-01;-10,00;Test\n"
        preview = self.importer.preview(raw, "export.csv", "jens")
        self.assertEqual(1, preview["summary"]["unmatched_account"])
        with self.assertRaisesRegex(ValueError, "keinem vorhandenen Konto"):
            self.importer.commit(raw, "export.csv", "jens")
        result = self.importer.commit(raw, "export.csv", "jens", account_id=self.account["account_id"])
        self.assertEqual(1, result["created"])

    def test_csv_preamble_with_long_whitespace_does_not_trigger_slow_iban_match(self):
        raw = (
            "IBAN" + " " * 16_384 + "\n"
            "Buchungstag;Betrag;Verwendungszweck\n"
            "2026-09-01;-10,00;Test\n"
        ).encode()

        statement = parse_statement_bytes(raw, "export.csv")[0]

        self.assertEqual("", statement.account_iban)
        self.assertEqual(1, len(statement.transactions))

    def test_camt053_extracts_account_refs_and_transaction(self):
        raw = b'''<?xml version="1.0" encoding="UTF-8"?>
<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.08"><BkToCstmrStmt><Stmt>
<Id>STATEMENT-1</Id><Acct><Id><IBAN>DE89370400440532013000</IBAN></Id><Ccy>EUR</Ccy></Acct>
<Ntry><Amt Ccy="EUR">12.34</Amt><CdtDbtInd>DBIT</CdtDbtInd><BookgDt><Dt>2026-09-03</Dt></BookgDt><ValDt><Dt>2026-09-03</Dt></ValDt><AcctSvcrRef>BANK-1</AcctSvcrRef>
<NtryDtls><TxDtls><Refs><EndToEndId>E2E-CAMT</EndToEndId><MndtId>MANDATE-1</MndtId></Refs><RltdPties><Cdtr><Nm>Versicherung AG</Nm></Cdtr><CdtrAcct><Id><IBAN>DE12500105170648489890</IBAN></Id></CdtrAcct></RltdPties><RmtInf><Ustrd>Police 4711</Ustrd></RmtInf></TxDtls></NtryDtls></Ntry>
</Stmt></BkToCstmrStmt></Document>'''
        statements = parse_statement_bytes(raw, "statement.xml")
        self.assertEqual(1, len(statements))
        statement = statements[0]
        self.assertEqual("DE89370400440532013000", statement.account_iban)
        row = statement.transactions[0]
        self.assertEqual(-1234, row["amount_cents"])
        self.assertEqual("Versicherung AG", row["counterparty_name"])
        self.assertEqual("E2E-CAMT", row["end_to_end_id"])
        self.assertEqual("MANDATE-1", row["mandate_id"])

def test_camt_requires_valid_credit_debit_indicator_before_any_import(self):
        def entry(indicator):
            return (b'<Ntry><Amt Ccy="EUR">12.34</Amt>' + indicator
                    + b'<BookgDt><Dt>2026-09-03</Dt></BookgDt></Ntry>')

        prefix = (b'<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.08"><Stmt>'
                  b'<Acct><Id><IBAN>DE89370400440532013000</IBAN></Id><Ccy>EUR</Ccy></Acct>')
        suffix = b'</Stmt></Document>'
        credit = entry(b'<CdtDbtInd>CRDT</CdtDbtInd>')
        debit = entry(b'<CdtDbtInd>DBIT</CdtDbtInd>')
        valid = prefix + credit + debit + suffix
        rows = parse_statement_bytes(valid, "direction.xml")[0].transactions
        self.assertEqual([1234, -1234], [row["amount_cents"] for row in rows])
        for indicator in (b'', b'<CdtDbtInd/>', b'<CdtDbtInd>UNKNOWN</CdtDbtInd>',
                          b'<CdtDbtInd>CRD</CdtDbtInd>'):
            with self.subTest(indicator=indicator):
                raw = prefix + credit + entry(indicator) + suffix
                with self.assertRaisesRegex(ValueError, "Soll-/Haben"):
                    self.importer.preview(raw, "direction.xml", "jens")
                with self.assertRaisesRegex(ValueError, "Soll-/Haben"):
                    self.importer.commit(raw, "direction.xml", "jens")
                self.assertEqual([], self.store.bank_transactions(self.account["account_id"], "jens"))
        result = self.importer.commit(valid, "direction.xml", "jens")
        self.assertEqual(2, result["created"])

    def test_camt_requires_one_valid_unsigned_entry_amount_before_any_import(self):
        def entry(amount, direction=b"CRDT"):
            return (b"<Ntry>" + amount + b"<CdtDbtInd>" + direction
                    + b"</CdtDbtInd><BookgDt><Dt>2026-09-03</Dt></BookgDt></Ntry>")

        prefix = (b'<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.08"><Stmt>'
                  b'<Acct><Id><IBAN>DE89370400440532013000</IBAN></Id><Ccy>EUR</Ccy></Acct>')
        suffix = b'</Stmt></Document>'
        good = entry(b'<Amt Ccy="EUR">12.34</Amt>')
        for amount in (b'', b'<Amt/>', b'<Amt> </Amt>', b'<Amt>1e3</Amt>',
                       b'<Amt>12,34</Amt>', b'<Amt>-12.34</Amt>', b'<Amt>1 2.34</Amt>',
                       b'<Amt>EUR 12.34</Amt>', b'<Amt>12<X/>.34</Amt>',
                       b'<Amt>12</Amt><Amt>34</Amt>', '<Amt>1\u0662.34</Amt>'.encode(),
                       b'<Amt>' + b'0' * 101 + b'1</Amt>'):
            with self.subTest(amount=amount):
                raw = prefix + good + entry(amount) + suffix
                with self.assertRaisesRegex(ValueError, "CAMT.*Betrag"):
                    self.importer.preview(raw, "amount.xml", "jens")
                with self.assertRaisesRegex(ValueError, "CAMT.*Betrag"):
                    self.importer.commit(raw, "amount.xml", "jens")
                self.assertEqual([], self.store.bank_transactions(self.account["account_id"], "jens"))

        valid = prefix + good + entry(b'<Amt>+12.34</Amt>', b"DBIT") + suffix
        rows = parse_statement_bytes(valid, "amount.xml")[0].transactions
        self.assertEqual([1234, -1234], [row["amount_cents"] for row in rows])
        self.assertEqual(2, self.importer.commit(valid, "amount.xml", "jens")["created"])

    def test_camt_decimal_amount_lexical_forms_and_existing_range(self):
        prefix = b'<Document><Stmt><Ntry>'
        suffix = b'<CdtDbtInd>CRDT</CdtDbtInd><BookgDt><Dt>2026-09-03</Dt></BookgDt></Ntry></Stmt></Document>'
        for amount, expected in ((b".50", 50), (b"12.", 1200), (b"1.235", 124)):
            with self.subTest(amount=amount):
                raw = prefix + b"<Amt>" + amount + b"</Amt>" + suffix
                row = parse_statement_bytes(raw, "amount.xml")[0].transactions[0]
                self.assertEqual(expected, row["amount_cents"])
        for amount in (b"0.00", b"1000000000.00"):
            with self.subTest(amount=amount):
                raw = prefix + b"<Amt>" + amount + b"</Amt>" + suffix
                with self.assertRaises(ValueError):
                    parse_statement_bytes(raw, "amount.xml")

    def test_camt_rejects_malformed_explicit_currencies_before_import(self):
        def statement(account_currency, entry_currency):
            return (b'<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.08"><Stmt>'
                    b'<Acct><Id><IBAN>DE89370400440532013000</IBAN></Id>' + account_currency
                    + b'</Acct><Ntry><Amt Ccy="EUR">1.00</Amt><CdtDbtInd>CRDT</CdtDbtInd>'
                    b'<BookgDt><Dt>2026-09-03</Dt></BookgDt></Ntry><Ntry><Amt' + entry_currency
                    + b'>12.34</Amt><CdtDbtInd>CRDT</CdtDbtInd>'
                    b'<BookgDt><Dt>2026-09-04</Dt></BookgDt></Ntry></Stmt></Document>')

        cases = [(b'<Ccy>CHF</Ccy>', b' Ccy="' + value + b'"')
                 for value in (b'EURX', b'USD garbage', b'', b'   ', '\u00dfA'.encode(), b'E U R', b'123')]
        cases += [(value, b'') for value in (
            b'<Ccy>EURX</Ccy>', b'<Ccy/>', b'<Ccy>CHF<X/></Ccy>',
            b'<Ccy>CHF</Ccy><Ccy>USD</Ccy>', '<Ccy>\u00dfA</Ccy>'.encode(),
        )]
        for account_currency, entry_currency in cases:
            with self.subTest(account=account_currency, entry=entry_currency):
                raw = statement(account_currency, entry_currency)
                with self.assertRaisesRegex(ValueError, "CAMT.*Waehrung"):
                    self.importer.preview(raw, "currency.xml", "jens")
                with self.assertRaisesRegex(ValueError, "CAMT.*Waehrung"):
                    self.importer.commit(raw, "currency.xml", "jens")
                self.assertEqual([], self.store.bank_transactions(self.account["account_id"], "jens"))

    def test_camt_currency_defaults_and_explicit_entry_currency(self):
        for account, attr, expected in (
            (b'<Ccy>CHF</Ccy>', b'', 'CHF'),
            (b'<Ccy>CHF</Ccy>', b' Ccy="USD"', 'USD'),
            (b'', b'', 'EUR'),
            (b'<Ccy>chf</Ccy>', b' Ccy=" usd "', 'USD'),
        ):
            with self.subTest(account=account, attr=attr):
                raw = (b'<Document><Stmt><Acct>' + account + b'</Acct><Ntry><Amt' + attr
                       + b'>12.34</Amt><CdtDbtInd>CRDT</CdtDbtInd>'
                       b'<BookgDt><Dt>2026-09-03</Dt></BookgDt></Ntry></Stmt></Document>')
                parsed = parse_statement_bytes(raw, "currency.xml")[0]
                self.assertEqual(expected, parsed.transactions[0]["currency"])
