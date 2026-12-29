"""PayPal preview: strictly synthetic amounts, identities and report files."""
import csv
import hashlib
import os
import threading
from io import BytesIO, StringIO
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
import unittest

from bs4 import BeautifulSoup
from app import app, db
from app.finance_paypal_preview import CSV_LIMIT, MAX_ROWS, PayPalPreviewError, parse_activity_csv
from tests.http_api_fixture import PublicHttpTestCase

LIST = "/documents/business/bookkeeping/finances/source-profiles"
PREVIEW = "/documents/business/bookkeeping/finances/paypal-preview"
HEADER = ("Date", "Time", "TimeZone", "Type", "Status", "Currency", "Gross", "Fee", "Net",
          "Transaction ID", "Reference Txn ID", "Balance Impact", "Balance", "Name")
ROWS = (
    ("01/15/2026", "10:30:00", "PST", "Synthetic payment", "Completed", "EUR", "1,200.00", "-20.10",
     "1179.90", "SYNTH001", "", "Credit", "1179.90", "Synthetic private name"),
    ("01/16/2026", "10:30:00", "PST", "Synthetic refund", "Completed", "EUR", "-40.00", "+0.70",
     "-39.30", "SYNTH002", "SYNTH001", "Debit", "1140.60", "Synthetic private name"),
    ("01/16/2026", "10:30:00", "PST", "Authorization", "Pending", "USD", "17.00", "",
     "", "SYNTH003", "", "Memo", "", "Synthetic private name"),
)


def payload(rows=ROWS, header=HEADER):
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(header)
    writer.writerows(rows)
    return output.getvalue().encode("utf-8")


class PayPalParserTests(unittest.TestCase):
    def test_exact_signed_fields_and_duplicate_ids_are_not_combined(self):
        raw = payload((*ROWS, ROWS[0]))
        preview = parse_activity_csv(raw)
        self.assertEqual(hashlib.sha256(raw).hexdigest(), preview.digest)
        self.assertEqual((2, 3, 4, 5), tuple(row.line for row in preview.rows))
        self.assertEqual(("1200.00", "-20.10", "1179.90", "EUR", "Credit"),
                         (preview.rows[0].gross, preview.rows[0].fee, preview.rows[0].net,
                          preview.rows[0].currency, preview.rows[0].impact))
        self.assertEqual(("-40.00", "+0.70", "-39.30", "SYNTH001"),
                         (preview.rows[1].gross, preview.rows[1].fee, preview.rows[1].net, preview.rows[1].reference))
        self.assertEqual(("17.00", "", "", "USD", "Memo", "Pending"),
                         (preview.rows[2].gross, preview.rows[2].fee, preview.rows[2].net,
                          preview.rows[2].currency, preview.rows[2].impact, preview.rows[2].status))
        self.assertEqual(frozenset({"SYNTH001"}), preview.repeated_ids)
        multi = parse_activity_csv(payload(((*ROWS[0][:-1], "Ignored\nname"), ROWS[1])))
        self.assertEqual((2, 3, 4), (multi.rows[0].line, multi.rows[0].end_line, multi.rows[1].line))
        self.assertEqual("01/15/2026", multi.rows[0].day)  # exported text, not guessed locale

    def test_malformed_and_oversize_reject_whole_report(self):
        for raw, code in (
            (b"A,B\n1,2\n", "format"), (payload(header=(*HEADER[:-1], "Date")), "format"),
            (payload((ROWS[0][:-1],)), "format"), (payload(((*ROWS[0][:6], "1.200,00", *ROWS[0][7:]),)), "numbers"),
            (payload(((*ROWS[0][:6], "NaN", *ROWS[0][7:]),)), "numbers"),
            (payload(((*ROWS[0][:11], "Unknown", *ROWS[0][12:]),)), "format"),
            (payload(((*ROWS[0][:4], "Unknown", *ROWS[0][5:]),)), "format"),
            (payload(((*ROWS[0][:5], "eUr", *ROWS[0][6:]),)), "format"),
            (payload(((*ROWS[0][:5], "ZZZ", *ROWS[0][6:]),)), "format"),
            (payload((ROWS[0],) * (MAX_ROWS + 1)), "rows"), (b"x" * (CSV_LIMIT + 1), "size"),
        ):
            with self.subTest(code=code, length=len(raw)):
                with self.assertRaisesRegex(PayPalPreviewError, "^" + code + "$"):
                    parse_activity_csv(raw)


class PayPalPreviewHttpTests(PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        from app.password_security import hash_password
        with app.app_context():
            connection = db.get_db()
            connection.execute("INSERT INTO user(username,password,is_admin,created_at,updated_at) VALUES(?,?,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                               ("second", hash_password("test-only-api-password")))
            connection.commit()
            self.owner = connection.execute("SELECT id FROM user WHERE username='owner'").fetchone()[0]
            self.foreign = connection.execute("SELECT id FROM user WHERE username='second'").fetchone()[0]
        self.ids = tuple("0" * 25 + str(i) + "bbbbbb" for i in range(1, 5))
        self.foreign_id = "f" + "0" * 24 + "1bbbbbb"
        with app.app_context():
            from app.finance_source_profiles import add_source_profile
            connection = db.get_db()
            for id_, provider, usage, owner in (
                (self.ids[0], "paypal", "private", self.owner),
                (self.ids[1], "paypal", "private", self.owner),
                (self.ids[2], "paypal", "business", self.owner),
                (self.ids[3], "amazon", "private", self.owner),
                (self.foreign_id, "paypal", "private", self.foreign),
            ):
                with patch("app.finance_source_profiles.uuid4", return_value=SimpleNamespace(hex=id_)):
                    add_source_profile(connection, owner, provider, usage, "Haus")
        self.headers = self._csrf_headers(self.client, LIST)
        self.client.get(self.path(self.ids[0]))

    def path(self, key):
        return PREVIEW + "?source=" + key

    def post(self, key, raw, *, headers=None):
        return self.client.post(self.path(key), data={"activity": (BytesIO(raw), "synthetic.csv")},
                                headers=self.headers if headers is None else headers)

    def business_data(self):
        with app.app_context():
            connection = db.get_db()
            names = [row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'finance_%' ORDER BY name")]
            data = {name: [tuple(row) for row in connection.execute(f'SELECT * FROM "{name}"')] for name in names}
        root = Path(app.config["DOCUMENT_ROOT"])
        # Ordinary authenticated HTTP calls advance this existing usage database.
        # Compare actual licence invoices/months and check report data never enters it;
        # other document-root files must remain byte-identical.
        import sqlite3
        license_path = root / ".simpleoffice-meta/licensing.sqlite3"
        files = {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
                 for p in root.rglob("*") if p.is_file() and p != license_path}
        if license_path.exists():
            with sqlite3.connect(license_path.as_uri() + "?mode=ro", uri=True) as connection:
                data["license_invoice"] = connection.execute("SELECT * FROM license_invoice").fetchall()
                data["license_month"] = connection.execute("SELECT * FROM license_month").fetchall()
            for marker in (b"SYNTH001", b"synthetic.csv", b"Synthetic private name"):
                self.assertNotIn(marker, license_path.read_bytes())
        return data, files

    def test_two_private_business_sources_repeated_preview_no_booking_or_files(self):
        before = self.business_data()
        raw = payload((*ROWS, ROWS[0]))
        for language, identity, personal, business in (
            ("de", "Kennung", "Privat", "Geschäftlich"), ("en", "ID", "Personal", "Business"),
        ):
            with self.client.session_transaction() as state:
                state["simpleoffice_language"] = language
            links = BeautifulSoup(self.client.get(LIST).data, "html.parser")
            for key, ref, usage in ((self.ids[0], "1bbbbbb", personal),
                                    (self.ids[1], "2bbbbbb", personal),
                                    (self.ids[2], "", business)):
                with self.subTest(language=language, source=key):
                    path = self.path(key)
                    own = links.select_one(f'a[href="{path}"]')
                    self.assertIsNotNone(own)
                    if ref:
                        self.assertTrue(own["aria-label"].endswith(identity + " " + ref))
                    shown = self.client.get(path)
                    self.assertEqual(200, shown.status_code)
                    self.assertNotIn("SYNTH001", shown.get_data(as_text=True))
                    result = self.post(key, raw)
                    self.assertEqual(200, result.status_code)
                    self.assertIn("no-store", result.headers["Cache-Control"])
                    self.assertEqual("no-referrer", result.headers["Referrer-Policy"])
                    page = BeautifulSoup(result.data, "html.parser")
                    self.assertIn(usage, page.select_one("#paypal-source").get_text(" ", strip=True))
                    self.assertEqual(path, page.select_one("form[enctype]")["action"])
                    if ref:
                        self.assertEqual(ref, page.select_one("#paypal-source [data-source-profile-ref]").get_text(strip=True))
                    else:
                        self.assertIsNone(page.select_one("#paypal-source [data-source-profile-ref]"))
                    rows = page.select("[data-paypal-row]")
                    self.assertEqual(4, len(rows))
                    self.assertEqual("-20.10", rows[0].select_one("[data-paypal-fee]").get_text(strip=True))
                    self.assertEqual("Memo", rows[2].select_one("[data-paypal-impact]").get_text(strip=True))
                    self.assertEqual("—", rows[2].select_one("[data-paypal-net]").get_text(strip=True))
                    self.assertEqual(2, len(page.select(".badge.text-bg-warning")))
                    self.assertIn(hashlib.sha256(raw).hexdigest(), page.get_text())
                    self.assertNotIn("Synthetic private name", page.get_text())
                    self.assertNotIn(self.foreign_id, result.get_data(as_text=True))
        self.assertEqual(before, self.business_data())
        with app.app_context():
            events = " ".join(row[0] for row in db.get_db().execute("SELECT detail FROM security_event"))
            self.assertNotIn("SYNTH001", events)
            self.assertNotIn("synthetic.csv", events)

    def test_bare_get_requires_explicit_source_selection(self):
        before = self.business_data()
        for language in ("de", "en"):
            with self.subTest(language=language):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = language
                with (patch("app.finance_source_profiles.lookup_source_profile") as lookup,
                      patch("app.finance_source_profiles.list_source_profiles") as listing,
                      patch("app.finance_paypal_preview.parse_activity_csv") as parse):
                    response = self.client.get(PREVIEW)
                    self.assertEqual(303, response.status_code)
                    self.assertEqual(LIST, response.headers["Location"])
                    self.assertIn("no-store", response.headers["Cache-Control"])
                    self.assertEqual("no-referrer", response.headers["Referrer-Policy"])
                    for value in (*self.ids, self.foreign_id, "Haus", "SYNTH001"):
                        self.assertNotIn(value, response.get_data(as_text=True))
                    lookup.assert_not_called()
                    listing.assert_not_called()
                    parse.assert_not_called()
                selection = self.client.get(response.headers["Location"])
                self.assertEqual(200, selection.status_code)
                page = BeautifulSoup(selection.data, "html.parser")
                links = page.select('a[href*="paypal-preview?source="]')
                self.assertEqual({self.path(key) for key in self.ids[:3]}, {link["href"] for link in links})
                self.assertNotIn(self.foreign_id, selection.get_data(as_text=True))
                self.assertIsNone(page.select_one("#paypal-source, #paypal-activity, [data-paypal-row]"))
        self.assertEqual(before, self.business_data())

    def test_bare_get_permission_revoked_is_not_redirected(self):
        second = app.test_client()
        self._login(second, "second")
        initial = second.get(PREVIEW)
        self.assertEqual(303, initial.status_code)
        self.assertEqual(LIST, initial.headers["Location"])
        with app.app_context():
            connection = db.get_db()
            connection.execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) "
                               "VALUES (?,'contacts',0,CURRENT_TIMESTAMP)", (self.foreign,))
            connection.commit()
        with (patch("app.finance_source_profiles.lookup_source_profile") as lookup,
              patch("app.finance_paypal_preview.parse_activity_csv") as parse):
            for path in (PREVIEW, initial.headers["Location"]):
                denied = second.get(path)
                self.assertEqual(403, denied.status_code)
                self.assertNotIn("Location", denied.headers)
                self.assertNotIn(self.foreign_id, denied.get_data(as_text=True))
                self.assertNotIn("Haus", denied.get_data(as_text=True))
            lookup.assert_not_called()
            parse.assert_not_called()

    def test_invalid_source_and_request_do_not_enter_parser(self):
        with patch("app.finance_paypal_preview.parse_activity_csv") as parse:
            for key in (self.foreign_id, self.ids[3], "0" * 32, "", "invalid"):
                self.assertEqual(404, self.client.get(self.path(key)).status_code)
                self.assertEqual(404, self.post(key, payload()).status_code)
            self.assertEqual(303, self.client.get(PREVIEW).status_code)
            self.assertEqual(400, self.client.post(PREVIEW, data={"activity": (BytesIO(payload()), "synthetic.csv")},
                                                   headers=self.headers).status_code)
            duplicate = self.path(self.ids[0]) + "&source=" + self.ids[1]
            self.assertEqual(400, self.client.get(duplicate).status_code)
            self.assertEqual(400, self.client.post(duplicate, data={"activity": (BytesIO(payload()), "synthetic.csv")},
                                                   headers=self.headers).status_code)
            oversized = self.post(self.ids[0], b"x" * (CSV_LIMIT + 128 * 1024))
            self.assertEqual(413, oversized.status_code)
            self.assertIn("Ressourcengrenze", oversized.get_data(as_text=True))
            self.assertNotIn("konfigurierte Upload-Limit", oversized.get_data(as_text=True))
            self.assertEqual(403, self.post(self.ids[0], payload(), headers={}).status_code)
            parse.assert_not_called()
        response = self.post(self.ids[0], b"unsupported\n")
        self.assertEqual(400, response.status_code)
        self.assertIsNone(BeautifulSoup(response.data, "html.parser").select_one("[data-paypal-row]"))
        raw = payload(((*ROWS[0][:3], "<script>synthetic</script>", *ROWS[0][4:]),))
        result = self.post(self.ids[0], raw)
        self.assertEqual(200, result.status_code)
        self.assertIn("&lt;script&gt;synthetic&lt;/script&gt;", result.get_data(as_text=True))
        self.assertNotIn("<script>synthetic</script>", result.get_data(as_text=True))

    def test_source_transfer_after_parse_discards_result_and_session_after_render(self):
        from flask import render_template as original_render

        def transfer(raw):
            preview = parse_activity_csv(raw)
            connection = db.get_db()
            connection.execute("UPDATE finance_source_profile SET user_id=? WHERE id=?", (self.foreign, self.ids[0]))
            connection.commit()
            return preview
        with patch("app.finance_paypal_preview.parse_activity_csv", side_effect=transfer):
            response = self.post(self.ids[0], payload())
        self.assertEqual(409, response.status_code)
        self.assertNotIn("SYNTH001", response.get_data(as_text=True))

        def revoke(template, *args, **kwargs):
            result = original_render(template, *args, **kwargs)
            if template == "finance/paypal_preview.html":
                connection = db.get_db()
                connection.execute("UPDATE user SET auth_version=auth_version+1 WHERE id=?", (self.owner,))
                connection.commit()
            return result
        with patch("flask.render_template", side_effect=revoke):
            response = self.post(self.ids[1], payload())
        self.assertEqual(403, response.status_code)
        self.assertNotIn("SYNTH001", response.get_data(as_text=True))
        self.assertIn("no-store", response.headers["Cache-Control"])

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_SOURCE_PROFILE_BROWSER") == "1",
                         "prepared Chromium runner required")
    def test_paypal_csv_keyboard_visible_identity_and_amounts_de_en(self):
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        raw = payload((*ROWS, ROWS[0]))
        cookie_name = app.config.get("SESSION_COOKIE_NAME", "session")
        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            origin = f"http://127.0.0.1:{server.server_port}"
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(executable_path=os.environ.get("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH") or None)
                    try:
                        for language, width, identity, personal, business, action, field, submit, heading, repeated, back in (
                            ("de", 390, "Kennung", "Privat", "Geschäftlich", "PayPal-CSV prüfen für",
                             "Aktivitätsbericht (CSV)", "CSV prüfen", "Berichtszeilen (4)", "Wiederholte ID", "Konkrete Quelle wählen"),
                            ("en", 1280, "ID", "Personal", "Business", "Preview PayPal CSV for",
                             "Activity Download CSV", "Preview CSV", "Report rows (4)", "Repeated ID", "Choose a specific source"),
                        ):
                            with self.client.session_transaction() as state:
                                state["simpleoffice_language"] = language
                            cookie = self.client.get_cookie(cookie_name)
                            with browser.new_context(viewport={"width": width, "height": 844}) as ctx:
                                ctx.add_cookies([{"name": cookie_name, "value": cookie.value, "url": origin}])
                                page = ctx.new_page()
                                bare = page.goto(origin + PREVIEW)
                                self.assertEqual(200, bare.status)
                                expect(page).to_have_url(origin + LIST)
                                expect(page.locator("#paypal-source, #paypal-activity, [data-paypal-row]")).to_have_count(0)
                                page.goto(origin + LIST + "?usage=private")
                                first = page.get_by_role("link", name=f"{action} Haus · {personal} · {identity} 1bbbbbb", exact=True)
                                second = page.get_by_role("link", name=f"{action} Haus · {personal} · {identity} 2bbbbbb", exact=True)
                                expect(first).to_be_visible()
                                expect(second).to_be_visible()
                                expect(second.locator("xpath=..").locator("[data-source-profile-ref]")).to_contain_text("2bbbbbb")
                                expect(page.locator(f'a[href="{self.path(self.foreign_id)}"]')).to_have_count(0)
                                first.focus()
                                expect(first).to_be_focused()
                                page.keyboard.press("Tab")
                                expect(second).to_be_focused()
                                with page.expect_navigation(wait_until="domcontentloaded") as chosen:
                                    page.keyboard.press("Enter")
                                self.assertEqual(200, chosen.value.status)
                                self._browser_submit_and_check_paypal(page, origin, self.ids[1], personal,
                                                                      f"{identity} 2bbbbbb", field, submit, heading, repeated, raw)

                                change = page.get_by_role("link", name=back, exact=True)
                                change.focus()
                                expect(change).to_be_focused()
                                with page.expect_navigation(wait_until="domcontentloaded") as returned:
                                    page.keyboard.press("Enter")
                                self.assertEqual(200, returned.value.status)
                                expect(page).to_have_url(origin + LIST)
                                business_filter = page.locator('a[href$="usage=business"]')
                                business_filter.focus()
                                expect(business_filter).to_be_focused()
                                with page.expect_navigation(wait_until="domcontentloaded") as filtered:
                                    page.keyboard.press("Enter")
                                self.assertEqual(200, filtered.value.status)
                                expect(page).to_have_url(origin + LIST + "?usage=business")
                                business_link = page.get_by_role("link", name=f"{action} Haus · {business}", exact=True)
                                business_link.focus()
                                expect(business_link).to_be_focused()
                                with page.expect_navigation(wait_until="domcontentloaded") as chosen:
                                    page.keyboard.press("Enter")
                                self.assertEqual(200, chosen.value.status)
                                self._browser_submit_and_check_paypal(page, origin, self.ids[2], business,
                                                                      "", field, submit, heading, repeated, raw)
                                for wrong in (self.foreign_id, self.ids[3]):
                                    denied = page.goto(origin + self.path(wrong))
                                    self.assertEqual(404, denied.status)
                                    expect(page.locator("#paypal-source")).to_have_count(0)
                                    expect(page.locator("[data-paypal-row]")).to_have_count(0)
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                worker.join(timeout=5)

    def _browser_submit_and_check_paypal(self, page, origin, source, usage, ref, field, submit, heading, repeated, raw):
        from playwright.sync_api import expect

        path = self.path(source)
        expect(page).to_have_url(origin + path)
        form = page.locator('form[enctype="multipart/form-data"]')
        expect(form).to_have_attribute("action", path)
        selected = page.locator("#paypal-source")
        expect(selected).to_contain_text(f"Haus · PayPal · {usage}")
        if ref:
            expect(selected).to_contain_text(ref)
            expect(selected.locator("[data-source-profile-ref]")).to_be_visible()
        else:
            expect(selected.locator("[data-source-profile-ref]")).to_have_count(0)
        expect(page.locator("[data-paypal-row]")).to_have_count(0)
        # Shared UI adds a visible required marker to the label. Verify the
        # exact localized text and its native association separately.
        upload = form.locator('input#paypal-activity[type=file]')
        label = form.locator('label[for=paypal-activity]')
        expect(label).to_be_visible()
        expect(label.locator(".so-required-marker")).to_have_text("*")
        expect(label.locator(".so-required-marker")).to_have_attribute("aria-hidden", "true")
        self.assertEqual(field, label.evaluate(
            """el => [...el.childNodes].filter(n => n.nodeType === Node.TEXT_NODE)
                .map(n => n.textContent).join("").trim()"""))
        self.assertTrue(upload.evaluate(
            "el => el.required && el.labels.length === 1 && el.labels[0].control === el"))
        upload.set_input_files({"name": "synthetic.csv", "mimeType": "text/csv", "buffer": raw})
        upload.focus()
        expect(upload).to_be_focused()
        button = page.get_by_role("button", name=submit, exact=True)
        page.keyboard.press("Tab")
        expect(button).to_be_focused()
        with page.expect_navigation(wait_until="domcontentloaded") as submitted:
            page.keyboard.press("Enter")
        self.assertEqual(200, submitted.value.status)
        self.assertEqual(("POST", origin + path), (submitted.value.request.method, submitted.value.url))
        expect(form).to_have_attribute("action", path)
        expect(selected).to_contain_text(f"Haus · PayPal · {usage}")
        if ref:
            expect(selected).to_contain_text(ref)
        else:
            expect(selected.locator("[data-source-profile-ref]")).to_have_count(0)
        region = page.get_by_role("region", name=heading, exact=True)
        expect(region).to_be_visible()
        button.focus()
        page.keyboard.press("Tab")
        expect(region).to_be_focused()
        rows = region.locator("[data-paypal-row]")
        expect(rows).to_have_count(4)
        for index, (gross, fee, net, impact, currency) in enumerate((
            ("1200.00", "-20.10", "1179.90", "Credit", "EUR"),
            ("-40.00", "+0.70", "-39.30", "Debit", "EUR"),
            ("17.00", "—", "—", "Memo", "USD"),
            ("1200.00", "-20.10", "1179.90", "Credit", "EUR"),
        )):
            row = rows.nth(index)
            expect(row.get_by_role("rowheader")).to_have_text(str(index + 2))
            for attribute, value in (("gross", gross), ("fee", fee), ("net", net), ("impact", impact)):
                cell = row.locator(f"[data-paypal-{attribute}]")
                cell.scroll_into_view_if_needed()
                expect(cell).to_be_visible()
                expect(cell).to_have_text(value)
            expect(row.locator("td").nth(2)).to_have_text(currency)
        badges = region.locator(".badge.text-bg-warning")
        expect(badges).to_have_count(2)
        for index in (0, 3):
            transaction = rows.nth(index).get_by_text("SYNTH001", exact=True)
            transaction.scroll_into_view_if_needed()
            expect(transaction).to_be_visible()
            badge = rows.nth(index).locator(".badge.text-bg-warning")
            badge.scroll_into_view_if_needed()
            expect(badge).to_be_visible()
            expect(badge).to_have_text(repeated)
        expect(page.get_by_text(hashlib.sha256(raw).hexdigest(), exact=True)).to_be_visible()
        expect(page.locator("main")).not_to_contain_text("Synthetic private name")
