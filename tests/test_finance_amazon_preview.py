"""Synthetic Amazon private order and invoice preview acceptance."""

import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
import unittest
from unittest.mock import PropertyMock, patch

from app.finance_amazon_preview import CSV_LIMIT, AmazonPreviewError, match_pdf_text, parse_orders, parse_physical_orders


FIRST = "305-1234567-1234567"
SECOND = "305-1234567-1234568"
FIXTURE = (
    "Order ID,Order Date,Total Owed,Shipping Address\n"
    f"{FIRST},2026-12-01T10:00:00Z,24.90,private-address\n"
    f"{FIRST},2026-12-01T10:00:00Z,24.90,private-address\n"
    f"{SECOND},2026-12-02T10:00:00Z,24.90,private-address\n"
    "wrong,2026-12-01,24.90,private-address\n"
).encode()


class AmazonPreviewCoreTests(unittest.TestCase):
    def test_orders_group_line_rows_but_not_different_orders_with_same_amount(self):
        preview = parse_orders(FIXTURE)
        self.assertEqual([(FIRST, "2026-12-01", 2), (SECOND, "2026-12-02", 1)],
                         [(o.id, o.day, o.rows) for o in preview.orders])
        self.assertEqual(1, preview.unknown_rows)
        self.assertNotIn("private-address", repr(preview))

    def test_semicolon_dd_and_conflicting_days(self):
        preview = parse_orders(
            (f"Bestellnummer;Bestelldatum\n{FIRST};2026-12-21\n{FIRST};2026-12-23\n").encode()
        )
        self.assertEqual("", preview.orders[0].day)
        self.assertEqual(2, preview.orders[0].rows)

    def test_invalid_or_unbounded_csv(self):
        for data in (b"", b"x" * (CSV_LIMIT + 1), b"wrong,header\nbogus,other", b"Order ID\n\xff"):
            with self.subTest(length=len(data)), self.assertRaises(AmazonPreviewError):
                parse_orders(data)

    def test_physical_orders_json_keeps_missing_ids_unmatched_and_never_uses_event_date(self):
        day = {"marketplace": "DE", "orderDate": "2026-12-01T10:00:00Z",
               "eventDate": "2026-12-03T10:00:00Z"}
        records = [{**day, "orderId": FIRST, "productName": "not exported"},
                   {**day, "orderId": FIRST}, day,
                   {**day, "marketplace": "FR", "orderId": SECOND}]
        result = parse_physical_orders(json.dumps(records).encode())
        self.assertEqual([(FIRST, "2026-12-01", 2)], [(o.id, o.day, o.rows) for o in result.orders])
        self.assertEqual(2, result.unknown_rows)
        self.assertNotIn("not exported", repr(result))
        with self.assertRaises(AmazonPreviewError):
            parse_physical_orders(b'[{"marketplace":"DE","marketplace":"FR"}]')

    def test_pdf_only_explicit_unique_reference_creates_a_proposal(self):
        ids = {FIRST, SECOND}
        self.assertEqual(("suggested", FIRST, "invoice"),
                         match_pdf_text(f"Rechnung\nBestellnummer: {FIRST}\n24,90 EUR", ids))
        self.assertEqual(("suggested", FIRST, "credit"),
                         match_pdf_text(f"Gutschrift\nOrder ID:\n{FIRST}", ids))
        self.assertEqual(("ambiguous", "", "invoice"),
                         match_pdf_text(f"Invoice\nOrder Number: {FIRST}\nOrder ID: {SECOND}", ids))
        self.assertEqual(("unverified", "", "invoice"),
                         match_pdf_text(f"Rechnung\nUnbeschriftet {FIRST}\n24,90 EUR", ids))
        self.assertEqual(("unverified", FIRST, "unknown"),
                         match_pdf_text(f"Versandbestätigung\nOrder ID: {FIRST}", ids))


class AmazonPreviewHttpTests(unittest.TestCase):
    def setUp(self):
        from app import app, db
        from werkzeug.security import generate_password_hash

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        config = {k: app.config.get(k) for k in (
            "DATABASE", "DOCUMENT_ROOT", "SECRET_KEY", "TESTING", "TEST_CSRF_PROTECTION",
        )}
        self.addCleanup(lambda: app.config.update(config))
        app.config.update(DATABASE=str(self.root / "auth.sqlite3"), DOCUMENT_ROOT=str(self.root),
                          SECRET_KEY="amazon-preview-test", TESTING=True, TEST_CSRF_PROTECTION=False)
        with app.app_context():
            db.ensure_auth_database()
            conn = db.get_db()
            conn.execute(
                "INSERT INTO user(username,password,is_admin,created_at,updated_at) "
                "VALUES(?,?,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                ("amazon-test", generate_password_hash("test-only-password")),
            )
            conn.commit()
        self.app = app
        self.client = app.test_client()
        self.client.post("/auth/login", data={"username": "amazon-test", "password": "test-only-password"})
        with self.client.session_transaction() as session:
            session["_csrf_token"] = "m" * 40
            session["simpleoffice_language"] = "de"
        app.config["TEST_CSRF_PROTECTION"] = True
        self.url = "/documents/business/bookkeeping/finances/amazon-preview"

    def submit(self, csrf=True):
        return self.client.post(self.url, data={
            "orders": (io.BytesIO(FIXTURE), "synthetic.csv"),
            "pdfs": [(io.BytesIO(b"%PDF-1.6 fake"), "sensitive-private-title.pdf"),
                     (io.BytesIO(b"%PDF-1.6 fake"), "same-bytes.pdf")],
        }, headers={"X-CSRF-Token": "m" * 40} if csrf else {})

    def test_preview_requires_login_and_csrf(self):
        self.assertEqual(302, self.app.test_client().get(self.url).status_code)
        with patch("app.finance_amazon_preview._pdf_text") as reader:
            self.assertEqual(403, self.submit(csrf=False).status_code)
            reader.assert_not_called()

    def test_preview_shows_only_proposal_and_deduplicates_content(self):
        with patch("app.finance_amazon_preview._pdf_text",
                   return_value=f"Rechnung\nBestellnummer: {FIRST}") as reader:
            response = self.submit()
        self.assertEqual(200, response.status_code)
        self.assertIn("no-store", response.headers["Cache-Control"])
        body = response.get_data(as_text=True)
        self.assertIn("Passende beschriftete Bestellreferenz", body)
        self.assertIn("Doppelt in dieser Auswahl", body)
        self.assertNotIn("private-address", body)
        self.assertNotIn("sensitive-private-title", body)
        self.assertFalse(any(self.root.rglob("*.pdf")))
        reader.assert_called_once()

    def test_preview_accepts_extracted_physical_orders_json(self):
        day = {"marketplace": "DE", "orderDate": "2026-12-01T10:00:00Z",
               "eventDate": "2026-12-03T10:00:00Z"}
        payload = json.dumps([{**day, "orderId": FIRST}, day]).encode()
        response = self.client.post(self.url, data={"orders": (io.BytesIO(payload), "physical-orders.json")},
                                    headers={"X-CSRF-Token": "m" * 40})
        self.assertEqual(200, response.status_code)
        body = response.get_data(as_text=True)
        self.assertIn(FIRST, body)
        self.assertIn("Nicht zugeordnete Datensätze: 1", body)
        self.assertNotIn("2026-12-03", body)


    def test_account_profiles_stay_separate_by_owner_provider_and_use(self):
        from app.db import get_db
        from app.finance_source_profiles import add_source_profile, list_source_profiles
        from bs4 import BeautifulSoup
        from werkzeug.security import generate_password_hash

        profiles_url = self.url.replace("amazon-preview", "source-profiles")
        headers = {"X-CSRF-Token": "m" * 40}
        self.assertEqual(302, self.app.test_client().get(profiles_url).status_code)
        self.assertEqual(415, self.client.post(profiles_url, data=b"x",
                                              content_type="application/octet-stream", headers=headers).status_code)
        self.assertEqual(413, self.client.post(profiles_url, data={"label": "x" * 4097},
                                              headers=headers).status_code)
        data = {"provider": "amazon", "usage": "private", "label": "Erste Quelle"}
        self.assertEqual(403, self.client.post(profiles_url, data=data).status_code)
        self.assertEqual(303, self.client.post(profiles_url, data=data, headers=headers).status_code)
        for provider, usage, label in (
            ("amazon", "private", "Zweite Quelle"),
            ("amazon", "business", "Betrieb"),
            ("paypal", "business", "Zahlungen"),
        ):
            self.assertEqual(303, self.client.post(profiles_url, data={
                "provider": provider, "usage": usage, "label": label,
            }, headers=headers).status_code)
        self.assertEqual(400, self.client.post(profiles_url, data={
            "provider": "amazon", "usage": "made-up", "label": "Falsche Nutzung",
        }, headers=headers).status_code)
        res = self.client.get(profiles_url + "?usage=private")
        self.assertIn("no-store", res.headers["Cache-Control"])
        html = res.get_data(as_text=True)
        self.assertIn("Erste Quelle", html)
        self.assertIn("Zweite Quelle", html)
        self.assertNotIn(">Betrieb<", html)
        self.assertNotIn(">Zahlungen<", html)
        links = BeautifulSoup(html, "html.parser").select("a[href*='amazon-preview?source=']")
        self.assertEqual(2, len({link["href"] for link in links}))
        with self.app.app_context():
            db = get_db()
            uid = db.execute("SELECT id FROM user WHERE username='amazon-test'").fetchone()["id"]
            owned = {row["label"]: row["id"] for row in list_source_profiles(db, uid)}
            events = [json.loads(row[0]) for row in db.execute(
                "SELECT detail FROM security_event WHERE actor_id=? AND outcome='success'", (uid,),
            )]
            profile_events = [event for event in events
                              if event.get("endpoint", "").endswith(".source_profiles_view")]
            self.assertEqual(4, len(profile_events), profile_events)
            self.assertNotIn("Erste Quelle", json.dumps(profile_events, ensure_ascii=False))
            cur = db.execute(
                "INSERT INTO user(username,password,is_admin,created_at,updated_at) "
                "VALUES(?,?,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                ("other-source-user", generate_password_hash("test-only-password")),
            )
            other_id = cur.lastrowid
            db.commit()
            foreign_id = add_source_profile(db, other_id, "amazon", "private", "Fremde Quelle")
            self.assertEqual(1, db.execute("SELECT count(*) FROM finance_source_profile WHERE user_id=?",
                                           (other_id,)).fetchone()[0])
        for label in ("Erste Quelle", "Zweite Quelle", "Betrieb"):
            target = self.url + "?source=" + owned[label]
            result = self.client.post(target, data={"orders": (io.BytesIO(FIXTURE), "synthetic.csv")},
                                      headers=headers)
            self.assertEqual(200, result.status_code)
            parsed = BeautifulSoup(result.data, "html.parser")
            self.assertIn(label, parsed.select_one("#amazon-preview-source").get_text(" ", strip=True))
            self.assertIn(FIRST, parsed.get_text())
            self.assertIn(owned[label], parsed.select_one("form[enctype='multipart/form-data']")["action"])
        with patch("app.finance_amazon_preview.parse_orders") as parse:
            for profile_id in (foreign_id, owned["Zahlungen"], "0" * 32):
                target = self.url + "?source=" + profile_id
                self.assertEqual(404, self.client.get(target).status_code)
                self.assertEqual(404, self.client.post(target, data={
                    "orders": (io.BytesIO(FIXTURE), "synthetic.csv"),
                }, headers=headers).status_code)
            parse.assert_not_called()
        self.assertNotIn("Fremde Quelle", self.client.get(profiles_url).get_data(as_text=True))
        self.assertFalse(any(self.root.rglob("*.pdf")))

    def test_same_name_amazon_links_identify_usage_and_open_the_correct_own_source(self):
        from app.db import get_db
        from app.finance_source_profiles import add_source_profile
        from bs4 import BeautifulSoup

        label = 'Amazon "DE"'
        profiles_url = self.url.replace("amazon-preview", "source-profiles")
        with self.app.app_context():
            db = get_db()
            uid = db.execute("SELECT id FROM user WHERE username='amazon-test'").fetchone()["id"]
            targets = {usage: self.url + "?source=" + add_source_profile(db, uid, "amazon", usage, label)
                       for usage in ("private", "business")}
            add_source_profile(db, uid, "paypal", "private", label)
        for language, action, intro, personal, business in (
            ("de", "Amazon-Dateien abgleichen", "Gewählte Quelle:", "Privat", "Geschäftlich"),
            ("en", "Compare Amazon files", "Selected source:", "Personal", "Business"),
        ):
            with self.subTest(language=language):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = language
                suffix = " für" if language == "de" else " for"
                expected = {
                    targets["private"]: f"{action}{suffix} {label} · {personal}",
                    targets["business"]: f"{action}{suffix} {label} · {business}",
                }
                res = self.client.get(profiles_url)
                self.assertEqual(200, res.status_code)
                self.assertEqual("private, no-store", res.headers["Cache-Control"])
                links = BeautifulSoup(res.data, "html.parser").select("a[href*='amazon-preview?source=']")
                self.assertEqual(2, len(links))
                self.assertEqual(expected, {link["href"]: link["aria-label"] for link in links})
                self.assertEqual([action, action], [link.get_text(strip=True) for link in links])
                filtered = BeautifulSoup(self.client.get(profiles_url + "?usage=private").data, "html.parser")
                private_links = filtered.select("a[href*='amazon-preview?source=']")
                self.assertEqual([targets["private"]], [link["href"] for link in private_links])
                self.assertEqual(expected[targets["private"]], private_links[0]["aria-label"])
                active = filtered.select_one(f'a[href="{profiles_url}?usage=private"]')
                self.assertEqual(("page", personal), (active["aria-current"], active.get_text(strip=True)))
                with patch("app.finance_amazon_preview.parse_orders") as parse:
                    for path, usage_label in ((targets["private"], personal), (targets["business"], business)):
                        selected = self.client.get(path)
                        self.assertEqual(200, selected.status_code)
                        preview = BeautifulSoup(selected.data, "html.parser")
                        self.assertEqual(f"{intro} {label} · {usage_label}",
                                         preview.select_one("#amazon-preview-source").get_text(" ", strip=True))
                        self.assertEqual(path, preview.select_one("form[enctype]")["action"])
                    parse.assert_not_called()

    def test_audit_keeps_preview_refusal_without_reading_form(self):
        from flask import Response, g
        from app.request_audit import audit_mutation_response

        with self.app.test_request_context(self.url, method="POST", content_type="multipart/form-data"):
            g.user = {"id": None, "username": "amazon-test"}
            cls = self.app.request_class
            with (patch.object(cls, "form", new_callable=PropertyMock) as form,
                  patch.object(cls, "files", new_callable=PropertyMock) as files,
                  patch("app.request_audit.audit") as logger):
                response = audit_mutation_response(Response(status=413))
                form.assert_not_called()
                files.assert_not_called()
                logger.assert_called_once()
            self.assertEqual(413, response.status_code)
            self.assertEqual("failed", logger.call_args.kwargs["outcome"])
            self.assertEqual([], logger.call_args.kwargs["detail"]["form_fields"])
            self.assertEqual([], logger.call_args.kwargs["detail"]["file_fields"])

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_AMAZON_PREVIEW_BROWSER") == "1",
                         "run on the prepared Chromium runner")
    def test_mobile_finance_navigation_compares_orders_and_real_invoice(self):
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        self.assertIsNotNone(shutil.which("pdftotext"), "Poppler is required for this acceptance")
        day = {"marketplace": "DE", "orderDate": "2026-12-01T10:00:00Z",
               "eventDate": "2026-12-03T10:00:00Z"}
        orders = json.dumps([{**day, "orderId": FIRST}, day]).encode()
        pdf = _invoice_fixture()
        cookie_name = self.app.config.get("SESSION_COOKIE_NAME", "session")
        cookie = self.client.get_cookie(cookie_name)
        with make_server("127.0.0.1", 0, self.app, threaded=True) as server:
            origin = f"http://127.0.0.1:{server.server_port}"
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as pw:
                    browser = pw.chromium.launch()
                    context = browser.new_context(viewport={"width": 390, "height": 844})
                    try:
                        context.add_cookies([{"name": cookie_name, "value": cookie.value, "url": origin}])
                        page = context.new_page()
                        page.goto(origin + self.url.rsplit("/", 1)[0], wait_until="domcontentloaded")
                        page.locator('a[href="' + self.url + '"]').press("Enter")
                        expect(page).to_have_url(origin + self.url)
                        expect(page.get_by_role("heading", name="Amazon-Einkäufe: Importvorschau")).to_be_visible()
                        expect(page.locator('label[for="amazon-order-csv"]')).to_contain_text(
                            "Bestelldatei, CSV oder JSON"
                        )
                        page.locator("#amazon-order-csv").set_input_files({
                            "name": "physical-orders.json", "mimeType": "application/json", "buffer": orders,
                        })
                        expect(page.locator('label[for="amazon-invoices"]')).to_contain_text("Rechnungs-PDFs")
                        upload = page.locator("#amazon-invoices")
                        upload.set_input_files([
                            {"name": name, "mimeType": "application/pdf", "buffer": pdf}
                            for name in ("only-for-this-test.pdf", "duplicate.pdf")
                        ])
                        submit = page.get_by_role("button", name="Dateien abgleichen")
                        upload.focus()
                        for _ in range(3):
                            page.keyboard.press("Tab")
                            if submit.evaluate("(element) => element === document.activeElement"):
                                break
                        expect(submit).to_be_focused()
                        with page.expect_navigation(wait_until="domcontentloaded") as navigation:
                            page.keyboard.press("Enter")
                        response = navigation.value
                        self.assertEqual(200, response.status)
                        self.assertIn("no-store", response.headers["cache-control"])
                        expect(page.get_by_text("Nicht zugeordnete Datensätze: 1")).to_be_visible()
                        expect(page.get_by_text("Passende beschriftete Bestellreferenz", exact=False)).to_contain_text(FIRST)
                        expect(page.get_by_text("Doppelt in dieser Auswahl", exact=False)).to_be_visible()
                        expect(page.locator("main")).not_to_contain_text("only-for-this-test.pdf")
                        expect(page.locator("main")).not_to_contain_text("2026-12-03")
                        self.assertFalse(any(self.root.rglob("*.pdf")))
                        page.locator('main a[href="' + self.url.rsplit("/", 1)[0] + '"]').press("Enter")
                        expect(page).to_have_url(origin + self.url.rsplit("/", 1)[0])
                        profiles_url = self.url.replace("amazon-preview", "source-profiles")
                        page.locator('a[href="' + profiles_url + '"]').press("Enter")
                        label = "QA Amazon"
                        targets = {}
                        for width, use, usage_label in ((390, "private", "Privat"), (1280, "business", "Geschäftlich")):
                            page.set_viewport_size({"width": width, "height": 844})
                            page.locator("#finance-profile-name").fill(label)
                            page.locator("#finance-profile-provider").select_option("amazon")
                            usage = page.locator("#finance-profile-usage")
                            usage.select_option(use)
                            usage.focus()
                            page.keyboard.press("Tab")
                            add = page.get_by_role("button", name="Quelle anlegen")
                            expect(add).to_be_focused()
                            page.keyboard.press("Enter")
                            link = page.get_by_role(
                                "link", name=f"Amazon-Dateien abgleichen für {label} · {usage_label}", exact=True,
                            )
                            expect(link).to_have_count(1)
                            expect(link).to_have_text("Amazon-Dateien abgleichen")
                            targets[use] = link.get_attribute("href")
                            self.assertIn("?source=", targets[use])
                            link.press("Enter")
                            expect(page).to_have_url(origin + targets[use])
                            expect(page.locator("#amazon-preview-source")).to_have_text(
                                f"Gewählte Quelle: {label} · {usage_label}",
                            )
                            expect(page.locator("form[enctype]")).to_have_attribute("action", targets[use])
                            page.locator('main a[href="' + profiles_url + '"]').press("Enter")
                        self.assertNotEqual(targets["private"], targets["business"])
                        for usage_label in ("Privat", "Geschäftlich"):
                            expect(page.get_by_role("link", name=f"Amazon-Dateien abgleichen für {label} · {usage_label}",
                                                    exact=True)).to_have_count(1)
                        filters = page.get_by_role("navigation", name="Quellen filtern")
                        filters.get_by_role("link", name="Privat", exact=True).press("Enter")
                        expect(page.get_by_role("link", name=f"Amazon-Dateien abgleichen für {label} · Privat",
                                                exact=True)).to_have_attribute("href", targets["private"])
                        expect(page.get_by_role("link", name=f"Amazon-Dateien abgleichen für {label} · Geschäftlich",
                                                exact=True)).to_have_count(0)
                        with self.client.session_transaction() as state:
                            state["simpleoffice_language"] = "en"
                        english_cookie = self.client.get_cookie(cookie_name)
                        context.add_cookies([{"name": cookie_name, "value": english_cookie.value, "url": origin}])
                        page.goto(origin + profiles_url, wait_until="domcontentloaded")
                        for use, name in (("business", "Business"), ("private", "Personal")):
                            link = page.get_by_role(
                                "link", name=f"Compare Amazon files for {label} · {name}", exact=True,
                            )
                            expect(link).to_have_attribute("href", targets[use])
                            link.press("Enter")
                            expect(page).to_have_url(origin + targets[use])
                            expect(page.locator("#amazon-preview-source")).to_have_text(
                                f"Selected source: {label} · {name}",
                            )
                            page.get_by_role("link", name="Choose a specific source", exact=True).press("Enter")
                    finally:
                        context.close()
                        browser.close()
            finally:
                server.shutdown()
                thread.join(timeout=5)


def _invoice_fixture() -> bytes:
    """One-page PDF with an actual extractable, explicitly labeled order reference."""
    stream = f"BT /F1 14 Tf 50 750 Td (Rechnung) Tj 0 -24 Td (Bestellnummer: {FIRST}) Tj ET".encode()
    objects = (
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources "
        b"<< /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream",
    )
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out.extend(f"{index} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        out.extend(f"{offset:010d} 00000 n \n".encode())
    out.extend(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(out)
