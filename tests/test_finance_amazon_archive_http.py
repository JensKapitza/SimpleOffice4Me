"""Actual archived-PDF Amazon preview, synthetic orders only."""

import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
import unittest
from unittest.mock import patch

from bs4 import BeautifulSoup
from flask import render_template
from reportlab.pdfgen import canvas
from werkzeug.security import generate_password_hash

from app import app, db
from app.document_store import DocumentStore, atomic_json_write
from app.finance_amazon_preview import CSV_LIMIT, _pdf_text, parse_orders
from app.finance_source_profiles import add_source_profile
from app.finance_store import FinanceStore

ORDER = "305-1234567-1234567"
OTHER = "305-1234567-1234568"
BASE = "/documents/business/bookkeeping/finances/amazon-preview/from-document/"


def pdf_bytes(lines):
    target = io.BytesIO()
    pdf = canvas.Canvas(target)
    for index, value in enumerate(lines):
        pdf.drawString(40, 750 - 20 * index, value)
    pdf.save()
    return target.getvalue()


def orders_csv(identifier=ORDER):
    return f"Order ID,Order Date,Shipping Address\n{identifier},2026-12-01,private-address\n".encode()


class ArchivedAmazonHTTPTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "documents"
        previous = app.config.copy()
        self.addCleanup(lambda: (app.config.clear(), app.config.update(previous)))
        app.config.update(DATABASE=str(Path(temporary.name) / "auth.sqlite3"),
                          DOCUMENT_ROOT=str(self.root), SECRET_KEY="synthetic-amazon-archive",
                          TESTING=True, TEST_CSRF_PROTECTION=False)
        with app.app_context():
            db.ensure_auth_database()
            conn = db.get_db()
            for user in ("archive-user", "other-user"):
                conn.execute("INSERT INTO user(username,password,is_admin,created_at,updated_at) VALUES(?,?,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                             (user, generate_password_hash("test-only-password")))
            conn.commit()
            self.actor = conn.execute("SELECT id FROM user WHERE username='archive-user'").fetchone()[0]
            other = conn.execute("SELECT id FROM user WHERE username='other-user'").fetchone()[0]
            self.private = add_source_profile(conn, self.actor, "amazon", "private", "Same fixture")
            self.business = add_source_profile(conn, self.actor, "amazon", "business", "Same fixture")
            self.paypal = add_source_profile(conn, self.actor, "paypal", "private", "PayPal fixture")
            self.foreign = add_source_profile(conn, other, "amazon", "private", "Foreign source")
        self.client = app.test_client()
        self.client.post("/auth/login", data={"username": "archive-user", "password": "test-only-password"})
        with self.client.session_transaction() as state:
            state["_csrf_token"] = "m" * 40
            state["simpleoffice_language"] = "de"
        app.config["TEST_CSRF_PROTECTION"] = True
        self.store = DocumentStore(self.root)
        self.original = pdf_bytes(["Invoice", f"Order ID: {ORDER}", "Confidential line not displayed"])
        self.doc = self.store.import_upload(io.BytesIO(self.original), "synthetic-archive.pdf", "archive-user", archive=True)
        self.url = BASE + self.doc["document_id"]
        self.policy_path = self.store.ensure_folder_policy(self.root / self.doc["last_path"].rsplit("/", 1)[0])
        self.policy = self.store._read_json(self.policy_path, {})
        self.policy.update(access_enabled=True, inherit=False, grants=[{"principal": "archive-user", "role": "read"}])
        atomic_json_write(self.policy_path, self.policy)

    def form(self, url=None):
        response = self.client.get(url or self.url)
        self.assertEqual(200, response.status_code)
        page = BeautifulSoup(response.data, "html.parser")
        options = {option["value"].split(":")[0]: option["value"]
                   for option in page.select("#archive-amazon-source option[value]") if option["value"]}
        return page, options, page.select_one("input[name=source_revision]")["value"]

    def post(self, token, revision, *, url=None, content=None, filename="orders.csv", csrf=True):
        return self.client.post(url or self.url, data={
            "_csrf_token": "m" * 40 if csrf else "wrong-token",
            "source_revision": revision, "source_profile": token,
            "orders": (io.BytesIO(orders_csv() if content is None else content), filename),
        })

    def assert_private_denial(self, response, status):
        self.assertEqual(status, response.status_code)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual("no-referrer", response.headers["Referrer-Policy"])
        for value in (b"synthetic-archive.pdf", self.doc["sha256"].encode(), ORDER.encode(),
                      b"Same fixture", b"Foreign source", b"archive-amazon-match"):
            self.assertNotIn(value, response.data)

    @unittest.skipUnless(shutil.which("pdftotext"), "local Poppler needed")
    def test_existing_original_matches_both_explicit_sources_without_import_or_link(self):
        finance = FinanceStore(self.root)
        second = self.store.import_upload(io.BytesIO(pdf_bytes(["Credit note", f"Order ID: {ORDER}"])),
                                          "synthetic-credit.pdf", "archive-user", archive=True)
        blank = self.store.import_upload(io.BytesIO(pdf_bytes(["No labelled order evidence"])),
                                         "synthetic-unverified.pdf", "archive-user", archive=True)
        duplicate = self.store.import_upload(io.BytesIO(self.original),
                                             "synthetic-original-copy.pdf", "archive-user", archive=True)
        with finance._db() as connection:
            snapshot = list(connection.iterdump())
        before_documents = {row["document_id"]: row["sha256"] for row in self.store.list_documents()}
        before_files = {p.relative_to(self.root): hashlib.sha256(p.read_bytes()).hexdigest()
                        for p in self.root.rglob("*.pdf")}
        link = self.client.get(f"/documents/{self.doc['document_id']}")
        self.assertIn(self.url.encode(), link.data)
        for lang, usage, profile_id in (("de", "Privat", self.private), ("en", "Business", self.business)):
            with self.subTest(lang=lang):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = lang
                page, options, revision = self.form()
                self.assertEqual({self.private, self.business}, set(options))
                self.assertNotIn("Foreign source", page.get_text())
                self.assertNotIn("PayPal fixture", page.get_text())
                if lang == "en":
                    data = json.dumps([{"marketplace": "DE", "orderDate": "2026-12-01",
                                        "eventDate": "2026-12-02", "orderId": ORDER}]).encode()
                    response = self.post(options[profile_id], revision, content=data, filename="PhysicalOrders.json")
                else:
                    response = self.post(options[profile_id], revision)
                self.assertEqual(200, response.status_code)
                self.assertIn("no-store", response.headers["Cache-Control"])
                result = BeautifulSoup(response.data, "html.parser")
                self.assertIn(usage, result.select_one("[data-result-source]").get_text())
                self.assertIn(profile_id[-8:], result.select_one("[data-result-source]").get_text())
                self.assertEqual("suggested", result.select_one("[data-archive-match-state]")["data-archive-match-state"])
                self.assertIn(ORDER, result.select_one("[data-archive-match-state]").get_text())
                self.assertNotIn("private-address", result.get_text())
                self.assertNotIn("Confidential line", result.get_text())
                replay = self.post(options[profile_id], revision)
                self.assertEqual(200, replay.status_code)
        # A distinct original (credit note) can independently match the same selected order.
        second_url = BASE + second["document_id"]
        _, own_options, second_revision = self.form(second_url)
        credit = self.post(own_options[self.private], second_revision, url=second_url)
        credit_status = BeautifulSoup(credit.data, "html.parser").select_one("[data-archive-match-state]")
        self.assertEqual("suggested", credit_status["data-archive-match-state"])
        self.assertIn("Credit note", credit_status.get_text())
        blank_url = BASE + blank["document_id"]
        _, own_options, blank_revision = self.form(blank_url)
        unverified = self.post(own_options[self.private], blank_revision, url=blank_url)
        self.assertEqual("unverified", BeautifulSoup(unverified.data, "html.parser").select_one(
            "[data-archive-match-state]")["data-archive-match-state"])
        # Even identical bytes at another explicit document ID require its own selection.
        duplicate_url = BASE + duplicate["document_id"]
        self.assert_private_denial(self.post(own_options[self.private], revision, url=duplicate_url), 409)
        different = self.post(options[self.business], revision, content=orders_csv(OTHER))
        self.assertEqual("unverified", BeautifulSoup(different.data, "html.parser").select_one(
            "[data-archive-match-state]")["data-archive-match-state"])
        self.assertNotIn(ORDER.encode(), different.data)
        self.assertEqual(before_documents, {r["document_id"]: r["sha256"] for r in self.store.list_documents()})
        self.assertEqual(before_files, {p.relative_to(self.root): hashlib.sha256(p.read_bytes()).hexdigest()
                                       for p in self.root.rglob("*.pdf")})
        self.assertEqual([], finance.accounts("archive-user"))
        with finance._db() as connection:
            self.assertEqual(snapshot, list(connection.iterdump()))
        self.assertEqual([], self.store.get_document(self.doc["document_id"]).get("relationships", []))

    def test_missing_source_foreign_source_stale_version_and_request_cap(self):
        _, options, revision = self.form()
        with patch("app.finance_amazon_archive_web._pdf_text") as reader:
            self.assertEqual(403, self.post(options[self.private], revision, csrf=False).status_code)
            self.assertEqual(400, self.post("", revision).status_code)
            self.assertEqual(400, self.post(options[self.private], revision, filename="exports.zip").status_code)
            self.assert_private_denial(self.post(self.foreign + ":" + "f" * 64, revision), 404)
            self.assert_private_denial(self.post(self.paypal + ":" + "f" * 64, revision), 404)
            self.assert_private_denial(self.post(options[self.private], "0" * 64 + ":1"), 409)
            oversize = self.post(options[self.private], revision, content=b"x" * (CSV_LIMIT + 128 * 1024))
            self.addCleanup(oversize.request.environ["wsgi.input"].close)
            self.assertEqual(413, oversize.status_code)
            reader.assert_not_called()
        with app.app_context():
            con = db.get_db()
            con.execute("DELETE FROM finance_source_profile WHERE user_id=? AND provider='amazon'", (self.actor,))
            con.commit()
        self.assert_private_denial(self.post(options[self.private], revision), 404)
        no_source = self.client.get(self.url)
        self.assertIn("Keine Amazon-Quelle eingerichtet".encode(), no_source.data)
        self.assertNotIn(b'name="orders"', no_source.data)
        self.assert_private_denial(self.client.get(BASE + "unknown-id"), 404)

    def test_rejected_archived_preview_is_audited_without_form_parsing(self):
        from werkzeug.test import EnvironBuilder
        from werkzeug.wrappers import Request

        before = self.store.list_documents()
        cases = (
            ("application/x-www-form-urlencoded", None, 415),
            ("multipart/form-data; boundary=fixture", CSV_LIMIT + 64 * 1024 + 1, 413),
            ("multipart/form-data; boundary=fixture", None, 411),
        )
        for mime, length, status in cases:
            with self.subTest(mime=mime, length=length):
                builder = EnvironBuilder(path=self.url, method="POST", data=b"synthetic=fixture", content_type=mime)
                try:
                    environ = builder.get_environ()
                    if mime.startswith("multipart"):
                        if length is None:
                            del environ["CONTENT_LENGTH"]
                        else:
                            # No large allocation: test ingress rejection using a
                            # tiny ordinary synthetic body and declared length.
                            environ["CONTENT_LENGTH"] = str(length)
                    with patch.object(app.request_class, "_load_form_data",
                                      side_effect=AssertionError("rejected archived body must not be parsed")):
                        response = self.client.open(Request(environ))
                finally:
                    builder.close()
                self.assertEqual(status, response.status_code)
                with app.app_context():
                    entry = db.get_db().execute(
                        "SELECT actor_name,outcome,detail FROM security_event "
                        "WHERE json_extract(detail,'$.endpoint')=? ORDER BY id DESC LIMIT 1",
                        ("contact_audit.euer.finance.amazon_archive_preview",),
                    ).fetchone()
                self.assertIsNotNone(entry)
                self.assertEqual("archive-user", entry["actor_name"])
                self.assertEqual("failed", entry["outcome"])
                detail = json.loads(entry["detail"])
                self.assertEqual(status, detail["status"])
                self.assertEqual([], detail["form_fields"])
                self.assertEqual([], detail["file_fields"])
        self.assertEqual(before, self.store.list_documents())
        self.assertEqual(self.original, (self.root / self.doc["last_path"]).read_bytes())

    def test_document_acl_and_profile_changes_after_parse_are_rechecked(self):
        _, options, revision = self.form()
        with patch("app.finance_amazon_archive_web._pdf_text") as reader:
            denied = {**self.policy, "grants": []}
            atomic_json_write(self.policy_path, denied)
            self.assert_private_denial(self.client.get(self.url), 404)
            self.assert_private_denial(self.post(options[self.private], revision), 404)
            reader.assert_not_called()
            atomic_json_write(self.policy_path, self.policy)
            def parse_then_change(payload):
                result = parse_orders(payload)
                con = db.get_db()
                con.execute("UPDATE finance_source_profile SET usage='business' WHERE id=?", (self.private,))
                con.commit()
                return result
            with patch("app.finance_amazon_archive_web.parse_orders", side_effect=parse_then_change):
                self.assert_private_denial(self.post(options[self.private], revision), 409)
            reader.assert_not_called()
        with app.app_context():
            con = db.get_db()
            con.execute("UPDATE finance_source_profile SET usage='private' WHERE id=?", (self.private,))
            con.commit()
        replaced = self.store.replace_content(self.doc["document_id"], pdf_bytes(["Invoice", f"Order ID: {OTHER}"]),
                                              "archive-user", expected_sha256=self.doc["sha256"])
        self.assertNotEqual(self.doc["sha256"], replaced["sha256"])
        with patch("app.finance_amazon_archive_web._pdf_text") as reader:
            self.assert_private_denial(self.post(options[self.private], revision), 409)
            reader.assert_not_called()

    @unittest.skipUnless(shutil.which("pdftotext"), "local Poppler needed")
    def test_revocation_or_revision_change_during_pdf_and_after_render_never_returns_result(self):
        _, options, revision = self.form()
        for phase in ("pdf", "render", "get-render"):
            for change in ("documents", "contacts", "acl", "profile", "auth"):
                with self.subTest(phase=phase, change=change):
                    def change_current():
                        con = db.get_db()
                        if change in {"documents", "contacts"}:
                            con.execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES(?,?,0,CURRENT_TIMESTAMP)",
                                        (self.actor, change))
                        elif change == "acl":
                            atomic_json_write(self.policy_path, {**self.policy, "grants": []})
                        elif change == "profile":
                            con.execute("UPDATE finance_source_profile SET label='Changed' WHERE id=?", (self.private,))
                        else:
                            con.execute("UPDATE user SET auth_version=auth_version+1 WHERE id=?", (self.actor,))
                        con.commit()
                    def read_then_change(content):
                        result = _pdf_text(content)
                        if phase == "pdf":
                            change_current()
                        return result
                    def render_then_change(template, **context):
                        result = render_template(template, **context)
                        if phase.endswith("render"):
                            change_current()
                        return result
                    with self.client.session_transaction() as state:
                        auth_version = state["auth_version"]
                    try:
                        with patch("app.finance_amazon_archive_web._pdf_text", side_effect=read_then_change), \
                             patch("app.finance_amazon_archive_web.render_template", side_effect=render_then_change):
                            response = (self.client.get(self.url) if phase == "get-render" else
                                        self.post(options[self.private], revision))
                        self.assert_private_denial(response, 404 if change == "acl" else 409 if change == "profile" else 403)
                    finally:
                        atomic_json_write(self.policy_path, self.policy)
                        with app.app_context():
                            con = db.get_db()
                            con.execute("DELETE FROM user_permission WHERE user_id=?", (self.actor,))
                            con.execute("UPDATE user SET auth_version=? WHERE id=?", (auth_version, self.actor))
                            con.execute("UPDATE finance_source_profile SET label='Same fixture' WHERE id=?", (self.private,))
                            con.commit()
                        with self.client.session_transaction() as state:
                            state["auth_version"] = auth_version

        def replace_after_read(content):
            result = _pdf_text(content)
            self.store.replace_content(self.doc["document_id"], pdf_bytes(["Invoice", f"Order ID: {OTHER}"]),
                                       "archive-user", expected_sha256=self.doc["sha256"])
            return result
        with patch("app.finance_amazon_archive_web._pdf_text", side_effect=replace_after_read):
            self.assert_private_denial(self.post(options[self.private], revision), 409)

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_AMAZON_ARCHIVE_BROWSER") == "1",
                         "prepared Chromium runner required")
    def test_existing_archive_keyboard_source_and_neutral_stale_selection_de_en(self):
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        self.assertIsNotNone(shutil.which("pdftotext"), "required archive PDF text engine missing")
        finance = FinanceStore(self.root)
        with finance._db() as connection:
            finance_before = list(connection.iterdump())
        documents_before = {row["document_id"]: row["sha256"] for row in self.store.list_documents()}
        files_before = {p.relative_to(self.root): hashlib.sha256(p.read_bytes()).hexdigest()
                        for p in self.root.rglob("*.pdf")}
        detail = f"/documents/{self.doc['document_id']}"
        cookie_name = app.config.get("SESSION_COOKIE_NAME", "session")
        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            origin = f"http://127.0.0.1:{server.server_port}"
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(executable_path=os.environ.get("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH") or None)
                    try:
                        for lang, width, usage, profile_id, entry, heading, source_label, file_label, submit, back, readonly in (
                            ("de", 390, "Privat", self.private, "Mit Amazon-Bestellungen abgleichen",
                             "Archiviertes PDF mit Amazon-Bestellungen abgleichen", "Eigene Amazon-Quelle wählen",
                             "Bestell-CSV oder Physical-Orders-JSON (bis 4 MiB)", "Original abgleichen", "Zurück zum Dokument",
                             "Ein Vorschlag ist keine Kontozuordnung. Das Original bleibt unverändert."),
                            ("en", 1280, "Business", self.business, "Compare with Amazon orders",
                             "Compare archived PDF with Amazon orders", "Choose your Amazon source",
                             "Order CSV or Physical Orders JSON (up to 4 MiB)", "Compare original", "Back to document",
                             "A proposal is not an account assignment. The original remains unchanged."),
                        ):
                            with self.client.session_transaction() as state:
                                state["simpleoffice_language"] = lang
                            cookie = self.client.get_cookie(cookie_name)
                            with browser.new_context(viewport={"width": width, "height": 844}) as ctx:
                                ctx.add_cookies([{"name": cookie_name, "value": cookie.value, "url": origin}])
                                page = ctx.new_page()
                                self.assertEqual(200, page.goto(origin + detail).status)
                                link = page.get_by_role("link", name=entry, exact=True)
                                expect(link).to_be_visible()
                                expect(link).to_have_attribute("href", self.url)
                                link.focus(); expect(link).to_be_focused()
                                with page.expect_navigation(wait_until="domcontentloaded") as opened:
                                    page.keyboard.press("Enter")
                                self.assertEqual(200, opened.value.status)
                                expect(page).to_have_url(origin + self.url)
                                expect(page.get_by_role("heading", name=heading, exact=True)).to_be_visible()
                                expect(page.locator("[data-archive-name]")).to_have_text("synthetic-archive.pdf")
                                expect(page.get_by_text(self.doc["sha256"], exact=True)).to_be_visible()
                                form = page.locator('form[enctype="multipart/form-data"]')
                                expect(form).to_have_attribute("action", self.url)
                                revision = form.locator('input[name="source_revision"]').input_value()
                                self.assertTrue(revision.startswith(f'{self.doc["document_id"]}:{self.doc["sha256"]}:'))
                                source = form.locator("select#archive-amazon-source")
                                expect(form.locator('label[for="archive-amazon-source"]')).to_contain_text(source_label)
                                expect(source).to_be_visible(); expect(source).to_have_value("")
                                expect(source.locator("option")).to_have_count(3)
                                for identifier in (self.private, self.business):
                                    expect(source.locator(f'option[value^="{identifier}:"]')).to_have_count(1)
                                for identifier in (self.foreign, self.paypal):
                                    expect(source.locator(f'option[value^="{identifier}:"]')).to_have_count(0)
                                option = source.locator(f'option[value^="{profile_id}:"]')
                                token = option.get_attribute("value")
                                index = option.evaluate("el => el.index")
                                self.assertIn(index, (1, 2))
                                source.focus(); expect(source).to_be_focused()
                                page.keyboard.press("Home")
                                for _ in range(index):
                                    page.keyboard.press("ArrowDown")
                                expect(source).to_have_value(token)
                                expect(source.locator("option:checked")).to_contain_text(usage)
                                upload = form.locator('input#archive-amazon-orders[type=file]')
                                expect(form.locator('label[for="archive-amazon-orders"]')).to_contain_text(file_label)
                                self._tab_archive_source_to_upload(page, source, upload)
                                data = orders_csv() if lang == "de" else json.dumps([
                                    {"marketplace": "DE", "orderDate": "2026-12-01", "eventDate": "2026-12-02", "orderId": ORDER}
                                ]).encode()
                                filename = "orders.csv" if lang == "de" else "PhysicalOrders.json"
                                response = self._browser_submit_archive(page, origin, upload, submit, data, filename)
                                self.assertEqual(200, response.status)
                                self.assertIn("no-store", response.headers["cache-control"])
                                self.assertEqual("no-referrer", response.headers["referrer-policy"])
                                expect(form).to_have_attribute("action", self.url)
                                expect(source).to_have_value(token)
                                result = page.locator("[data-result-source]")
                                expect(result).to_be_visible(); expect(result).to_contain_text(usage)
                                expect(result.locator("code")).to_have_text(profile_id[-8:])
                                match = page.locator('[data-archive-match-state="suggested"]')
                                expect(match).to_be_visible(); expect(match).to_contain_text(ORDER)
                                expect(page.get_by_text(readonly, exact=True)).to_be_visible()
                                expect(page.get_by_text(self.doc["sha256"], exact=True)).to_be_visible()
                                expect(page.locator("main")).not_to_contain_text("private-address")
                                expect(page.locator("main")).not_to_contain_text("Confidential line")
                                if lang == "de":
                                    return_link = page.get_by_role("link", name=back, exact=True)
                                    return_link.focus(); expect(return_link).to_be_focused()
                                    with page.expect_navigation(wait_until="domcontentloaded") as returned:
                                        page.keyboard.press("Enter")
                                    self.assertEqual(200, returned.value.status)
                                    expect(page).to_have_url(origin + detail)
                                else:
                                    try:
                                        with app.app_context():
                                            con = db.get_db()
                                            con.execute("UPDATE finance_source_profile SET label='Changed fixture' WHERE id=?", (profile_id,))
                                            con.commit()
                                        source.focus(); expect(source).to_be_focused()
                                        self._tab_archive_source_to_upload(page, source, upload)
                                        denied = self._browser_submit_archive(page, origin, upload, submit, data, filename)
                                        self.assertEqual(409, denied.status)
                                        self.assertIn("no-store", denied.headers["cache-control"])
                                        self.assertEqual("no-referrer", denied.headers["referrer-policy"])
                                        expect(page.locator("body")).to_contain_text("Source or document changed. Open the document again.")
                                        for value in ("synthetic-archive.pdf", self.doc["sha256"], ORDER, "Same fixture", "Changed fixture"):
                                            expect(page.locator("body")).not_to_contain_text(value)
                                        expect(page.locator("[data-archive-match-state], [data-result-source]")).to_have_count(0)
                                    finally:
                                        with app.app_context():
                                            con = db.get_db()
                                            con.execute("UPDATE finance_source_profile SET label='Same fixture' WHERE id=?", (profile_id,))
                                            con.commit()
                    finally:
                        browser.close()
            finally:
                server.shutdown(); worker.join(timeout=5)
        self.assertEqual(documents_before, {row["document_id"]: row["sha256"] for row in self.store.list_documents()})
        self.assertEqual(files_before, {p.relative_to(self.root): hashlib.sha256(p.read_bytes()).hexdigest()
                                       for p in self.root.rglob("*.pdf")})
        self.assertEqual(self.original, (self.root / self.doc["last_path"]).read_bytes())
        self.assertEqual([], self.store.get_document(self.doc["document_id"]).get("relationships", []))
        self.assertEqual([], finance.accounts("archive-user"))
        with finance._db() as connection:
            self.assertEqual(finance_before, list(connection.iterdump()))

    def _tab_archive_source_to_upload(self, page, source, upload):
        from playwright.sync_api import expect

        expect(source).to_be_focused()
        # The global UI adds a genuine keyboard stop inside the label, before
        # its native file input. Verify both stops and the accessible association.
        expect(upload).to_have_attribute("data-so-help-ready", "1")
        help_control = page.locator(
            'label[for="archive-amazon-orders"] .so-field-help[role="button"][tabindex="0"]'
        )
        expect(help_control).to_be_visible()
        help_id = help_control.get_attribute("id")
        self.assertTrue(help_id)
        self.assertIn(help_id, (upload.get_attribute("aria-describedby") or "").split())
        page.keyboard.press("Tab"); expect(help_control).to_be_focused()
        page.keyboard.press("Tab"); expect(upload).to_be_focused()

    def _browser_submit_archive(self, page, origin, upload, submit, data, filename):
        from playwright.sync_api import expect

        mime = "text/csv" if filename.endswith(".csv") else "application/json"
        expect(upload).to_be_focused()
        upload.set_input_files({"name": filename, "mimeType": mime, "buffer": data})
        expect(upload).to_be_focused()
        button = page.get_by_role("button", name=submit, exact=True)
        page.keyboard.press("Tab"); expect(button).to_be_focused()
        with page.expect_navigation(wait_until="domcontentloaded") as submitted:
            page.keyboard.press("Enter")
        response = submitted.value
        self.assertEqual(("POST", origin + self.url), (response.request.method, response.url))
        return response
