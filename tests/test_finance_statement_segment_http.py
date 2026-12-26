"""Actual statement-preview and explicit per-section import HTTP contracts."""
import hashlib
from io import BytesIO

from bs4 import BeautifulSoup
from app import app
from app.finance_store import FinanceStore
from app.finance_statements import parse_statement_bytes
from tests.http_api_fixture import PublicHttpTestCase


URL = "/documents/business/bookkeeping/finances"


CSV_PREVIEW_FIXTURES = (
    ("explicit.csv", (
        "Buchungstag;Betrag;Auftraggeber;Auftraggeber-IBAN;Gegenkonto-IBAN;Verwendungszweck;EndToEndId\n"
        "2026-09-01;10,00;FIXTURE-A;;DE12500105170648489890;FIXTURE-01;REF-UI\n"
        "2026-09-01;10,00;FIXTURE-B;DE44500105175407324931;DE89370400440532013000;FIXTURE-02;REF-UI\n"
    ).encode(), (("FIXTURE-A", "DE12…9890", False, False), ("FIXTURE-B", "DE44…4931", True, True))),
    ("generic.csv", (
        "Buchungstag;Betrag;Auftraggeber;IBAN;Verwendungszweck\n"
        "2026-09-02;12,00;FIXTURE-C;DE89370400440532013000;FIXTURE-03\n"
    ).encode(), (("FIXTURE-C", "DE89…3000", True, False),)),
)
CSV_PREVIEW_LOCALES = (
    ("de", "Kontoauszug prüfen", "Gegenpartei", "Unbestätigte CSV-IBAN", "neu", "prüfen",
     "Buchungen des Auszugs 1", "Abbrechen", "Import prüfen", "Diesen Auszug importieren"),
    ("en", "Review bank statement", "Counterparty", "Unverified CSV IBAN", "new", "review",
     "Statement bookings 1", "Cancel", "Check import", "Import this statement"),
)
CSV_PREVIEW_IBANS = ("DE12500105170648489890", "DE44500105175407324931", "DE89370400440532013000")


class FinanceStatementSegmentHTTPTests(PublicHttpTestCase):
    def _raw(self, *, ambiguous=False):
        from tests.test_finance_statements import FinanceStatementTests

        return FinanceStatementTests._two_camt_statements(same_period=ambiguous)

    def _preview(self, raw, account):
        response = self.client.post(URL + "/statements/preview",
            data={"statement": (BytesIO(raw), "multiple.xml"), "account_id": account},
            headers=self._csrf_headers(self.client, URL))
        self.assertEqual(200, response.status_code)
        forms = BeautifulSoup(response.data, "html.parser").select("form[action$='/statements/commit']")
        self.assertEqual(2, len(forms))
        result = {}
        for form in forms:
            fields = {i["name"]: i.get("value", "") for i in form.select("input[name]")}
            fields["account_id"] = account
            result[int(fields["statement_index"])] = (form["action"], fields)
        self.assertEqual({0, 1}, set(result))
        return result

    def _commit(self, form, lang):
        with self.client.session_transaction() as state:
            state["simpleoffice_language"] = lang
        url, fields = form
        response = self.client.post(url, data=fields, headers=self._csrf_headers(self.client, URL))
        self.assertEqual(302, response.status_code)
        with self.client.session_transaction() as state:
            return [msg for _, msg in state.get("_flashes", [])]

    def test_two_explicit_sections_and_foreign_account(self):
        store = FinanceStore(app.config["DOCUMENT_ROOT"])
        own = store.create_account({"name": "Own", "iban": "DE89370400440532013000"}, "owner")["account_id"]
        other = store.create_account({"name": "Other", "iban": "DE89370400440532013000"}, "other")["account_id"]
        forms = self._preview(self._raw(), own)
        self.assertEqual([], store.bank_transactions(own, "owner"))
        url, fields = forms[0]
        self._commit((url, {**fields, "account_id": other}), "de")
        self.assertEqual([], store.bank_transactions(other, "other"))
        # Explicitly import only each selected section, in reverse order.
        self._commit(forms[1], "de")
        self.assertEqual(["SECOND-FIXTURE"], [r["bank_transaction_id"] for r in store.bank_transactions(own, "owner")])
        self._commit(forms[0], "en")
        self.assertEqual({"FIRST-FIXTURE", "SECOND-FIXTURE"},
                         {r["bank_transaction_id"] for r in store.bank_transactions(own, "owner")})
        for i, lang in ((0, "de"), (1, "en")):
            self._commit(forms[i], lang)
        rows = store.bank_transactions(own, "owner")
        self.assertEqual(2, len(rows))
        self.assertEqual(3000, sum(r["amount_cents"] for r in rows))
        self.assertEqual(2, len({r["import_batch_id"] for r in rows}))

    def test_ambiguous_legacy_import_has_localized_no_mutation_message(self):
        store = FinanceStore(app.config["DOCUMENT_ROOT"])
        own = store.create_account({"name": "Own", "iban": "DE89370400440532013000"}, "owner")["account_id"]
        raw = self._raw(ambiguous=True)
        first = parse_statement_bytes(raw, "multiple.xml")[0]
        batch, _ = store.create_import_batch(own, {"source_type": first.format,
            "file_sha256": hashlib.sha256(raw).hexdigest(),
            "period_start": first.period_start, "period_end": first.period_end,
            "row_count": len(first.transactions)}, "owner")
        store.import_bank_transaction({**first.transactions[0], "account_id": own,
            "import_batch_id": batch["batch_id"]}, "owner")
        forms = self._preview(raw, own)
        for lang, label in (("de", "Der Altimport"), ("en", "The earlier import")):
            with self.subTest(lang=lang):
                messages = self._commit(forms[1], lang)
                self.assertTrue(any(label in msg for msg in messages))
                self.assertEqual(["FIRST-FIXTURE"], [r["bank_transaction_id"] for r in store.bank_transactions(own, "owner")])

    def test_legacy_known_section_never_claims_verified_row_count(self):
        store = FinanceStore(app.config["DOCUMENT_ROOT"])
        own = store.create_account({"name": "Own", "iban": "DE89370400440532013000"}, "owner")["account_id"]
        raw = self._raw()
        first = parse_statement_bytes(raw, "multiple.xml")[0]
        store.create_import_batch(own, {"source_type": first.format,
            "file_sha256": hashlib.sha256(raw).hexdigest(),
            "period_start": first.period_start, "period_end": first.period_end,
            "row_count": len(first.transactions)}, "owner")
        forms = self._preview(raw, own)
        for lang, label in (("de", "Altimport ist vorhanden"), ("en", "An earlier import record exists")):
            with self.subTest(lang=lang):
                messages = self._commit(forms[0], lang)
                self.assertTrue(any(label in msg for msg in messages))
                self.assertEqual([], store.bank_transactions(own, "owner"))
        self._commit(forms[1], "de")
        self.assertEqual(["SECOND-FIXTURE"], [r["bank_transaction_id"] for r in store.bank_transactions(own, "owner")])

    def test_csv_counterparty_labels_and_keyboard_region(self):
        store = FinanceStore(app.config["DOCUMENT_ROOT"])
        own = store.create_account({"name": "Own fixture"}, "owner")["account_id"]
        foreign = store.create_account({"name": "Foreign fixture"}, "other")["account_id"]
        for lang, heading, party, warning, fresh, review, region, *_ in CSV_PREVIEW_LOCALES:
            with self.client.session_transaction() as state:
                state["simpleoffice_language"] = lang
            for filename, raw, expected in CSV_PREVIEW_FIXTURES:
                with self.subTest(lang=lang, filename=filename):
                    response = self.client.post(URL + "/statements/preview", data={
                        "statement": (BytesIO(raw), filename), "account_id": own,
                    }, headers=self._csrf_headers(self.client, URL))
                    self.assertEqual(200, response.status_code)
                    main = BeautifulSoup(response.data, "html.parser").select_one("main#main-content")
                    table_region = main.select_one('[role="region"][tabindex="0"]')
                    self.assertIsNotNone(table_region)
                    self.assertEqual(heading, main.select_one("h1").get_text(strip=True))
                    self.assertEqual(region, table_region["aria-label"])
                    self.assertEqual(party, table_region.select("thead th")[1].get_text(strip=True))
                    rows = table_region.select("tbody tr")
                    self.assertEqual(len(expected), len(rows))
                    for row, (marker, masked, unverified, duplicate) in zip(rows, expected):
                        cells = row.select("td")
                        self.assertIn(marker, cells[1].get_text(" ", strip=True))
                        self.assertEqual((warning + ": " if unverified else "") + masked,
                                         cells[1].select_one("small").get_text(" ", strip=True))
                        self.assertEqual(review if duplicate else fresh, cells[3].get_text(strip=True))
                    select = main.select_one("#account-0")
                    self.assertEqual(own, select.select_one("option[selected]")["value"])
                    self.assertNotIn(foreign, [option.get("value") for option in select.select("option")])
                    for iban in CSV_PREVIEW_IBANS:
                        self.assertNotIn(iban, main.get_text(" ", strip=True))
        for account, actor in ((own, "owner"), (foreign, "other")):
            self.assertEqual([], store.bank_transactions(account, actor))
            self.assertEqual([], store.statement_imports(account, actor))
