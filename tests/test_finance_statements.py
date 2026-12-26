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

    @staticmethod
    def _two_camt_statements(*, same_period=False):
        iban = "DE89370400440532013000"
        def statement(date, ref, amount):
            return f"""<Stmt><Acct><Id><IBAN>{iban}</IBAN></Id><Ccy>EUR</Ccy></Acct>
<Ntry><Amt Ccy="EUR">{amount}</Amt><CdtDbtInd>CRDT</CdtDbtInd><BookgDt><Dt>{date}</Dt></BookgDt>
<AcctSvcrRef>{ref}</AcctSvcrRef></Ntry></Stmt>"""
        return ('<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.08"><BkToCstmrStmt>'
                + statement("2026-10-01", "FIRST-FIXTURE", "10.00")
                + statement("2026-10-01" if same_period else "2026-11-02", "SECOND-FIXTURE", "20.00")
                + "</BkToCstmrStmt></Document>").encode()

    def test_same_file_same_account_distinct_camt_segments_are_idempotent(self):
        raw = self._two_camt_statements()
        account = self.account["account_id"]
        self.assertEqual(2, len(parse_statement_bytes(raw, "multiple.xml")))
        for index in (1, 0):
            result = self.importer.commit(raw, "multiple.xml", "jens", account_id=account, statement_index=index)
            self.assertEqual(("imported", 1), (result["status"], result["created"]))
            self.assertEqual(index, result["batch"]["statement_index"])
        self.store = FinanceStore(self.root)
        self.importer = FinanceStatementImporter(self.store)
        for index in (0, 1):
            self.assertEqual("already_imported", self.importer.commit(
                raw, "multiple.xml", "jens", account_id=account, statement_index=index)["status"])
        rows = self.store.bank_transactions(account, "jens")
        self.assertEqual({"FIRST-FIXTURE", "SECOND-FIXTURE"}, {r["bank_transaction_id"] for r in rows})
        self.assertEqual(3000, sum(r["amount_cents"] for r in rows))
        self.assertEqual(2, len({r["import_batch_id"] for r in rows}))

    def test_interrupted_statement_import_rolls_back_batch_and_rows(self):
        from unittest.mock import patch

        raw = ("IBAN: DE89370400440532013000\n"
               "Buchungstag;Betrag;Verwendungszweck\n"
               "01.09.2026;10,00;First\n02.09.2026;20,00;Second\n").encode()
        account = self.account["account_id"]
        original = self.store.import_bank_transaction
        calls = 0

        def interrupted(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("synthetic interrupted write")
            return original(*args, **kwargs)

        with patch.object(self.store, "import_bank_transaction", side_effect=interrupted):
            with self.assertRaises(OSError):
                self.importer.commit(raw, "multiple.csv", "jens", account_id=account)
        self.assertEqual([], self.store.bank_transactions(account, "jens"))
        self.assertEqual([], self.store.statement_imports(account, "jens"))
        result = self.importer.commit(raw, "multiple.csv", "jens", account_id=account)
        self.assertEqual(("imported", 2), (result["status"], result["created"]))
        self.assertEqual("already_imported", self.importer.commit(raw, "multiple.csv", "jens",
            account_id=account)["status"])
        self.assertEqual(2, len(self.store.bank_transactions(account, "jens")))

    def test_legacy_partial_import_does_not_claim_complete(self):
        import hashlib

        raw = ("IBAN: DE89370400440532013000\n"
               "Buchungstag;Betrag;Verwendungszweck\n"
               "01.09.2026;10,00;First\n02.09.2026;20,00;Second\n").encode()
        account = self.account["account_id"]
        statement = parse_statement_bytes(raw, "old.csv")[0]
        batch, _ = self.store.create_import_batch(account, {"source_type": statement.format,
            "file_sha256": hashlib.sha256(raw).hexdigest(),
            "period_start": statement.period_start, "period_end": statement.period_end,
            "row_count": len(statement.transactions)}, "jens")
        first, _ = self.store.import_bank_transaction({**statement.transactions[0], "account_id": account,
            "import_batch_id": batch["batch_id"]}, "jens")
        result = self.importer.commit(raw, "old.csv", "jens", account_id=account)
        self.assertEqual("legacy_recorded", result["status"])
        self.assertEqual(0, result["created"])
        self.assertIsNone(result["existing"])
        self.assertEqual(2, result["source_row_count"])
        self.assertEqual([first], self.store.bank_transactions(account, "jens"))

    def test_legacy_same_file_only_unique_segment_can_be_identified(self):
        import hashlib
        for ambiguous in (False, True):
            with self.subTest(ambiguous=ambiguous), tempfile.TemporaryDirectory() as root:
                store = FinanceStore(root)
                account = store.create_account({"name": "Legacy", "iban": self.account["iban"]}, "jens")["account_id"]
                raw = self._two_camt_statements(same_period=ambiguous)
                first = parse_statement_bytes(raw, "multiple.xml")[0]
                batch, _ = store.create_import_batch(account, {"source_type": first.format,
                    "file_sha256": hashlib.sha256(raw).hexdigest(),
                    "period_start": first.period_start, "period_end": first.period_end,
                    "row_count": len(first.transactions)}, "jens")
                store.import_bank_transaction({**first.transactions[0], "account_id": account,
                    "import_batch_id": batch["batch_id"]}, "jens")
                importer = FinanceStatementImporter(store)
                if ambiguous:
                    with self.assertRaisesRegex(ValueError, "Altimport"):
                        importer.commit(raw, "multiple.xml", "jens", account_id=account, statement_index=1)
                    self.assertEqual(1, len(store.bank_transactions(account, "jens")))
                else:
                    self.assertEqual("legacy_recorded", importer.commit(raw, "multiple.xml", "jens",
                        account_id=account, statement_index=0)["status"])
                    self.assertEqual("imported", importer.commit(raw, "multiple.xml", "jens",
                        account_id=account, statement_index=1)["status"])
                    self.assertEqual(2, len(store.bank_transactions(account, "jens")))
                    self.assertEqual("already_imported", importer.commit(raw, "multiple.xml", "jens",
                        account_id=account, statement_index=1)["status"])
                self.assertEqual(batch["batch_id"], next(r["import_batch_id"] for r in
                    store.bank_transactions(account, "jens") if r["bank_transaction_id"] == "FIRST-FIXTURE"))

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

    def test_camt052_report_is_supported(self):
        raw = b'''<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.052.001.08"><BkToCstmrAcctRpt><Rpt><Id>R1</Id><Acct><Id><IBAN>DE89370400440532013000</IBAN></Id><Ccy>EUR</Ccy></Acct><Ntry><Amt Ccy="EUR">1.00</Amt><CdtDbtInd>CRDT</CdtDbtInd><BookgDt><Dt>2026-09-04</Dt></BookgDt></Ntry></Rpt></BkToCstmrAcctRpt></Document>'''
        statement = parse_statement_bytes(raw, "camt052.xml")[0]
        self.assertEqual(100, statement.transactions[0]["amount_cents"])

    def test_mt940_parses_debit_and_structured_purpose(self):
        raw = (
            ":20:STARTUMSE\n:25:DE89370400440532013000\n:28C:00001/001\n"
            ":60F:C260831EUR1000,00\n"
            ":61:2609010901D85,40NDDTNONREF//BANKREF1\n"
            ":86:105?00LASTSCHRIFT?20STROM SEPTEMBER?32STADTWERKE\n"
            ":62F:C260901EUR914,60\n"
        ).encode("ascii")
        statement = parse_statement_bytes(raw, "konto.sta")[0]
        self.assertEqual("mt940", statement.format)
        self.assertEqual("DE89370400440532013000", statement.account_iban)
        row = statement.transactions[0]
        self.assertEqual(-8540, row["amount_cents"])
        self.assertEqual("BANKREF1", row["bank_transaction_id"])
        self.assertIn("STROM SEPTEMBER", row["purpose"])
        self.assertEqual("STADTWERKE", row["counterparty_name"])

    def test_preview_marks_existing_bank_id_without_writing(self):
        raw = (
            "Buchungsdatum;Betrag;Verwendungszweck;Transaktions-ID\n"
            "2026-09-01;-10,00;Test;BANK-EXISTING\n"
        ).encode()
        first = self.importer.commit(raw, "first.csv", "jens", account_id=self.account["account_id"])
        self.assertEqual(1, first["created"])
        same_rows_other_file = raw + b"\n"
        preview = self.importer.preview(same_rows_other_file, "second.csv", "jens", account_id=self.account["account_id"])
        self.assertEqual(1, preview["summary"]["existing"])
        self.assertEqual(1, len(self.store.bank_transactions(self.account["account_id"], "jens")))


if __name__ == "__main__":
    unittest.main()
