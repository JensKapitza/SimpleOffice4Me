import json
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

    def test_csv_rejects_ambiguous_headers_before_import(self):
        for columns in (
            "Betrag;Betrag",
            "Betrag;Amount",
            "Betrag;Auftraggeber-IBAN;Auftraggeber IBAN",
            "Betrag;Auftraggeber-IBAN;PayerIBAN",
            "Betrag;EndToEndId;EndToEndReference",
            "Betrag;Unbekannt;Unbekannt",
        ):
            with self.subTest(columns=columns):
                header = "Buchungstag;" + columns
                row = "2026-09-01;10,00" + ";DE12500105170648489890" * (columns.count(";"))
                raw = ("IBAN: DE89370400440532013000\n" + header + "\n" + row + "\n").encode()
                with self.assertRaisesRegex(ValueError, "mehrdeutige Spaltenüberschriften"):
                    self.importer.preview(raw, "ambiguous.csv", "jens")
                with self.assertRaisesRegex(ValueError, "mehrdeutige Spaltenüberschriften"):
                    self.importer.commit(raw, "ambiguous.csv", "jens")
                self.assertEqual([], self.store.bank_transactions(self.account["account_id"], "jens"))

    def test_csv_rejects_malformed_rows_before_creating_import_batch(self):
        prefix = (
            "IBAN: DE89370400440532013000\n"
            "Buchungstag;Betrag;Verwendungszweck\n"
            "2026-09-01;10,00;Valid\n"
        )
        for row, error in (
            ("2026-09-02;20,00;extra;unexpected", "Spaltenanzahl"),
            ("2026-09-02;20,00", "Spaltenanzahl"),
            (";20,00;undated", "Buchungsdatum"),
            ("   ;20,00;undated", "Buchungsdatum"),
        ):
            with self.subTest(row=row):
                raw = (prefix + row + "\n").encode()
                with self.assertRaisesRegex(ValueError, error):
                    self.importer.preview(raw, "malformed.csv", "jens")
                with self.assertRaisesRegex(ValueError, error):
                    self.importer.commit(raw, "malformed.csv", "jens")
                account_id = self.account["account_id"]
                self.assertEqual([], self.store.bank_transactions(account_id, "jens"))
                self.assertEqual([], self.store.statement_imports(account_id, "jens"))

    def test_csv_rejects_amounts_that_would_be_silently_reinterpreted(self):
        prefix = (
            "IBAN: DE89370400440532013000\n"
            "Buchungstag;Betrag;Verwendungszweck\n"
            "2026-09-01;10,00;Valid\n"
        )
        for amount in ("(10,00)", "1e3", "10abc99", "10,00+", "1 2,00",
                       "1.23,45", "1,23.45", "EUR 10,00"):
            with self.subTest(amount=amount):
                raw = (prefix + f"2026-09-02;{amount};Invalid\n").encode()
                with self.assertRaisesRegex(ValueError, "CSV-Betrag"):
                    self.importer.preview(raw, "invalid.csv", "jens")
                with self.assertRaisesRegex(ValueError, "CSV-Betrag"):
                    self.importer.commit(raw, "invalid.csv", "jens")
                account_id = self.account["account_id"]
                self.assertEqual([], self.store.bank_transactions(account_id, "jens"))
                self.assertEqual([], self.store.statement_imports(account_id, "jens"))

    def test_csv_preserves_valid_signed_and_grouped_amounts(self):
        for amount, cents in (("+1.234,56", 123456), ("-1,234.56", -123456),
                              ("1 234,56", 123456), ("1\u00a0234.56", 123456),
                              ("-0,50", -50), ("2500,00", 250000), (".50", 50)):
            with self.subTest(amount=amount):
                raw = (
                    "Buchungstag;Betrag;Verwendungszweck\n"
                    f"2026-09-01;{amount};Valid\n"
                ).encode()
                row = parse_statement_bytes(raw, "valid.csv")[0].transactions[0]
                self.assertEqual(cents, row["amount_cents"])

    def test_csv_preserves_quoted_delimiters_and_empty_optional_cells(self):
        raw = (
            "IBAN: DE89370400440532013000\n"
            "Buchungstag;Betrag;Verwendungszweck\n"
            '2026-09-01;10,00;"A; B"\n'
            ";;\n"
            "2026-09-02;20,00;\n"
        ).encode()
        parsed = parse_statement_bytes(raw, "valid.csv")[0]
        self.assertEqual([(1000, "A; B"), (2000, "")],
                         [(row["amount_cents"], row["purpose"]) for row in parsed.transactions])
        self.assertEqual(2, self.importer.commit(raw, "valid.csv", "jens")["created"])

    def test_csv_distinct_party_fields_and_descriptive_aliases_remain_supported(self):
        own, sender, recipient = "DE89370400440532013000", "DE12500105170648489890", "DE44500105175407324931"
        raw = (
            f"IBAN: {own}\n"
            "Buchungstag;Betrag;IBAN;Auftraggeber-IBAN;Empfänger-IBAN;Gegenkonto-IBAN;Buchungstext;Verwendungszweck\n"
            f"2026-09-01;10,00;{own};{sender};{own};{recipient};Überweisung;Rechnung\n"
        ).encode()
        row = parse_statement_bytes(raw, "distinct.csv")[0].transactions[0]
        self.assertEqual((1000, sender, "Rechnung"), (row["amount_cents"], row["counterparty_iban"], row["purpose"]))
        self.assertEqual("Überweisung", row["raw"]["Buchungstext"])
        self.assertEqual(1, self.importer.commit(raw, "distinct.csv", "jens")["created"])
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

    def test_csv_preview_marks_unverified_counterparty_without_rewriting_source(self):
        iban = "DE12500105170648489890"
        for amount, header, expected in (
            ("10,00", "IBAN", True),
            ("-10,00", "IBAN", True),
            ("10,00", "Auftraggeber-IBAN", False),
            ("-10,00", "Empfänger-IBAN", False),
        ):
            with self.subTest(amount=amount, header=header):
                raw = (f"Buchungstag;Betrag;{header}\n2026-09-01;{amount};{iban}\n").encode()
                preview = self.importer.preview(raw, "fixture.csv", "jens",
                                                 account_id=self.account["account_id"])
                row = preview["statements"][0]["transactions"][0]
                self.assertEqual(expected, row["counterparty_iban_unverified"])
                self.assertEqual(iban, row["raw"][header])
                self.assertEqual(iban, row["counterparty_iban"])
        self.assertEqual([], self.store.bank_transactions(self.account["account_id"], "jens"))

    def test_csv_sender_provenance_warns_in_both_import_orders(self):
        own = "DE89370400440532013000"
        sender = "DE12500105170648489890"
        other = "DE44500105175407324931"

        def statement(header, iban):
            return (f"Buchungstag;Betrag;{header};EndToEndId\n"
                    f"2026-09-01;10,00;{iban};E2E-PROVENANCE\n").encode()

        explicit = statement("Auftraggeber-IBAN", sender)
        for uncertain in (statement("IBAN", own), statement("IBAN", other),
                          statement("Auftraggeber-IBAN;Gegenkonto-IBAN", f"{other};{own}")):
            for first, second in ((explicit, uncertain), (uncertain, explicit)):
                with self.subTest(first=first, second=second), tempfile.TemporaryDirectory() as root:
                    store = FinanceStore(Path(root))
                    account = store.create_account({"name": "Test", "kind": "bank", "iban": own}, "jens")
                    importer = FinanceStatementImporter(store)
                    account_id = account["account_id"]
                    self.assertEqual(1, importer.commit(first, "one.csv", "jens", account_id=account_id)["created"])
                    before = store.bank_transactions(account_id, "jens")
                    preview = importer.preview(second, "two.csv", "jens", account_id=account_id)
                    self.assertEqual(1, preview["summary"]["possible_duplicate"])
                    self.assertEqual(before, store.bank_transactions(account_id, "jens"))
                    result = importer.commit(second, "two.csv", "jens", account_id=account_id)
                    self.assertEqual((0, 1), (result["created"], result["possible_duplicates"]))
                    self.assertEqual(2, len(store.bank_transactions(account_id, "jens")))
                    self.assertIn(before[0], store.bank_transactions(account_id, "jens"))
                    self.assertEqual(preview["statements"][0]["transactions"][0]["raw"],
                                     json.loads(result["transactions"][0]["raw_json"]))

    def test_csv_explicit_distinct_senders_still_separate(self):
        for header, iban in (("Auftraggeber-IBAN", "DE12500105170648489890"),
                             ("Gegenkonto-IBAN", "DE44500105175407324931")):
            raw = (f"Buchungstag;Betrag;{header};EndToEndId\n"
                   f"2026-09-01;10,00;{iban};E2E-EXPLICIT\n").encode()
            account_id = self.account["account_id"]
            self.assertEqual(1, self.importer.preview(raw, "explicit.csv", "jens",
                                                     account_id=account_id)["summary"]["new"])
            self.assertEqual(1, self.importer.commit(raw, "explicit.csv", "jens",
                                                    account_id=account_id)["created"])

    def test_csv_blank_directional_iban_uses_explicit_counterparty_in_preview_and_commit(self):
        own = "DE89370400440532013000"
        for iban in ("DE12500105170648489890", "DE44500105175407324931"):
            raw = (f"Buchungstag;Betrag;Auftraggeber-IBAN;Empfänger-IBAN;Gegenkonto-IBAN;EndToEndId\n"
                   f"2026-09-01;10,00; ;{own};{iban};E2E-BLANK\n").encode()
            account_id = self.account["account_id"]
            preview = self.importer.preview(raw, "blank.csv", "jens", account_id=account_id)
            row = preview["statements"][0]["transactions"][0]
            self.assertEqual(iban, row["counterparty_iban"])
            self.assertFalse(row["counterparty_iban_unverified"])
            self.assertEqual(1, preview["summary"]["new"])
            self.assertEqual(" ", row["raw"]["Auftraggeber-IBAN"])
            result = self.importer.commit(raw, "blank.csv", "jens", account_id=account_id)
            self.assertEqual(1, result["created"])
            self.assertEqual(iban, result["transactions"][0]["counterparty_iban"])
            self.assertEqual(row["raw"], json.loads(result["transactions"][0]["raw_json"]))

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

    def test_csv_rejects_conflicting_preamble_accounts_before_import(self):
        own, other = "DE89370400440532013000", "DE12500105170648489890"
        other_account = self.store.create_account({
            "name": "Zweites Testkonto", "kind": "bank", "institution": "Testbank",
            "iban": other, "currency": "EUR",
        }, "jens")
        account_ids = (self.account["account_id"], other_account["account_id"])
        for first, second in ((own, other), (other, own)):
            raw = (
                f"IBAN: {first}\nIBAN: {second}\n"
                "Buchungstag;Betrag;Verwendungszweck\n"
                "2026-09-01;10,00;Test\n"
            ).encode()
            for selected in ("", *account_ids):
                with self.subTest(first=first, selected=selected):
                    with self.assertRaisesRegex(ValueError, "widerspruechliche Konto-IBANs"):
                        self.importer.preview(raw, "conflict.csv", "jens", account_id=selected)
                    with self.assertRaisesRegex(ValueError, "widerspruechliche Konto-IBANs"):
                        self.importer.commit(raw, "conflict.csv", "jens", account_id=selected)
                    for account_id in account_ids:
                        self.assertEqual([], self.store.bank_transactions(account_id, "jens"))
                        self.assertEqual([], self.store.statement_imports(account_id, "jens"))

    def test_csv_accepts_repeated_identical_normalized_preamble_account(self):
        raw = (
            "IBAN: DE89370400440532013000\n"
            "IBAN: de89 3704 0044 0532 0130 00\n"
            "Buchungstag;Betrag;Verwendungszweck\n"
            "2026-09-01;10,00;Test\n"
        ).encode()
        parsed = parse_statement_bytes(raw, "repeated.csv")[0]
        self.assertEqual("DE89370400440532013000", parsed.account_iban)
        self.assertEqual(1, self.importer.commit(raw, "repeated.csv", "jens")["created"])

    def test_csv_rejects_malformed_currency_before_import(self):
        heading = "Buchungstag;Betrag;Währung\n"
        account_id = self.account["account_id"]
        for malformed in ("EURUSD", "USD extra", "EUR1", "USD$", "EU R", "ßD", "   "):
            raw = (heading + "2026-09-01;10,00;EUR\n"
                   + f"2026-09-02;10,00;{malformed}\n").encode()
            with self.subTest(currency=malformed):
                with self.assertRaisesRegex(ValueError, "ungültiger Währung"):
                    self.importer.preview(raw, "currency.csv", "jens", account_id=account_id)
                with self.assertRaisesRegex(ValueError, "ungültiger Währung"):
                    self.importer.commit(raw, "currency.csv", "jens", account_id=account_id)
                self.assertEqual([], self.store.bank_transactions(account_id, "jens"))
                self.assertEqual([], self.store.statement_imports(account_id, "jens"))

    def test_csv_accepts_valid_currency_and_preserves_empty_field_fallback(self):
        raw = ("Buchungstag;Betrag;Währung\n"
               "2026-09-01;10,00;\n"
               "2026-09-02;10,00; usd \n"
               "2026-09-03;10,00;\n"
               "2026-09-04;10,00;GbP\n").encode()
        parsed = parse_statement_bytes(raw, "currency.csv")[0]
        self.assertEqual(["EUR", "USD", "USD", "GBP"],
                         [row["currency"] for row in parsed.transactions])
        self.assertEqual("EUR", parse_statement_bytes(
            b"Buchungstag;Betrag\n2026-09-01;10,00\n", "default.csv")[0].transactions[0]["currency"])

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

    def test_camt_optional_counterparty_requires_unambiguous_direct_identity(self):
        sender = "DE12500105170648489890"
        other = "DE44500105175407324931"
        account = f"<DbtrAcct><Id><IBAN>{sender}</IBAN></Id></DbtrAcct>"
        other_account = f"<DbtrAcct><Id><IBAN>{other}</IBAN></Id></DbtrAcct>"
        related = f"<RltdPties><Dbtr><Nm>Sender</Nm></Dbtr>{account}</RltdPties>"
        for fragment in (
            f"<RltdPties>{account}{other_account}</RltdPties>",
            f"<RltdPties><DbtrAcct><Id><IBAN>{sender}</IBAN></Id><Id><IBAN>{other}</IBAN></Id></DbtrAcct></RltdPties>",
            f"<RltdPties><DbtrAcct><Id><IBAN>{sender}</IBAN><IBAN>{other}</IBAN></Id></DbtrAcct></RltdPties>",
            f"<RltdPties><DbtrAcct><Id><Othr><Id>123</Id><IBAN>{sender}</IBAN></Othr></Id></DbtrAcct></RltdPties>",
            f"<RltdPties><DbtrAcct><Id><IBAN>{sender}<X/></IBAN></Id></DbtrAcct></RltdPties>",
            related + f"<RltdPties>{other_account}</RltdPties>",
            f"<Prtry>{related}</Prtry>",
            f"<RltdPties><DbtrAcct><Prtry><IBAN>{sender}</IBAN></Prtry></DbtrAcct></RltdPties>",
        ):
            with self.subTest(fragment=fragment):
                row = parse_statement_bytes(self._camt_sender_fixture(fragment), "sender.xml")[0].transactions[0]
                self.assertEqual("", row["counterparty_iban"])
                self.assertEqual(1000, row["amount_cents"])
        row = parse_statement_bytes(self._camt_sender_fixture(related), "sender.xml")[0].transactions[0]
        self.assertEqual(("Sender", sender), (row["counterparty_name"], row["counterparty_iban"]))

    @staticmethod
    def _camt_sender_fixture(fragment):
        return (
            '<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.08"><Stmt>'
            '<Acct><Id><IBAN>DE89370400440532013000</IBAN></Id></Acct>'
            '<Ntry><Amt>10.00</Amt><CdtDbtInd>CRDT</CdtDbtInd>'
            '<BookgDt><Dt>2026-09-03</Dt></BookgDt><NtryDtls><TxDtls>'
            '<Refs><EndToEndId>SYNTHETIC-E2E</EndToEndId></Refs>'
            + fragment + '</TxDtls></NtryDtls></Ntry></Stmt></Document>'
        ).encode()

    def test_camt_ambiguous_sender_does_not_suppress_reference_duplicate_warning(self):
        sender = "DE12500105170648489890"
        other = "DE44500105175407324931"
        first = self._camt_sender_fixture(f"<RltdPties><DbtrAcct><Id><IBAN>{sender}</IBAN></Id></DbtrAcct></RltdPties>")
        second = self._camt_sender_fixture(
            f"<RltdPties><DbtrAcct><Id><IBAN>{other}</IBAN></Id></DbtrAcct>"
            f"<DbtrAcct><Id><IBAN>{sender}</IBAN></Id></DbtrAcct></RltdPties>"
        )
        self.assertEqual(1, self.importer.commit(first, "one.xml", "jens")["created"])
        before = self.store.bank_transactions(self.account["account_id"], "jens")
        self.assertEqual(1, self.importer.preview(second, "two.xml", "jens")["summary"]["possible_duplicate"])
        self.assertEqual(before, self.store.bank_transactions(self.account["account_id"], "jens"))
        result = self.importer.commit(second, "two.xml", "jens")
        self.assertEqual((0, 0, 1), (result["created"], result["existing"], result["possible_duplicates"]))
        self.assertEqual("", result["transactions"][0]["counterparty_iban"])
        after = self.store.bank_transactions(self.account["account_id"], "jens")
        self.assertEqual(2, len(after))
        self.assertIn(before[0], after)

    def test_checksum_invalid_sender_never_suppresses_duplicate_warning(self):
        valid = "DE12500105170648489890"
        invalid_senders = (
            "DE12500105170648489891",  # checksum mismatch
            "ZZ66000000000000000000",  # mod-97 passes, unregistered country
            "DE3600000000000000000",   # mod-97 passes, too short for DE
            "DE360000000000000000000", # mod-97 passes, too long for DE
            "DEF7000000000000000000",  # mod-97 passes, alphabetic check digit
            "DE58A00000000000000000",  # mod-97 passes, alphabetic German BBAN
        )
        def statement(sender):
            return (
                "IBAN: DE89370400440532013000\n"
                "Buchungstag;Betrag;Auftraggeber-IBAN;Verwendungszweck;EndToEndId\n"
                f"2026-09-01;10,00;{sender};Rechnung;E2E-CHECKSUM\n"
            ).encode()
        pairs = [(first, second) for invalid in invalid_senders
                 for first, second in ((valid, invalid), (invalid, valid))]
        for first, second in pairs:
            with self.subTest(first=first, second=second):
                with tempfile.TemporaryDirectory() as root:
                    store = FinanceStore(Path(root))
                    store.create_account({
                        "name": "Girokonto", "kind": "bank", "institution": "Testbank",
                        "iban": "DE89370400440532013000", "currency": "EUR",
                    }, "jens")
                    importer = FinanceStatementImporter(store)
                    self.assertEqual(1, importer.commit(statement(first), "one.csv", "jens")["created"])
                    preview = importer.preview(statement(second), "two.csv", "jens")
                    self.assertEqual(1, preview["summary"]["possible_duplicate"])
                    result = importer.commit(statement(second), "two.csv", "jens")
                    self.assertEqual((0, 1), (result["created"], result["possible_duplicates"]))

    def test_camt_rejects_ambiguous_receiving_account_before_import(self):
        own = b"<IBAN>DE89370400440532013000</IBAN>"
        other = b"<IBAN>DE12500105170648489890</IBAN>"
        valid = b"<Acct><Id>" + own + b"</Id></Acct>"
        entry = (b"<Ntry><Amt>1.00</Amt><CdtDbtInd>CRDT</CdtDbtInd>"
                 b"<BookgDt><Dt>2026-09-03</Dt></BookgDt></Ntry>")
        cases = (
            valid + b"<Acct><Id>" + other + b"</Id></Acct>",
            valid + valid,
            b"<Acct><Id>" + own + b"</Id><Id>" + other + b"</Id></Acct>",
            b"<Acct><Id>" + own + other + b"</Id></Acct>",
            b"<Acct><Id>" + own + b"<Othr><Id>123</Id></Othr></Id></Acct>",
            b"<Acct><Id><IBAN>bad</IBAN></Id></Acct>",
            b"<Acct><Id><IBAN/></Id></Acct>",
            b"<Acct><Id><IBAN>DE89370400440532013000<X/></IBAN></Id></Acct>",
        )
        for fragment in cases:
            with self.subTest(fragment=fragment):
                raw = (b"<Document><Stmt>" + valid + entry + b"</Stmt><Stmt>"
                       + fragment + entry + b"</Stmt></Document>")
                with self.assertRaisesRegex(ValueError, "CAMT-Konto"):
                    self.importer.preview(raw, "account.xml", "jens", account_id=self.account["account_id"])
                with self.assertRaisesRegex(ValueError, "CAMT-Konto"):
                    self.importer.commit(raw, "account.xml", "jens", account_id=self.account["account_id"])
                self.assertEqual([], self.store.bank_transactions(self.account["account_id"], "jens"))

    def test_camt_only_direct_account_iban_can_match_automatically(self):
        entry = (b"<Ntry><Amt>1.00</Amt><CdtDbtInd>CRDT</CdtDbtInd>"
                 b"<BookgDt><Dt>2026-09-03</Dt></BookgDt></Ntry>")
        cases = (
            (b"<Acct><Id><IBAN>DE89 3704 0044 0532 0130 00</IBAN></Id></Acct>",
             "DE89370400440532013000", ""),
            (b"<Acct><Id><Othr><Id>123</Id></Othr></Id></Acct>", "", "123"),
            (b"<Acct><Id>123</Id></Acct>", "", "123"),
            (b"", "", ""),
            (b"<Acct><Id><Othr><Id>123</Id></Othr></Id><Prxy><Id>"
             b"<IBAN>DE89370400440532013000</IBAN></Id></Prxy></Acct>", "", "123"),
        )
        for fragment, iban, reference in cases:
            with self.subTest(fragment=fragment):
                raw = b"<Document><Stmt>" + fragment + entry + b"</Stmt></Document>"
                statement = parse_statement_bytes(raw, "account.xml")[0]
                self.assertEqual((iban, reference), (statement.account_iban, statement.account_reference))
                preview = self.importer.preview(raw, "account.xml", "jens")
                self.assertEqual(0 if iban else 1, preview["summary"]["unmatched_account"])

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
                          b'<CdtDbtInd>CRD</CdtDbtInd>',
                          b'<CdtDbtInd>CRDT</CdtDbtInd><CdtDbtInd>DBIT</CdtDbtInd>',
                          b'<CdtDbtInd>DBIT</CdtDbtInd><CdtDbtInd>CRDT</CdtDbtInd>',
                          b'<CdtDbtInd>CRDT</CdtDbtInd><CdtDbtInd>CRDT</CdtDbtInd>',
                          b'<CdtDbtInd>CRDT<X/></CdtDbtInd>'):
            with self.subTest(indicator=indicator):
                raw = prefix + credit + entry(indicator) + suffix
                with self.assertRaisesRegex(ValueError, "Soll-/Haben"):
                    self.importer.preview(raw, "direction.xml", "jens")
                with self.assertRaisesRegex(ValueError, "Soll-/Haben"):
                    self.importer.commit(raw, "direction.xml", "jens")
                self.assertEqual([], self.store.bank_transactions(self.account["account_id"], "jens"))
        result = self.importer.commit(valid, "direction.xml", "jens")
        self.assertEqual(2, result["created"])

    def test_camt_rejects_ambiguous_booking_and_value_dates_before_import(self):
        def entry(dates):
            return b'<Ntry><Amt Ccy="EUR">12.34</Amt><CdtDbtInd>CRDT</CdtDbtInd>' + dates + b'</Ntry>'

        prefix = (b'<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.08"><Stmt>'
                  b'<Acct><Id><IBAN>DE89370400440532013000</IBAN></Id><Ccy>EUR</Ccy></Acct>')
        suffix = b'</Stmt></Document>'
        booking = b'<BookgDt><Dt>2026-09-03</Dt></BookgDt>'
        value = b'<ValDt><Dt>2026-09-04</Dt></ValDt>'
        malformed = (
            b'<BookgDt/>',
            b'<BookgDt><Dt/></BookgDt>',
            b'<BookgDt><Dt>2026-09-03</Dt><Dt>2026-09-04</Dt></BookgDt>',
            b'<BookgDt><Dt>2026-09-03</Dt><DtTm>2026-09-04T00:00:00</DtTm></BookgDt>',
            booking + b'<BookgDt><Dt>2026-09-04</Dt></BookgDt>',
            b'<BookgDt><X><Dt>2026-09-03</Dt></X></BookgDt>',
            b'<BookgDt><Dt>2026-09-03<X/></Dt></BookgDt>',
            b'<BookgDt>unexpected<Dt>2026-09-03</Dt></BookgDt>',
            b'<BookgDt><Dt>2026-09-03</Dt>unexpected</BookgDt>',
        )
        for field in (b'BookgDt', b'ValDt'):
            for fragment in malformed:
                dates = (fragment + value if field == b'BookgDt'
                         else booking + fragment.replace(b'BookgDt', b'ValDt'))
                with self.subTest(field=field, fragment=fragment):
                    raw = prefix + entry(booking + value) + entry(dates) + suffix
                    with self.assertRaisesRegex(ValueError, "CAMT.*Datum"):
                        self.importer.preview(raw, "date.xml", "jens")
                    with self.assertRaisesRegex(ValueError, "CAMT.*Datum"):
                        self.importer.commit(raw, "date.xml", "jens")
                    self.assertEqual([], self.store.bank_transactions(self.account["account_id"], "jens"))

    def test_camt_date_choice_preserves_value_date_fallback_and_timestamp(self):
        prefix = b'<Document><Stmt><Ntry><Amt>1.00</Amt><CdtDbtInd>CRDT</CdtDbtInd>'
        suffix = b'</Ntry></Stmt></Document>'
        cases = (
            (b'<ValDt><Dt>2026-09-04</Dt></ValDt>', "2026-09-04", "2026-09-04"),
            (b'<BookgDt><Dt>2026-09-03</Dt></BookgDt>', "2026-09-03", ""),
            (b'<BookgDt><DtTm>2026-09-03T23:59:59+02:00</DtTm></BookgDt>'
             b'<ValDt><Dt>2026-09-04</Dt></ValDt>', "2026-09-03", "2026-09-04"),
        )
        for dates, booking, value in cases:
            with self.subTest(dates=dates):
                row = parse_statement_bytes(prefix + dates + suffix, "date.xml")[0].transactions[0]
                self.assertEqual((booking, value), (row["booking_date"], row["value_date"]))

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

    def test_camt052_report_is_supported(self):
        raw = b'''<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.052.001.08"><BkToCstmrAcctRpt><Rpt><Id>R1</Id><Acct><Id><IBAN>DE89370400440532013000</IBAN></Id><Ccy>EUR</Ccy></Acct><Ntry><Amt Ccy="EUR">1.00</Amt><CdtDbtInd>CRDT</CdtDbtInd><BookgDt><Dt>2026-09-04</Dt></BookgDt></Ntry></Rpt></BkToCstmrAcctRpt></Document>'''
        statement = parse_statement_bytes(raw, "camt052.xml")[0]
        self.assertEqual(100, statement.transactions[0]["amount_cents"])
