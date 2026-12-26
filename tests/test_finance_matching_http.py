"""HTTP authorization and integrity contracts for finance match proposals."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from werkzeug.security import generate_password_hash

from app import app, db
from app.finance_store import FinanceStore


class FinanceMatchingHTTPTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        config_keys = (
            "DATABASE", "DOCUMENT_ROOT", "SECRET_KEY", "TESTING", "TEST_CSRF_PROTECTION",
        )
        previous = {key: app.config.get(key) for key in config_keys}
        self.addCleanup(lambda: app.config.update(previous))
        app.config.update(
            DATABASE=str(self.root / "auth.sqlite3"),
            DOCUMENT_ROOT=str(self.root),
            SECRET_KEY="finance-match-http-test",
            TESTING=True,
            TEST_CSRF_PROTECTION=False,
        )
        with app.app_context():
            db.ensure_auth_database()
            auth_db = db.get_db()
            auth_db.execute(
                "INSERT INTO user(username,password,is_admin,created_at,updated_at) "
                "VALUES(?,?,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                ("match-user", generate_password_hash("match-password")),
            )
            auth_db.commit()
        self.store = FinanceStore(self.root)
        self.account = self.store.create_account({"name": "Giro"}, "match-user")
        self.transaction, _ = self.store.import_bank_transaction({
            "account_id": self.account["account_id"],
            "booking_date": "2026-10-01",
            "amount_cents": -12345,
            "counterparty_name": "Kita Muster",
            "purpose": "Rechnung KITA-4711",
        }, "match-user")
        self.client = app.test_client()
        self.client.post(
            "/auth/login", data={"username": "match-user", "password": "match-password"},
        )
        with self.client.session_transaction() as session:
            session["_csrf_token"] = "m" * 40
            # i18n pin: test asserts German copy; EN default renders English.
            session["simpleoffice_language"] = "de"
        app.config["TEST_CSRF_PROTECTION"] = True
        self.url = (
            "/documents/business/bookkeeping/finances/transactions/"
            f"{self.transaction['transaction_id']}/matches"
        )

    def test_match_page_is_private_and_does_not_render_a_client_score_field(self):
        proposal = {
            "source_type": "contract", "source_id": "contract-1", "score": 85,
            "reasons": ["Referenz steht im Verwendungszweck"],
        }
        with patch("app.finance_web.proposals_for_transaction", return_value=[proposal]):
            response = self.client.get(self.url)
        self.assertEqual(200, response.status_code)
        self.assertEqual("no-store", response.headers["Cache-Control"])
        self.assertIn("Zuordnung bestätigen", response.get_data(as_text=True))
        self.assertNotIn('name="score"', response.get_data(as_text=True))

    def test_new_receipt_link_does_not_transfer_booking_or_change_allocations(self):
        from bs4 import BeautifulSoup
        from urllib.parse import urlsplit

        response = self.client.get(self.url)
        page = BeautifulSoup(response.data, "html.parser")
        link = page.find("a", string="Beleg eingeben")
        self.assertIsNotNone(link)
        href = urlsplit(link["href"])
        self.assertEqual("new-receipt-heading", href.fragment)
        self.assertEqual("", href.query)
        self.assertEqual(200, self.client.get(href.path).status_code)
        self.assertEqual([], self.store.transaction_matches(self.transaction["transaction_id"], "match-user"))
        with app.app_context():
            auth_db = db.get_db()
            auth_db.execute(
                "INSERT INTO user_permission(user_id, feature, enabled, updated_at) "
                "SELECT id, 'documents', 0, CURRENT_TIMESTAMP FROM user WHERE username=?",
                ("match-user",),
            )
            auth_db.commit()
        denied = self.client.get(self.url)
        self.assertEqual(200, denied.status_code)
        self.assertNotIn(b"#new-receipt-heading", denied.data)
        self.assertEqual(403, self.client.get(href.path).status_code)
        self.assertEqual(403, self.client.get(self.url + '/choose-receipt').status_code)
        self.assertEqual(403, self.client.post(self.url + '/choose-receipt',
                                             headers={'X-CSRF-Token': 'm' * 40}).status_code)
        self.assertEqual([], self.store.transaction_matches(self.transaction["transaction_id"], "match-user"))


    def test_statement_drilldown_keeps_date_filter_but_resets_booking_page(self):
        from bs4 import BeautifulSoup
        from urllib.parse import parse_qs, urlsplit

        owner = "match-user"
        account_id = self.account["account_id"]
        overview = "/documents/business/bookkeeping/finances"
        dates = {"booking_from": "2026-10-01", "booking_to": "2026-10-31"}
        batch, _ = self.store.create_import_batch(
            account_id, {"source_name": "Auszug-Zeitraum.csv"}, owner,
        )
        other, _ = self.store.create_import_batch(
            account_id, {"source_name": "Anderer-Import.csv"}, owner,
        )
        foreign_id = self.store.create_account({"name": "Fremdes Konto"}, "other")["account_id"]
        self.store.create_import_batch(foreign_id, {"source_name": "Fremder-Auszug.csv"}, "other")

        def transaction(key, day, batch_id):
            row, _ = self.store.import_bank_transaction({
                "account_id": account_id, "booking_date": day, "amount_cents": -1234,
                "import_batch_id": batch_id, "bank_transaction_id": key,
            }, owner)
            return f"#bank-booking-{row['transaction_id']}"

        keep = transaction("oct-own", "2026-10-12", batch["batch_id"])
        outside_range = transaction("nov-own", "2026-11-12", batch["batch_id"])
        outside_batch = transaction("oct-other", "2026-10-12", other["batch_id"])
        response = self.client.get(overview, query_string={
            "account_id": account_id, "show_statements": "1", "booking_page": "2", **dates,
        })
        page = BeautifulSoup(response.data, "html.parser")
        self.assertNotIn("Fremder-Auszug.csv", response.get_data(as_text=True))
        href = page.select_one(
            f"#statement-imports a[href*='booking_import={batch['batch_id']}']"
        )["href"]
        self.assertEqual({
            "account_id": [account_id], "booking_import": [batch["batch_id"]],
            **{name: [value] for name, value in dates.items()},
        }, parse_qs(urlsplit(href).query))
        self.assertEqual("bank-bookings", urlsplit(href).fragment)
        response = self.client.get(href)
        self.assertIn("no-store", response.headers["Cache-Control"])
        filtered = BeautifulSoup(response.data, "html.parser")
        self.assertIsNotNone(filtered.select_one(keep))
        self.assertIsNone(filtered.select_one(outside_range))
        self.assertIsNone(filtered.select_one(outside_batch))

    def test_bank_booking_shows_only_verified_saved_origin_on_selected_page(self):
        from bs4 import BeautifulSoup
        from app.finance_fints import normalize_transaction

        owner = "match-user"
        account_id = self.account["account_id"]
        dates = {"booking_from": "2026-10-01", "booking_to": "2026-10-31"}
        overview = "/documents/business/bookkeeping/finances"
        old, _ = self.store.create_import_batch(
            account_id, {"source_type": "csv", "source_name": "Aelterer-Auszug.csv"}, owner,
        )
        with self.store._db() as db:
            db.execute("UPDATE finance_import_batch SET imported_at=1 WHERE batch_id=?", (old["batch_id"],))
        for i in range(25):
            self.store.create_import_batch(account_id, {"source_name": f"Neuer-Auszug-{i}"}, owner)
        unknown, _ = self.store.create_import_batch(
            account_id, {"source_type": "unrecognized", "source_name": "Kein-Beweis.xml"}, owner,
        )
        foreign_account = self.store.create_account({"name": "Fremdes Konto"}, "other")["account_id"]
        foreign, _ = self.store.create_import_batch(
            foreign_account, {"source_type": "mt940", "source_name": "Privat-Fremd.mt940"}, "other",
        )

        def transaction(key, amount, batch="", raw=None):
            row, _ = self.store.import_bank_transaction({
                "account_id": account_id, "booking_date": "2026-10-03", "amount_cents": amount,
                "import_batch_id": batch, "raw": raw or {}, "bank_transaction_id": key,
            }, owner)
            return row["transaction_id"]

        csv_id = transaction("demo-csv", -111, old["batch_id"], {"source": "fints"})
        normalized = normalize_transaction({
            "amount": "2.22", "currency": "EUR", "date": "2026-10-04", "transaction_id": "demo-fints",
        })
        digital, _ = self.store.import_bank_transaction({**normalized, "account_id": account_id}, owner)
        unknown_id = transaction("demo-unknown-batch", -333, unknown["batch_id"], normalized["raw"])
        missing_id = transaction("demo-no-origin", -444, raw={"source": "fints"})

        def get_page(query):
            response = self.client.get(overview, query_string=query)
            self.assertEqual(200, response.status_code)
            self.assertIn("no-store", response.headers["Cache-Control"])
            return BeautifulSoup(response.data, "html.parser")

        def origin(page, tx_id):
            element = page.select_one(f"#bank-booking-{tx_id} [data-booking-origin]")
            self.assertIsNotNone(element)
            self.assertIsNone(element.find("a"))
            return " ".join(element.get_text(" ", strip=True).split())

        self.assertNotIn(old["batch_id"], {
            row["batch_id"] for row in self.store.statement_imports(account_id, owner)
        })
        page = get_page({"account_id": account_id, **dates})
        self.assertEqual("Dateiimport (CSV) · Aelterer-Auszug.csv", origin(page, csv_id))
        self.assertEqual("Digitaler Bankabruf (FinTS)", origin(page, digital["transaction_id"]))
        for tx_id in (unknown_id, missing_id):
            self.assertEqual("Quelle nicht hinterlegt", origin(page, tx_id))
        self.assertNotIn("Privat-Fremd.mt940", str(page))
        filtered = get_page({"account_id": account_id, "booking_import": old["batch_id"], **dates})
        self.assertEqual("Dateiimport (CSV) · Aelterer-Auszug.csv", origin(filtered, csv_id))
        self.assertIsNone(filtered.select_one(f"#bank-booking-{digital['transaction_id']}"))
        denied = get_page({"account_id": account_id, "booking_import": foreign["batch_id"], **dates})
        self.assertEqual([], denied.select("[data-booking-origin]"))
        self.assertNotIn("Privat-Fremd.mt940", str(denied))
        foreign_page = get_page({"account_id": foreign_account})
        self.assertEqual([], foreign_page.select("[data-booking-origin]"))
        self.assertNotIn("Privat-Fremd.mt940", str(foreign_page))
        # Binding only candidate IDs must still enforce account and owner scope.
        self.assertEqual({}, self.store.booking_import_origins(account_id, owner, {foreign["batch_id"]}))
        self.assertEqual({}, self.store.booking_import_origins(foreign_account, owner, {foreign["batch_id"]}))

    def test_booking_assignment_amounts_are_owner_scoped_and_agree_with_matching_page(self):
        from bs4 import BeautifulSoup
        from urllib.parse import urlsplit

        def assert_assignment_description(page, row, summary):
            link = row.select_one("a[href*='/matches']")
            status = row.select_one("[data-booking-allocation-state]")
            self.assertEqual(summary, status.get_text(strip=True))
            self.assertFalse(status.has_attr("hidden"))
            self.assertNotIn("visually-hidden", status.get("class", []))
            self.assertFalse(status.has_attr("tabindex"))
            self.assertFalse(link.has_attr("tabindex"))
            previous = row.select_one("details summary")["aria-describedby"].split()
            expected_id = previous[0].removesuffix("-position") + "-allocation"
            self.assertEqual(expected_id, status.get("id"))
            self.assertEqual(previous + [expected_id], link["aria-describedby"].split())
            self.assertEqual(1, len(page.find_all(id=expected_id)))
            self.assertTrue(all(row.find(id=part) is not None for part in link["aria-describedby"].split()))
            self.assertEqual(1, len(row.select("[data-booking-allocation-state]")))

        owner = "match-user"
        overview = "/documents/business/bookkeeping/finances"
        account_id = self.account["account_id"]
        other_account = self.store.create_account({"name": "Privat-Fremd"}, "other")["account_id"]

        def tx(key, day, cents, account=account_id, actor=owner):
            row, _ = self.store.import_bank_transaction({
                "account_id": account, "booking_date": day, "amount_cents": cents,
                "counterparty_name": "Synthetisch " + key, "bank_transaction_id": key,
            }, actor)
            return row["transaction_id"]

        partial = self.transaction["transaction_id"]
        full = tx("voll", "2026-10-03", 1200)
        opened = tx("offen", "2026-10-04", -2490)
        foreign = tx("foreign", "2026-10-04", -12345, other_account, "other")
        outside = tx("outside", "2026-11-03", -1200)
        self.store.confirm_transaction_match(partial, "contract", "fixture-1", owner, allocated_cents=1000)
        self.store.confirm_transaction_match(partial, "invoice", "fixture-2", owner, allocated_cents=2000)
        self.store.confirm_transaction_match(full, "invoice", "fixture-3", owner, allocated_cents=1200)
        self.store.confirm_transaction_match(foreign, "invoice", "foreign-match", "other", allocated_cents=12345)
        # Legacy/inconsistent records must neither count pending nor foreign amounts.
        with self.store._db() as database:
            database.execute(
                """INSERT INTO finance_transaction_match
                   (match_id,owner,transaction_id,source_type,source_id,allocated_cents,state,created_at)
                   VALUES ('pending-demo',?,?,'invoice','pending-match',999,'proposed',1),
                          ('foreign-demo','other',?,'invoice','foreign-attached',999,'confirmed',1)""",
                (owner, partial, partial),
            )
        before = self.store.transaction_matches(partial, owner)
        query = {"account_id": account_id, "booking_from": "2026-10-01", "booking_to": "2026-10-31"}
        for language, expectations in (
            ("de", {partial: ("Teilweise zugeordnet", "30,00 EUR", "93,45 EUR"),
                    full: ("Vollständig zugeordnet", "12,00 EUR", "0,00 EUR"),
                    opened: ("Zuordnung offen", "0,00 EUR", "24,90 EUR")}),
            ("en", {partial: ("Partially assigned", "30.00 EUR", "93.45 EUR"),
                    full: ("Fully assigned", "12.00 EUR", "0.00 EUR"),
                    opened: ("Assignment open", "0.00 EUR", "24.90 EUR")}),
        ):
            with self.subTest(language=language):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = language
                response = self.client.get(overview, query_string=query)
                self.assertEqual(200, response.status_code)
                self.assertIn("no-store", response.headers["Cache-Control"])
                page = BeautifulSoup(response.data, "html.parser")
                for tx_id, (summary, amount, remaining) in expectations.items():
                    row = page.select_one("#bank-booking-" + tx_id)
                    self.assertIsNotNone(row.select_one("[data-booking-allocation-state]"))
                    assert_assignment_description(page, row, summary)
                    self.assertEqual(amount, row.select_one("[data-booking-assigned]").get_text(strip=True))
                    self.assertEqual(remaining, row.select_one("[data-booking-open]").get_text(strip=True))
                for excluded in (foreign, outside, "fixture-1", "fixture-2", "foreign-match", "foreign-attached"):
                    self.assertNotIn(excluded, str(page))
                match_link = page.select_one("#bank-booking-" + partial + " a[href*='/matches']")
                self.assertIn("/transactions/" + partial + "/matches", urlsplit(match_link["href"]).path)
                detail = BeautifulSoup(self.client.get(match_link["href"]).data, "html.parser")
                self.assertIn(expectations[partial][1].split()[0],
                              detail.select_one("[data-allocation-summary]").get_text(" ", strip=True))
                self.assertIn(expectations[partial][2].split()[0],
                              detail.select_one("[data-allocation-summary]").get_text(" ", strip=True))
        denied = BeautifulSoup(self.client.get(overview, query_string={"account_id": other_account}).data,
                               "html.parser")
        self.assertEqual([], denied.select("[data-booking-allocation-state]"))
        self.assertEqual([], denied.select("a[href*='/matches'][aria-describedby]"))
        forbidden = self.client.get(overview + "/transactions/" + foreign + "/matches", follow_redirects=True)
        self.assertNotIn(foreign, forbidden.get_data(as_text=True))
        self.assertIsNone(BeautifulSoup(forbidden.data, "html.parser").select_one("[data-allocation-summary]"))
        self.assertEqual(before, self.store.transaction_matches(partial, owner))
        self.assertEqual({partial: 3000}, self.store.booking_match_amounts(account_id, owner, {partial, foreign}))
        self.assertEqual({}, self.store.booking_match_amounts(other_account, owner, {foreign}))
        # Finance allocation numbers stay available without document permission;
        # allocation never discloses an invoice/receipt identifier in this list.
        with app.app_context():
            auth_db = db.get_db()
            auth_db.execute(
                "INSERT INTO user_permission(user_id, feature, enabled, updated_at) "
                "SELECT id, 'documents', 0, CURRENT_TIMESTAMP FROM user WHERE username=?",
                (owner,),
            )
            auth_db.commit()
        response = self.client.get(overview, query_string=query)
        self.assertEqual(200, response.status_code)
        page = BeautifulSoup(response.data, "html.parser")
        row = page.select_one("#bank-booking-" + partial)
        assert_assignment_description(page, row, "Partially assigned")
        self.assertNotIn("fixture-1", str(row))
        self.assertNotIn("fixture-2", str(row))

        # Inconsistent legacy allocation is a review state, not "fully assigned".
        with self.store._db() as database:
            database.execute(
                "UPDATE finance_transaction_match SET allocated_cents=2000 "
                "WHERE owner=? AND transaction_id=? AND source_id='fixture-3'", (owner, full),
            )
        for language, summary in (("de", "Zuordnungsbeträge prüfen"), ("en", "Check assignment amounts")):
            with self.subTest(review_language=language):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = language
                page = BeautifulSoup(self.client.get(overview, query_string=query).data, "html.parser")
                row = page.select_one("#bank-booking-" + full)
                assert_assignment_description(page, row, summary)
                self.assertIsNone(row.select_one("[data-booking-assigned]"))
                self.assertIsNone(row.select_one("[data-booking-open]"))


    def test_return_preserves_date_filters_when_the_booking_moves_to_another_page(self):
        from bs4 import BeautifulSoup
        from urllib.parse import parse_qs, urlsplit

        actor = "match-user"
        account_id = self.account["account_id"]
        period = {"booking_from": "2026-10-01", "booking_to": "2026-10-31", "booking_page": "1"}

        def add_row(i, day):
            self.store.import_bank_transaction({
                "account_id": account_id, "booking_date": day, "amount_cents": -(100 + i),
                "counterparty_name": "Testkauf", "purpose": f"Synthetischer Import {i}",
                "bank_transaction_id": f"page-drift-{i}",
            }, actor)

        def return_url(args):
            with patch("app.finance_web.proposals_for_transaction", return_value=[]):
                result = self.client.get(self.url, query_string=args)
            self.assertEqual(200, result.status_code)
            link = BeautifulSoup(result.data, "html.parser").select_one("main a.btn-outline-secondary.mb-3")
            self.assertIsNotNone(link)
            return urlsplit(link["href"])

        for i in range(99):
            add_row(i, "2026-10-02")
        initial = return_url(period)
        transaction_id = self.transaction["transaction_id"]
        self.assertEqual("bank-booking-" + transaction_id, initial.fragment)

        add_row(99, "2026-10-03")
        second_page = self.store.bank_transactions(account_id, actor, limit=1, offset=100,
                                                  booking_from="2026-10-01", booking_to="2026-10-31")
        self.assertEqual([transaction_id], [row["transaction_id"] for row in second_page])
        moved = return_url(period)
        self.assertEqual("", moved.fragment)
        self.assertEqual({key: [value] for key, value in {**period, "account_id": account_id}.items()},
                         parse_qs(moved.query))

        other = self.store.create_account({"name": "Anderes Testkonto"}, actor)
        batch, _ = self.store.create_import_batch(other["account_id"], {"source_name": "andere.csv"}, actor)
        for args in ({**period, "booking_from": "2026-10-02"},
                     {**period, "booking_import": batch["batch_id"]},
                     {**period, "booking_page": "nope"}):
            with self.subTest(args=args):
                fallback = return_url(args)
                self.assertEqual({"account_id": [account_id]}, parse_qs(fallback.query))
                self.assertEqual("", fallback.fragment)
        self.assertEqual([], self.store.transaction_matches(transaction_id, actor))

    def test_manual_receipt_selection_handles_an_unranked_partial_original(self):
        from bs4 import BeautifulSoup
        from io import BytesIO
        from urllib.parse import urlsplit

        from reportlab.pdfgen.canvas import Canvas
        from app.eur_store import EurReceiptStore
        bank, _ = self.store.import_bank_transaction({
            'account_id': self.account['account_id'], 'booking_date': '2026-10-25',
            'amount_cents': -2490, 'counterparty_name': 'Marketplace Synthetic', 'purpose': 'Sammelabbuchung',
            'bank_transaction_id': 'synthetic-sale',
        }, 'match-user')
        url = self.url.replace(self.transaction['transaction_id'], bank['transaction_id'])
        listing = self.client.get(url)
        path = urlsplit(BeautifulSoup(listing.data, 'html.parser').find('a', string='Beleg eingeben')['href']).path
        pdf = BytesIO()
        report = Canvas(pdf)
        report.drawString(40, 750, 'Synthetic store receipt - 10.00 EUR')
        report.save()
        pdf.seek(0)
        data = {
            'direction': 'expense', 'party': 'Nordlicht Design', 'receipt_number': 'NLD-124',
            'receipt_date': '2026-10-05', 'payment_method': 'card', 'category': 'Test',
            'business_purpose': 'Synthetische Sammelzahlung', 'gross': '10,00',
            'vat_rate': '0', 'receipt_file': (pdf, 'Original-Teilbeleg.pdf'), 'year': '2026',
        }
        created = self.client.post(path, data=data, headers={'X-CSRF-Token':'m'*40}, follow_redirects=True)
        self.assertIn(b'Beleg gespeichert', created.data)
        receipts = EurReceiptStore(self.root).list('match-user')
        self.assertEqual('10.00', str(receipts[0]['gross']))
        self.assertEqual([], self.store.transaction_matches(bank['transaction_id'], 'match-user'))
        assignment = BeautifulSoup(self.client.get(url).data, 'html.parser')
        self.assertIsNone(assignment.select_one('input[name=source_type][value=eur_receipt]'))
        chooser = assignment.find('a', string='Vorhandenen Beleg auswählen')['href']
        selected = self.client.get(chooser)
        self.assertEqual('no-store', selected.headers['Cache-Control'])
        form = BeautifulSoup(selected.data, 'html.parser').select_one('form:has(input[name=receipt_id])')
        self.assertEqual(receipts[0]['receipt_id'], form.select_one('input[name=receipt_id]')['value'])
        self.assertEqual('10.00', form.select_one('input[name=allocated_amount]')['value'])
        receipt_id = receipts[0]['receipt_id']
        headers = {'X-CSRF-Token': 'm' * 40}
        denied = self.client.post(form['action'], data={'receipt_id': receipt_id, 'allocated_amount': '10.01'}, headers=headers)
        self.assertEqual(chooser, denied.headers['Location'])
        self.assertEqual([], self.store.transaction_matches(bank['transaction_id'], 'match-user'))
        confirmed = self.client.post(form['action'], data={'receipt_id': receipt_id, 'allocated_amount': '10.00'}, headers=headers)
        self.assertEqual(url, confirmed.headers['Location'])
        self.assertEqual(1490, self.store.transaction_match_allocation(bank['transaction_id'], 'match-user')['remaining_cents'])
        confirmed_page = self.client.get(url)
        self.assertEqual('no-store', confirmed_page.headers['Cache-Control'])
        page = BeautifulSoup(confirmed_page.data, 'html.parser')
        self.assertIn('-24,90 EUR', page.select_one('section .row').get_text(" ", strip=True))
        self.assertEqual('Zahlungsbetrag: 24,90 · bereits zugeordnet: 10,00 · offen: 14,90',
                         page.select_one('[data-allocation-summary]').get_text(" ", strip=True))
        row = page.select_one('[data-confirmed-match]')
        self.assertIn('Manuell zugeordnet', row.get_text(" ", strip=True))
        self.assertEqual(['Nordlicht Design', 'NLD-124'],
                         [label.get_text(strip=True) for label in row.select('[translate=no]')])
        self.assertEqual('10,00 EUR', row.select_one('[data-confirmed-allocation]').get_text(strip=True))
        with patch('app.finance_web.has_feature', return_value=False):
            hidden = BeautifulSoup(self.client.get(url).data, 'html.parser').select_one('[data-confirmed-match]')
            self.assertIn('Belegdetails nicht verfügbar', hidden.get_text(" ", strip=True))
            self.assertNotIn('Nordlicht Design', hidden.get_text(" ", strip=True))
            self.assertNotIn(receipt_id, str(hidden))
            self.assertEqual('10,00 EUR', hidden.select_one('[data-confirmed-allocation]').get_text(strip=True))
        with self.client.session_transaction() as state:
            state['simpleoffice_language'] = 'en'
        english = BeautifulSoup(self.client.get(url).data, 'html.parser')
        self.assertEqual('Payment amount: 24.90 · already assigned: 10.00 · open: 14.90',
                         english.select_one('[data-allocation-summary]').get_text(" ", strip=True))
        self.assertEqual('10.00 EUR', english.select_one('[data-confirmed-allocation]').get_text(strip=True))
        with self.client.session_transaction() as state:
            state['simpleoffice_language'] = 'de'
        repeated = self.client.post(form['action'], data={'receipt_id': receipt_id, 'allocated_amount': '10.00'},
                                    headers=headers, follow_redirects=True)
        self.assertIn('Beleg zugeordnet.', repeated.get_data(as_text=True))
        stale = self.client.post(form['action'], data={'receipt_id': receipt_id, 'allocated_amount': '9.00'},
                                 headers=headers, follow_redirects=True)
        self.assertIn('bereits ein anderer Betrag zugeordnet', stale.get_data(as_text=True))
        self.assertNotIn('Beleg zugeordnet.', stale.get_data(as_text=True))
        matches = self.store.transaction_matches(bank['transaction_id'], 'match-user')
        self.assertEqual([1000], [row['allocated_cents'] for row in matches])
        self.assertEqual(1490, self.store.transaction_match_allocation(bank['transaction_id'], 'match-user')['remaining_cents'])
        overview = self.client.get("/documents/business/bookkeeping/finances",
                                   query_string={"account_id": self.account["account_id"]})
        booking = BeautifulSoup(overview.data, "html.parser").select_one("#bank-booking-" + bank["transaction_id"])
        self.assertEqual("Teilweise zugeordnet", booking.select_one("[data-booking-allocation-state]").get_text(strip=True))
        self.assertEqual("10,00 EUR", booking.select_one("[data-booking-assigned]").get_text(strip=True))
        self.assertEqual("14,90 EUR", booking.select_one("[data-booking-open]").get_text(strip=True))
        self.assertNotIn(receipt_id, str(booking))

    def test_read_only_partial_receipt_keeps_filtered_page_and_current_document_access(self):
        from bs4 import BeautifulSoup
        from io import BytesIO
        from urllib.parse import parse_qs, urlencode, urlsplit

        from app.document_store import DocumentStore
        from app.eur_store import EurReceiptStore
        from tests.finance_scan_fixtures import sample_pdf

        owner = "match-user"  # setUp creates an ordinary, non-admin account.
        account_id = self.account["account_id"]
        finance = "/documents/business/bookkeeping/finances"
        batch, _ = self.store.create_import_batch(
            account_id, {"source_name": "Auszug-Nur-Lesen.csv", "row_count": 101}, owner,
        )
        common = {
            "account_id": account_id, "import_batch_id": batch["batch_id"],
            "counterparty_name": "Synthetische Sammelzahlung",
        }
        target, _ = self.store.import_bank_transaction({
            **common, "booking_date": "2026-10-02", "amount_cents": -2490,
            "bank_transaction_id": "read-only-target",
        }, owner)
        for i in range(100):
            self.store.import_bank_transaction({
                **common, "booking_date": "2026-10-03", "amount_cents": -(100 + i),
                "bank_transaction_id": f"read-only-filler-{i}",
            }, owner)

        payload = sample_pdf()
        receipt, created = EurReceiptStore(self.root).create_from_upload({
            "direction": "expense", "party": "Nur-Lesen Demo", "receipt_date": "2026-10-02",
            "receipt_number": "READONLY-10", "payment_method": "card", "category": "Test",
            "business_purpose": "Synthetischer Teilbeleg", "gross": "10.00", "vat_rate": "0",
        }, BytesIO(payload), "Demo-Nur-Lesen.pdf", owner, max_bytes=1024 * 1024)
        self.assertTrue(created)
        tx_id = target["transaction_id"]
        self.store.confirm_transaction_match(tx_id, "eur_receipt", receipt["receipt_id"], owner,
                                             allocated_cents=1000)
        matches_before = self.store.transaction_matches(tx_id, owner)
        booking_before = self.store.bank_transaction(tx_id, owner)
        allocation_before = self.store.transaction_match_allocation(tx_id, owner)

        def get_page(href):
            response = self.client.get(href)
            self.assertEqual(200, response.status_code)
            self.assertIn("no-store", response.headers["Cache-Control"])
            return BeautifulSoup(response.data, "html.parser")

        overview = get_page(finance)
        account_link = overview.select_one("#finance-accounts a[href*='show_statements=1']")
        statements = get_page(account_link["href"])
        imports = statements.select_one("#statement-imports[open]")
        self.assertIn("Auszug-Nur-Lesen.csv", imports.get_text(" ", strip=True))
        import_url = urlsplit(imports.select_one("a[href*='booking_import=']")["href"])
        self.assertEqual([batch["batch_id"]], parse_qs(import_url.query)["booking_import"])
        period = {"booking_from": "2026-10-01", "booking_to": "2026-10-31"}
        first_page = get_page(import_url.path + "?" + import_url.query + "&" + urlencode(period))
        second_page_url = first_page.select_one("#bank-bookings a[rel=next]")["href"]
        row_id = "bank-booking-" + tx_id
        row = get_page(second_page_url).find(id=row_id)
        match_url = row.find("a", string="Zuordnen")["href"]
        page = get_page(match_url)
        allocation_text = "Zahlungsbetrag: 24,90 · bereits zugeordnet: 10,00 · offen: 14,90"
        self.assertEqual(allocation_text, page.select_one("[data-allocation-summary]").get_text(" ", strip=True))
        confirmed = page.select_one("[data-confirmed-match]")
        self.assertIn("READONLY-10", confirmed.get_text(" ", strip=True))
        self.assertIn("10,00 EUR", confirmed.get_text(" ", strip=True))
        download = confirmed.find("a", string="Originalbeleg herunterladen")["href"]
        with self.client.get(download) as allowed:
            self.assertEqual(200, allowed.status_code)
            self.assertEqual(payload, allowed.data)
            self.assertIn("Demo-Nur-Lesen.pdf", allowed.headers["Content-Disposition"])
        back = page.find("a", string=lambda text: text and "Zurück zu den Buchungen" in text)["href"]
        parsed = urlsplit(back)
        self.assertEqual(row_id, parsed.fragment)
        self.assertEqual({key: [value] for key, value in {
            **period, "account_id": account_id, "booking_import": batch["batch_id"], "booking_page": "2",
        }.items()}, parse_qs(parsed.query))
        self.assertIsNotNone(get_page(back).find(id=row_id))

        # Change only the test original's canonical visibility, not the receipt or allocation.
        DocumentStore(self.root).set_attribute(receipt["document_id"], "chat_attachment", {
            "visibility": "chat", "allowed_local_users": ["other-test-user"],
        }, owner)
        denied_page = get_page(match_url)
        self.assertEqual(allocation_text, denied_page.select_one("[data-allocation-summary]").get_text(" ", strip=True))
        denied_confirmed = denied_page.select_one("[data-confirmed-match]")
        self.assertIn("Belegdetails nicht verfügbar", denied_confirmed.get_text(" ", strip=True))
        self.assertIsNone(denied_confirmed.find("a"))
        for hidden in ("Demo-Nur-Lesen.pdf", "READONLY-10", "Nur-Lesen Demo",
                       receipt["document_id"], receipt["receipt_id"]):
            self.assertNotIn(hidden, str(denied_page))
        with self.client.get(download) as denied:
            self.assertEqual(404, denied.status_code)
            self.assertNotIn("Content-Disposition", denied.headers)
            self.assertNotEqual(payload, denied.data)
        self.assertEqual(back, denied_page.find(
            "a", string=lambda text: text and "Zurück zu den Buchungen" in text)["href"])
        self.assertIsNotNone(get_page(back).find(id=row_id))
        self.assertEqual(booking_before, self.store.bank_transaction(tx_id, owner))
        self.assertEqual(matches_before, self.store.transaction_matches(tx_id, owner))
        self.assertEqual(allocation_before, self.store.transaction_match_allocation(tx_id, owner))

    def test_receipt_choices_keep_original_gross_distinct_from_capped_amount(self):
        from bs4 import BeautifulSoup
        from io import BytesIO

        from app.eur_store import EurReceiptStore
        from tests.finance_scan_fixtures import sample_pdf

        account = self.account['account_id']
        owner = 'match-user'
        tx, _ = self.store.import_bank_transaction({
            'account_id': account, 'booking_date': '2026-10-25', 'amount_cents': -2490,
            'counterparty_name': 'Marketplace Synthetic', 'purpose': 'Fixture',
            'bank_transaction_id': 'synthetic-equal-suggestions',
        }, owner)
        receipts = EurReceiptStore(self.root)
        items = {}
        for gross in ('40.00', '65.00'):
            receipt, created = receipts.create_from_upload({
                'direction': 'expense', 'party': 'Nordlicht Handel', 'receipt_date': '2026-10-05',
                'payment_method': 'card', 'category': 'Test', 'business_purpose': 'Fixture',
                'gross': gross, 'vat_rate': '0',
            }, BytesIO(sample_pdf()), f'demo-{gross}.pdf', owner, max_bytes=1024 * 1024)
            self.assertTrue(created)
            items[receipt['receipt_id']] = gross
        url = self.url.replace(self.transaction['transaction_id'], tx['transaction_id']) + '/choose-receipt'
        page = BeautifulSoup(self.client.get(url).data, 'html.parser')
        forms = page.select('form:has(input[name=receipt_id])')
        self.assertEqual(2, len(forms))
        chosen = None
        for form in forms:
            receipt_id = form.select_one('input[name=receipt_id]')['value']
            gross = items[receipt_id]
            amount = form.select_one('input[name=allocated_amount]')
            self.assertEqual('24.90', amount['value'])
            described_by = form.select_one('button[type=submit]')['aria-describedby']
            self.assertEqual(described_by, amount['aria-describedby'])
            field_label = form.find("label", attrs={"for": amount["id"]})
            label_text = field_label.find(id=amount.get("aria-labelledby"))
            self.assertIsNotNone(label_text)
            self.assertEqual("Zuordnungsbetrag (EUR)", label_text.get_text(strip=True))
            descriptions = [page.find(id=value).get_text(' ', strip=True) for value in described_by.split()]
            self.assertIn('Nordlicht Handel', descriptions)
            self.assertIn(gross.replace('.', ',') + ' EUR', ' '.join(descriptions))
            if gross == '65.00':
                chosen = (form['action'], receipt_id)
        self.assertEqual([], self.store.transaction_matches(tx['transaction_id'], owner))
        self.assertIsNotNone(chosen)
        action, receipt_id = chosen
        response = self.client.post(action, data={'receipt_id': receipt_id, 'allocated_amount': '24.90'},
                                    headers={'X-CSRF-Token': 'm' * 40})
        self.assertEqual(302, response.status_code)
        matches = self.store.transaction_matches(tx['transaction_id'], owner)
        self.assertEqual([(receipt_id, 2490)], [(r['source_id'], r['allocated_cents']) for r in matches])

    def test_confirmation_rejects_forged_candidate_and_keeps_bank_transaction_unchanged(self):
        proposal = {"source_type": "contract", "source_id": "current-contract", "score": 85}
        original = self.store.bank_transaction(self.transaction["transaction_id"], "match-user")
        with patch("app.finance_web.proposals_for_transaction", return_value=[proposal]):
            response = self.client.post(
                self.url,
                data={
                    "source_type": "contract", "source_id": "forged-contract",
                    "score": "100", "allocated_amount": "123.45",
                },
                headers={"X-CSRF-Token": "m" * 40},
            )
        self.assertEqual(302, response.status_code)
        self.assertEqual([], self.store.transaction_matches(self.transaction["transaction_id"], "match-user"))
        self.assertEqual(original, self.store.bank_transaction(self.transaction["transaction_id"], "match-user"))

    def test_confirmation_uses_recomputed_server_score_and_preserves_raw_transaction(self):
        proposal = {"source_type": "contract", "source_id": "current-contract", "score": 85}
        original = self.store.bank_transaction(self.transaction["transaction_id"], "match-user")
        with patch("app.finance_web.proposals_for_transaction", return_value=[proposal]) as recompute:
            response = self.client.post(
                self.url,
                data={
                    "source_type": "contract", "source_id": "current-contract",
                    "score": "1", "allocated_amount": "50.00",
                },
                headers={"X-CSRF-Token": "m" * 40},
            )
        self.assertEqual(302, response.status_code)
        recompute.assert_called_once()
        matches = self.store.transaction_matches(self.transaction["transaction_id"], "match-user")
        self.assertEqual(1, len(matches))
        self.assertEqual(85, matches[0]["score"])
        self.assertEqual(5000, matches[0]["allocated_cents"])
        self.assertEqual(original, self.store.bank_transaction(self.transaction["transaction_id"], "match-user"))

    def test_non_finite_allocation_is_rejected_without_a_server_error(self):
        proposal = {"source_type": "contract", "source_id": "current-contract", "score": 85}
        with patch("app.finance_web.proposals_for_transaction", return_value=[proposal]):
            response = self.client.post(
                self.url,
                data={
                    "source_type": "contract", "source_id": "current-contract",
                    "allocated_amount": "Infinity",
                },
                headers={"X-CSRF-Token": "m" * 40},
            )
        self.assertEqual(302, response.status_code)
        self.assertEqual([], self.store.transaction_matches(self.transaction["transaction_id"], "match-user"))


if __name__ == "__main__":
    unittest.main()
