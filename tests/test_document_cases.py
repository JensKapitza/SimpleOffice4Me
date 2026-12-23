"""Private document grouping and dynamic tag views using synthetic originals."""
from __future__ import annotations

import hashlib
import io
import os
import re
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import PropertyMock, patch
from zipfile import ZipFile

from app import app
from app.db import ensure_auth_database, get_db
from app.document_case_archive import _member_names
from app.document_cases import DocumentCases, tag_cloud
from app.document_store import DocumentStore
from app.simpleoffice_file import safe_filename
from tests.http_api_fixture import PublicHttpTestCase

URL = "/documents/case-files"


class DocumentCasesTests(unittest.TestCase):
    def test_many_to_many_is_idempotent_and_removes_only_one_link(self):
        with tempfile.TemporaryDirectory() as root:
            views = DocumentCases(root, "first")
            one = views.create("Projekt")
            two = views.create("Belege")
            visible = {"doc-a", "doc-b"}.__contains__
            self.assertEqual(2, views.add(one, ["doc-a", "doc-b"], visible))
            self.assertEqual(0, views.add(one, ["doc-a", "doc-a"], visible))
            self.assertEqual(1, views.add(two, ["doc-a"], visible))
            with self.assertRaises(PermissionError):
                views.add(two, ["doc-b", "invisible"], visible)
            self.assertEqual(["doc-a"], views.get(two)["members"])
            views.remove(one, "doc-a", visible)
            self.assertEqual(["doc-b"], DocumentCases(root, "first").get(one)["members"])
            self.assertEqual(["doc-a"], views.get(two)["members"])
            with self.assertRaises(KeyError):
                DocumentCases(root, "other").get(one)

    def test_zip_names_keep_original_spelling_without_paths_or_collisions(self):
        names = list(_member_names([
            {"last_path": "private-folder/Rechnung.pdf"},
            {"last_path": "other-folder/rechnung.PDF"},
            {"last_path": "another-folder/rechnung (2).PDF"},
            {"last_path": "fourth-folder/rechnung.PDF"},
        ]))
        self.assertEqual(["Rechnung.pdf", "rechnung (3).PDF", "rechnung (2).PDF", "rechnung (4).PDF"], names)

    def test_zip_collisions_are_normalized_and_shorten_only_duplicate_multibyte_names(self):
        def names(*values):
            return list(_member_names([{"last_path": value} for value in values]))

        self.assertEqual(
            ["Café.txt", "CAFÉ (3).TXT", "café (2).txt", "_CON.pdf", "_con (2).PDF"],
            names("private/Cafe\u0301.txt", "CAFÉ.TXT", "café (2).txt", "folder/CON.pdf", "_con.PDF"),
        )
        self.assertEqual(["Beleg", "beleg (2)"], names("Beleg", "beleg"))
        long_name = "ü" * 125 + ".PDF"
        first, second = names(long_name, long_name)
        self.assertEqual(long_name, first)
        self.assertEqual("ü" * 123 + " (2).PDF", second)
        wide_extension = "x." + "a" * 253
        first, second = names(wide_extension, wide_extension)
        self.assertEqual(wide_extension, first)
        self.assertTrue(second.startswith("x.a"))
        self.assertTrue(second.endswith(" (2)"))
        self.assertEqual(255, len(second.encode("utf-8")))
        self.assertEqual(second, safe_filename(second))

    def test_zip_member_numbering_respects_future_originals_up_to_the_case_limit(self):
        from app.document_cases import MAX_MEMBERS

        existing = [f"Beleg ({index}).pdf" for index in range(2, MAX_MEMBERS)]
        paths = ["Beleg.pdf", "beleg.PDF", *existing]
        names = list(_member_names([{"last_path": path} for path in paths]))
        self.assertEqual(["Beleg.pdf", f"beleg ({MAX_MEMBERS}).PDF", *existing], names)
        self.assertEqual(MAX_MEMBERS, len({name.casefold() for name in names}))

    def test_cloud_counts_each_case_insensitive_tag_once_per_document(self):
        self.assertEqual(
            [("Buch", 2, "buch"), ("Konto", 1, "konto")],
            tag_cloud([{"tags": ["Buch", "buch", "Konto"]}, {"tags": ["buch"]}, {"tags": None}]),
        )


class DocumentCasesHttpTests(PublicHttpTestCase):
    def _owner_key(self):
        with app.app_context():
            row = get_db().execute("SELECT id FROM user WHERE username = ?", ("owner",)).fetchone()
            namespace = get_db().execute("SELECT namespace FROM document_case_identity WHERE id=1").fetchone()
            return f"{namespace['namespace']}:user:{row['id']}"

    def _create(self, title):
        r = self.client.post(URL, data={"title": title}, headers=self._csrf_headers(self.client, URL))
        self.assertEqual(303, r.status_code)
        self.assertRegex(r.location, r"/documents/case-files/[0-9a-f]{32}$")
        return r.location

    def _assign(self, url, selected, action="add"):
        return self.client.post(url + "/documents", data={"document_ids": selected, "action": action},
                                headers=self._csrf_headers(self.client, url))

    def _documents(self):
        store = DocumentStore(app.config["DOCUMENT_ROOT"])
        first = store.import_upload(io.BytesIO(b"first original"), "rechnung-a.txt", "owner")
        second = store.import_upload(io.BytesIO(b"second original"), "beleg-b.txt", "owner")
        store.set_tags(first["document_id"], ["Projekt", "Finanzen"], "owner")
        store.set_tags(second["document_id"], ["Finanzen"], "owner")
        return store, first, second

    def _upload_to_case(self, client, case, payload, filename="original-capture.txt"):
        return client.post(
            case + "/upload", data={"files": (io.BytesIO(payload), filename)},
            headers=self._csrf_headers(client, URL),
        )

    def test_case_upload_keeps_canonical_original_and_same_id_can_be_added_again(self):
        store = DocumentStore(app.config["DOCUMENT_ROOT"])
        case = self._create("Upload-Demoakte")
        self.assertIn(b'name="files"', self.client.get(case).data)
        payload = b"synthetic case upload"
        result = self._upload_to_case(self.client, case, payload)
        self.assertEqual((303, case), (result.status_code, result.location))
        [document] = store.list_documents()
        self.assertTrue(document["last_path"].startswith("inbox/"))
        self.assertEqual(hashlib.sha256(payload).hexdigest(), document["sha256"])
        self.assertEqual(payload, (store.root / document["last_path"]).read_bytes())
        case_id = case.rsplit("/", 1)[-1]
        cases = DocumentCases(store.root, self._owner_key())
        saved_id = document["document_id"]
        self.assertEqual([saved_id], cases.get(case_id)["members"])
        self.assertEqual(303, self._assign(case, [saved_id]).status_code)
        self.assertEqual([saved_id], cases.get(case_id)["members"])
        self.assertEqual([saved_id], [item["document_id"] for item in store.list_documents()])

    def test_case_upload_refuses_foreign_case_without_importing(self):
        case = self._create("Eigene Testakte")
        self._register(self.client, "other")
        other = app.test_client()
        self._login(other, "other")
        self.assertEqual(404, self._upload_to_case(other, case, b"not imported").status_code)
        self.assertEqual([], DocumentStore(app.config["DOCUMENT_ROOT"]).list_documents())

    def test_case_upload_keeps_original_when_only_link_fails(self):
        from flask import url_for

        store = DocumentStore(app.config["DOCUMENT_ROOT"])
        case = self._create("Import ohne Verknüpfung")
        with self.client.session_transaction() as session:
            session["simpleoffice_language"] = "de"
        payload = b"recoverable original"
        with patch.object(DocumentCases, "add", autospec=True, side_effect=OSError):
            result = self._upload_to_case(self.client, case, payload)
        with app.test_request_context():
            self.assertEqual(url_for("documents.index"), result.location)
        self.assertEqual(303, result.status_code)
        [document] = store.list_documents()
        self.assertEqual(payload, (store.root / document["last_path"]).read_bytes())
        view = self.client.get(result.location).get_data(as_text=True)
        self.assertIn("Bitte nicht erneut hochladen.", view)
        cases = DocumentCases(store.root, self._owner_key())
        case_id = case.rsplit("/", 1)[-1]
        self.assertEqual([], cases.get(case_id)["members"])
        saved_id = document["document_id"]
        self.assertEqual(303, self._assign(case, [saved_id]).status_code)
        self.assertEqual(303, self._assign(case, [saved_id]).status_code)
        self.assertEqual([saved_id], cases.get(case_id)["members"])
        self.assertEqual(1, len(store.list_documents()))

    def test_multiple_cases_keep_original_and_dynamic_tags_separate(self):
        store, first, second = self._documents()
        first_id, second_id = first["document_id"], second["document_id"]
        one, two = self._create("Projektakte"), self._create("Rechnungsakte")
        self.assertEqual(303, self._assign(one, [first_id, second_id]).status_code)
        self.assertEqual(303, self._assign(two, [first_id]).status_code)
        self.assertEqual(400, self._assign(two, []).status_code)
        self.assertEqual(303, self._assign(one, [first_id], action="remove").status_code)
        self.assertEqual([second_id], DocumentCases(store.root, self._owner_key()).get(one.rsplit("/", 1)[-1])["members"])
        self.assertEqual([first_id], DocumentCases(store.root, self._owner_key()).get(two.rsplit("/", 1)[-1])["members"])
        original = store.get_document(first_id)
        self.assertEqual((first["last_path"], first["sha256"]), (original["last_path"], original["sha256"]))
        self.assertEqual(b"first original", (Path(store.root) / original["last_path"]).read_bytes())
        tags = self.client.get(URL, query_string={"tag": "projekt"})
        self.assertEqual("private, no-store", tags.headers["Cache-Control"])
        self.assertIn("rechnung-a.txt", tags.get_data(as_text=True))
        self.assertNotIn("beleg-b.txt", tags.get_data(as_text=True))
        store.set_tags(first_id, [], "owner")
        self.assertIn("rechnung-a.txt", self.client.get(two).get_data(as_text=True))
        self.assertNotIn("rechnung-a.txt", self.client.get(URL, query_string={"tag": "projekt"}).get_data(as_text=True))

    def test_tag_cloud_scope_notice_does_not_depend_on_global_index_size(self):
        _, first, _ = self._documents()
        for language, scope in (
            ("de", "Die Tag-Wolke zeigt eine Auswahl neuerer Dokumente."),
            ("en", "The tag cloud shows a selection of recent documents."),
        ):
            with self.client.session_transaction() as session:
                session["simpleoffice_language"] = language
            for has_next in (True, False):
                with self.subTest(language=language, has_next=has_next), patch.object(
                    DocumentStore, "document_page",
                    return_value={"documents": [{"document_id": first["document_id"]}], "has_next": has_next},
                ):
                    response = self.client.get(URL)
                    self.assertEqual(200, response.status_code)
                    self.assertIn(scope, response.get_data(as_text=True))

    def test_case_stays_with_same_account_after_username_change(self):
        case = self._create("Kontoeigene Akte")
        with app.app_context():
            db = get_db()
            db.execute("UPDATE user SET username = ? WHERE username = ?", ("renamed-owner", "owner"))
            db.commit()
        self._login(self.client, "renamed-owner")
        response = self.client.get(case)
        self.assertEqual(200, response.status_code)
        self.assertIn("Kontoeigene Akte", response.get_data(as_text=True))

    def test_document_only_restore_does_not_assign_cases_to_a_new_auth_database(self):
        case = self._create("Kontoeigene Testakte")
        prior_key = self._owner_key()
        replacement = str(Path(app.config["DATABASE"]).with_name("separate-auth.sqlite3"))
        with patch.dict(app.config, {"DATABASE": replacement}):
            with app.app_context():
                ensure_auth_database()
            new_installation = app.test_client()
            self._register(new_installation, "owner")
            self._login(new_installation, "owner")
            current_key = self._owner_key()
            self.assertEqual(prior_key.rsplit(":", 1)[-1], current_key.rsplit(":", 1)[-1])
            self.assertNotEqual(prior_key, current_key)
            self.assertEqual(404, new_installation.get(case).status_code)
            self.assertNotIn("Kontoeigene Testakte", new_installation.get(URL).get_data(as_text=True))
        self.assertIn("Kontoeigene Testakte", self.client.get(case).get_data(as_text=True))

    def test_form_envelope_is_rejected_without_parsing_by_csrf_or_audit(self):
        for url in (URL, URL + "/" + "a" * 32 + "/documents"):
            with (
                self.subTest(url=url),
                patch.object(app.request_class, "form", new_callable=PropertyMock) as form,
                patch.object(app.request_class, "files", new_callable=PropertyMock) as files,
            ):
                response = self.client.post(url, content_type="multipart/form-data", data=b"")
                self.assertEqual(400, response.status_code)
                form.assert_not_called()
                files.assert_not_called()

    def test_case_download_contains_only_its_readable_originals(self):
        store, first, second = self._documents()
        case = self._create("Projektakte")
        self.assertEqual(303, self._assign(case, [first["document_id"], second["document_id"]]).status_code)
        url = case + "/archive"
        self.assertEqual(403, self.client.post(url, data={"download": "1"}).status_code)
        response = self.client.post(url, data={"download": "1"}, headers=self._csrf_headers(self.client, case))
        self.assertEqual(200, response.status_code)
        self.assertIn("Projektakte.zip", response.headers["Content-Disposition"])
        self.assertEqual("private, no-store", response.headers["Cache-Control"])
        with ZipFile(io.BytesIO(response.data)) as archive:
            self.assertEqual(["rechnung-a.txt", "beleg-b.txt"], archive.namelist())
            self.assertEqual(b"first original", archive.read("rechnung-a.txt"))
            self.assertEqual(b"second original", archive.read("beleg-b.txt"))
        response.close()
        # Only the existing administrator can create a second active account.
        self._register(self.client, "archive-other")
        store.update_metadata(first["document_id"], attributes={"chat_attachment": {
            "visibility": "chat", "allowed_local_users": ["other"],
        }}, author="owner")
        with app.app_context():
            db = get_db()
            db.execute("UPDATE user SET is_admin = 0 WHERE username = ?", ("owner",))
            db.commit()
        response = self.client.post(url, data={"download": "1"}, headers=self._csrf_headers(self.client, case))
        self.assertEqual(200, response.status_code)
        with ZipFile(io.BytesIO(response.data)) as archive:
            self.assertEqual(["beleg-b.txt"], archive.namelist())
        response.close()
        stranger = app.test_client()
        self._login(stranger, "archive-other")
        self.assertEqual(404, stranger.post(url, data={"download": "1"}, headers=self._csrf_headers(stranger, URL)).status_code)

    def test_archive_errors_link_only_back_to_the_owned_case(self):
        _, first, _ = self._documents()
        case = self._create("Testakte")
        self.assertEqual(303, self._assign(case, [first["document_id"]]).status_code)
        url = case + "/archive"
        args = {"data": {"download": "1"}, "headers": self._csrf_headers(self.client, case)}
        self._register(self.client, "archive-other")
        stranger = app.test_client()
        self._login(stranger, "archive-other")
        stranger_args = {"data": args["data"], "headers": self._csrf_headers(stranger, URL)}
        expected_href = f'href="{case}"'
        for language, label in (("de", "Zurück zur Akte"), ("en", "Back to case")):
            with self.client.session_transaction() as session:
                session["simpleoffice_language"] = language
            for status, target in (
                (413, "app.documents_routes_cases.ZIP_INPUT_LIMIT"),
                (503, "app.documents_routes_cases.ZIP_SLOT.acquire"),
            ):
                with self.subTest(language=language, status=status), patch(target, 1 if status == 413 else lambda **_: False):
                    response = self.client.post(url, **args)
                    self.assertEqual(status, response.status_code)
                    self.assertEqual("private, no-store", response.headers["Cache-Control"])
                    self.assertEqual(1, response.get_data(as_text=True).count(f'{expected_href}>{label}</a>'))
                    self.assertEqual(200, self.client.get(case).status_code)
                    denied = stranger.post(url, **stranger_args)
                    self.assertEqual(404, denied.status_code)
                    self.assertNotIn(expected_href, denied.get_data(as_text=True))

    def test_case_archive_renames_only_colliding_zip_members_and_preserves_original_bytes(self):
        store = DocumentStore(app.config["DOCUMENT_ROOT"])
        fixtures = (
            ("Rechnung.pdf", b"first receipt"),
            ("rechnung.PDF", b"second receipt"),
            ("rechnung (2).PDF", b"already numbered receipt"),
            ("rechnung.PDF", b"fourth receipt"),
        )
        documents = [
            store.import_upload(io.BytesIO(payload), name, "owner", archive=True)
            for name, payload in fixtures
        ]
        before = [doc["last_path"] for doc in documents]
        self.assertEqual(len(fixtures), len(set(before)))
        case = self._create("Kollisionsprüfung")
        self.assertEqual(303, self._assign(case, [doc["document_id"] for doc in documents]).status_code)
        url = case + "/archive"
        args = {"data": {"download": "1"}, "headers": self._csrf_headers(self.client, case)}
        expected = ["Rechnung.pdf", "rechnung (3).PDF", "rechnung (2).PDF", "rechnung (4).PDF"]
        for _ in range(2):
            with self.client.post(url, **args) as response:
                self.assertEqual(200, response.status_code)
                self.assertEqual("private, no-store", response.headers["Cache-Control"])
                with ZipFile(io.BytesIO(response.data)) as archive:
                    self.assertEqual(expected, archive.namelist())
                    self.assertIsNone(archive.testzip())
                    for member, (_, payload) in zip(expected, fixtures, strict=True):
                        self.assertEqual(payload, archive.read(member))
        for doc, original_path, (_, payload) in zip(documents, before, fixtures, strict=True):
            self.assertEqual(original_path, store.get_document(doc["document_id"])["last_path"])
            self.assertEqual(payload, (store.root / original_path).read_bytes())

    def test_hidden_documents_and_other_users_never_gain_access(self):
        store, first, second = self._documents()
        first_id = first["document_id"]
        case = self._create("Privater Vorgang")
        self.assertEqual(303, self._assign(case, [first_id]).status_code)
        stranger = app.test_client()
        self.assertEqual(302, stranger.get(URL).status_code)
        self._register(self.client, "other")
        self._login(stranger, "other")
        self.assertEqual(404, stranger.get(case).status_code)
        self.assertNotIn("Privater Vorgang", stranger.get(URL).get_data(as_text=True))
        self.assertEqual(403, self.client.post(case + "/documents", data={"action": "remove", "document_ids": first_id}).status_code)
        store.set_tags(first_id, ["NurPrivat"], "owner")
        store.update_metadata(first_id, attributes={"chat_attachment": {
            "visibility": "chat", "allowed_local_users": ["other"],
        }}, author="owner")
        with app.app_context():
            db = get_db()
            db.execute("UPDATE user SET is_admin = 0 WHERE username = ?", ("owner",))
            db.commit()
        self.assertEqual(404, self._assign(case, [second["document_id"], first_id]).status_code)
        response = self.client.get(case)
        self.assertEqual(200, response.status_code)
        html = response.get_data(as_text=True)
        self.assertNotIn("rechnung-a.txt", html)
        self.assertNotIn("NurPrivat", html)
        self.assertNotIn(first_id, html)
        self.assertEqual([first_id], DocumentCases(store.root, self._owner_key()).get(case.rsplit("/", 1)[-1])["members"])
        self.assertEqual(404, self.client.get(URL, query_string={"document": first_id}).status_code)

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_DOCUMENT_CASES_BROWSER") == "1",
                         "run on the prepared Chromium runner")
    def test_mobile_and_desktop_keyboard_create_and_link_document(self):
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        self._documents()
        cookie_name = app.config.get("SESSION_COOKIE_NAME", "session")
        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            origin = f"http://127.0.0.1:{server.server_port}"
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as pw:
                    browser = pw.chromium.launch()
                    for width, language in ((390, "de"), (1280, "en")):
                        with self.subTest(width=width, language=language):
                            with self.client.session_transaction() as session:
                                session["simpleoffice_language"] = language
                            cookie = self.client.get_cookie(cookie_name)
                            context = browser.new_context(viewport={"width": width, "height": 900})
                            try:
                                context.add_cookies([{"name": cookie_name, "value": cookie.value, "url": origin}])
                                page = context.new_page()
                                page.goto(origin + URL, wait_until="domcontentloaded")
                                name = page.locator("#case-title")
                                name.fill("Testakte " + language)
                                name.press("Tab")
                                page.keyboard.press("Enter")
                                expect(page.locator("#case-file-heading")).to_have_text("Testakte " + language)
                                tag = page.locator("[data-case-tag]").filter(has_text="Projekt")
                                tag.press("Enter")
                                document = page.locator("[data-case-candidate] input")
                                expect(document).to_have_count(1)
                                document.press("Space")
                                document.press("Tab")
                                # The layout inserts a keyboard-reachable help button after each checkbox.
                                page.keyboard.press("Tab")
                                expect(page.get_by_role("button", name=(
                                    "Ausgewählte Dokumente verknüpfen" if language == "de"
                                    else "Link selected documents"
                                ))).to_be_focused()
                                page.keyboard.press("Enter")
                                expect(page.locator("[data-case-member]")).to_contain_text("rechnung-a.txt")
                                download_button = page.get_by_role("button", name=(
                                    "Akte als ZIP herunterladen" if language == "de" else "Download case as ZIP"
                                ))
                                with page.expect_download() as downloaded:
                                    download_button.press("Enter")
                                download = downloaded.value
                                self.assertEqual(f"Testakte {language}.zip", download.suggested_filename)
                                with ZipFile(download.path()) as archive:
                                    self.assertEqual(["rechnung-a.txt"], archive.namelist())
                                    self.assertEqual(b"first original", archive.read("rechnung-a.txt"))
                                self._verify_keyboard_upload_shared_between_cases(
                                    page, expect, language, download_button,
                                )
                                self.assertLessEqual(page.locator("body").evaluate("(body) => body.scrollWidth"),
                                                     width + 2)
                            finally:
                                context.close()
                    browser.close()
            finally:
                server.shutdown()
                thread.join(timeout=5)


    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_DOCUMENT_CASES_BROWSER") == "1",
                         "run on the prepared Chromium runner")
    def test_archive_error_keyboard_returns_to_same_case_without_retry(self):
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        _, first, _ = self._documents()
        case = self._create("Archiv-Testakte")
        self.assertEqual(303, self._assign(case, [first["document_id"]]).status_code)
        cookie_name = app.config.get("SESSION_COOKIE_NAME", "session")
        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            origin = f"http://127.0.0.1:{server.server_port}"
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as pw:
                    browser = pw.chromium.launch()
                    for width, language in ((390, "de"), (1280, "en")):
                        with self.client.session_transaction() as session:
                            session["simpleoffice_language"] = language
                        cookie = self.client.get_cookie(cookie_name)
                        context = browser.new_context(viewport={"width": width, "height": 900})
                        try:
                            context.add_cookies([{"name": cookie_name, "value": cookie.value,
                                                  "url": origin}])
                            page = context.new_page()
                            submitted = []
                            page.on("request", lambda req: submitted.append(req.url)
                                    if req.method == "POST" and req.url == origin + case + "/archive"
                                    else None)
                            for status, target, replacement in (
                                (413, "app.documents_routes_cases.ZIP_INPUT_LIMIT", 1),
                                (503, "app.documents_routes_cases.ZIP_SLOT.acquire", lambda **_: False),
                            ):
                                with self.subTest(width=width, language=language, status=status):
                                    page.goto(origin + case, wait_until="domcontentloaded")
                                    before = len(submitted)
                                    button = page.get_by_role("button", name=(
                                        "Akte als ZIP herunterladen" if language == "de"
                                        else "Download case as ZIP"
                                    ), exact=True)
                                    with patch(target, replacement):
                                        with page.expect_response(
                                            lambda response: response.url == origin + case + "/archive"
                                            and response.request.method == "POST",
                                        ) as error:
                                            button.press("Enter")
                                        self.assertEqual(status, error.value.status)
                                        self.assertEqual("private, no-store",
                                                         error.value.headers["cache-control"])
                                        back = page.get_by_role("link", name=(
                                            "Zurück zur Akte" if language == "de" else "Back to case"
                                        ), exact=True)
                                        expect(back).to_have_attribute("href", case)
                                        # Navigate by actual sequential focus, not a programmatic click.
                                        for _ in range(120):
                                            page.keyboard.press("Tab")
                                            if back.evaluate("(element) => document.activeElement === element"):
                                                break
                                        expect(back).to_be_focused()
                                        with page.expect_response(
                                            lambda response: response.url == origin + case
                                            and response.request.method == "GET",
                                        ) as returned:
                                            page.keyboard.press("Enter")
                                        self.assertEqual(200, returned.value.status)
                                        expect(page).to_have_url(origin + case)
                                        expect(page.locator("#case-file-heading")).to_have_text("Archiv-Testakte")
                                        expect(page.locator("[data-case-member]")).to_contain_text("rechnung-a.txt")
                                        self.assertEqual(before + 1, len(submitted))
                        finally:
                            context.close()
                    browser.close()
            finally:
                server.shutdown()
                thread.join(timeout=5)

    def _verify_keyboard_upload_shared_between_cases(self, page, expect, language, download_button):
        """Upload once through the actual case form and export that same original twice."""
        de = language == "de"
        filename = f"synthetic-case-upload-{language}.txt"
        payload = f"one synthetic case original: {language}\n".encode()
        store = DocumentStore(app.config["DOCUMENT_ROOT"])
        before = {item["document_id"] for item in store.list_documents()}

        file_input = page.locator("#case-new-file")
        expect(file_input).to_have_attribute("type", "file")
        expect(file_input).to_have_accessible_name("Datei zum Importieren" if de else "File to import")
        file_input.focus()
        expect(file_input).to_be_focused()
        with page.expect_file_chooser() as picker:
            page.keyboard.press("Enter")
        picker.value.set_files({"name": filename, "mimeType": "text/plain", "buffer": payload})
        submit = page.get_by_role("button", name=(
            "Datei in diese Akte hochladen" if de else "Upload file to this case"
        ), exact=True)
        file_input.focus()
        # Field help may add one focus stop, without changing the order of the form controls.
        for _ in range(3):
            page.keyboard.press("Tab")
            if submit.evaluate("(element) => document.activeElement === element"):
                break
        expect(submit).to_be_focused()
        page.keyboard.press("Enter")

        first = page.locator("[data-case-member]").filter(has_text=filename)
        expect(first).to_have_count(1)
        expect(first.get_by_role("link", name=re.compile(re.escape(filename)))).to_be_visible()
        saved_id = first.locator('input[name="document_ids"]').input_value()
        self.assertTrue(saved_id)
        self.assertNotIn(saved_id, before)
        self.assertEqual(hashlib.sha256(payload).hexdigest(), store.get_document(saved_id)["sha256"])
        with page.expect_download() as downloaded:
            download_button.press("Enter")
        self.assertEqual(f"Testakte {language}.zip", downloaded.value.suggested_filename)
        with ZipFile(downloaded.value.path()) as archive:
            self.assertCountEqual(["rechnung-a.txt", filename], archive.namelist())
            self.assertEqual(payload, archive.read(filename))
            self.assertEqual(b"first original", archive.read("rechnung-a.txt"))

        second_title = f"Zweite Testakte {language}"
        name = page.locator("#case-title")
        name.fill(second_title)
        name.press("Tab")
        page.keyboard.press("Enter")
        expect(page.locator("#case-file-heading")).to_have_text(second_title)
        find = page.locator("#case-filter")
        find.fill(filename)
        find.press("Enter")
        row = page.locator("[data-case-candidate]")
        expect(row).to_have_count(1)
        expect(row).to_contain_text(filename)
        checkbox = row.get_by_role("checkbox")
        expect(checkbox).to_have_value(saved_id)
        checkbox.press("Space")
        expect(checkbox).to_be_checked()
        checkbox.press("Tab")
        # Same field help tab stop as the existing case-link keyboard test.
        page.keyboard.press("Tab")
        link = page.get_by_role("button", name=(
            "Ausgewählte Dokumente verknüpfen" if de else "Link selected documents"
        ), exact=True)
        expect(link).to_be_focused()
        page.keyboard.press("Enter")
        second = page.locator("[data-case-member]")
        expect(second).to_have_count(1)
        expect(second).to_contain_text(filename)
        self.assertEqual(saved_id, second.locator('input[name="document_ids"]').input_value())
        with page.expect_download() as downloaded:
            download_button.press("Enter")
        self.assertEqual(second_title + ".zip", downloaded.value.suggested_filename)
        with ZipFile(downloaded.value.path()) as archive:
            self.assertEqual([filename], archive.namelist())
            self.assertEqual(payload, archive.read(filename))
        after = {item["document_id"] for item in store.list_documents()}
        self.assertEqual(before | {saved_id}, after)
