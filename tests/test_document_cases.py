"""Private document grouping and dynamic tag views using synthetic originals."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import io
import os
import re
import shutil
import subprocess
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, PropertyMock, patch
from zipfile import ZipFile

from app import app
from app.db import ensure_auth_database, get_db
from app.document_case_archive import _member_names
from app.document_cases import DocumentCases, tag_cloud
from app.document_store import DocumentStore
from app.simpleoffice_file import safe_filename
from tests.http_api_fixture import PublicHttpTestCase

URL = "/documents/case-files"


# Passive diagnostic only. Never activate, refocus or modify a file control.
_CASE_PICKER_TRACE_SETUP = r"""() => {
    const events = [];
    const snapshot = () => {
        const input = document.querySelector('#case-new-file');
        const rect = input?.getBoundingClientRect();
        return {
            active: document.activeElement === input,
            focused: document.hasFocus(),
            visible: document.visibilityState === 'visible',
            activation: navigator.userActivation?.isActive ?? null,
            activationEver: navigator.userActivation?.hasBeenActive ?? null,
            disabled: input?.disabled ?? null,
            connected: input?.isConnected ?? false,
            intersectViewport: !!(rect && rect.width > 0 && rect.height > 0 &&
                rect.top < innerHeight && rect.left < innerWidth && rect.bottom > 0 && rect.right > 0),
        };
    };
    const record = (stage, event) => {
        if (events.length >= 32) return;
        events.push({stage, type: event.type,
            enter: event.key === 'Enter', picker: event.target?.id === 'case-new-file',
            trusted: event.isTrusted, prevented: event.defaultPrevented, ...snapshot()});
    };
    for (const type of ['keydown', 'keyup', 'click', 'invalid', 'submit', 'focusin', 'focusout']) {
        window.addEventListener(type, event => record('capture', event), true);
        window.addEventListener(type, event => record('bubble', event));
    }
    window.addEventListener('focus', event => record('window', event));
    window.addEventListener('blur', event => record('window', event));
    document.addEventListener('visibilitychange', event => record('document', event));
    window.__casePickerQa = {events, snapshot};
}"""


def _register_case_chooser_events(page):
    """Subscribe once, using a Python callback the public API can wrap."""
    events = []

    def record_chooser(chooser):
        events.append(chooser)

    page.on("filechooser", record_chooser)
    return events


def _expect_native_case_file_chooser(page, chooser_events):
    """Keep the real Enter and native chooser proof, without a late subscription."""
    if chooser_events:
        raise AssertionError("Unexpected file chooser before the explicit Enter action")
    with page.expect_file_chooser(timeout=30000) as picker:
        page.keyboard.press("Enter")
    chooser = picker.value
    if len(chooser_events) != 1:
        raise AssertionError("Expected exactly one native file chooser event for Enter")
    if (chooser_events[0].element.get_attribute("id") != "case-new-file"
            or chooser.element.get_attribute("id") != "case-new-file"):
        raise AssertionError("Unexpected native file chooser input")
    return chooser


class DocumentCasesTests(unittest.TestCase):
    def test_case_chooser_listener_can_be_wrapped_before_navigation(self):
        page = Mock()
        events = _register_case_chooser_events(page)
        page.on.assert_called_once()
        name, callback = page.on.call_args.args
        self.assertEqual("filechooser", name)
        # Playwright attaches a wrapper attribute to the supplied handler.
        setattr(callback, "_synthetic_handler_wrapper", object())
        page.goto("https://example.invalid/synthetic-case")
        self.assertEqual(["on", "goto"], [call[0] for call in page.method_calls])
        self.assertEqual([], events)
        chooser = Mock()
        callback(chooser)
        self.assertEqual([chooser], events)
        chooser.set_files.assert_not_called()
        chooser.element.get_attribute.assert_not_called()

    def test_native_chooser_requires_one_matching_public_event_without_fallback(self):
        # Simulate the Playwright event contract, not the browser/platform.
        for mode in ("one", "missing", "duplicate", "wrong-element", "other-event", "already-open"):
            with self.subTest(mode=mode):
                page = Mock()
                chooser = Mock()
                other = Mock()
                other.element.get_attribute.return_value = "other-file"
                chooser.element.get_attribute.return_value = (
                    "other-file" if mode == "wrong-element" else "case-new-file"
                )
                events = [other] if mode == "already-open" else []

                @contextmanager
                def waiter(*, timeout):
                    self.assertEqual(30000, timeout)
                    yield Mock(value=chooser)

                def press(key):
                    self.assertEqual("Enter", key)
                    if mode not in {"missing", "already-open"}:
                        events.append(other if mode == "other-event" else chooser)
                    if mode == "duplicate":
                        events.append(chooser)

                page.expect_file_chooser.side_effect = waiter
                page.keyboard.press.side_effect = press
                if mode == "one":
                    self.assertIs(chooser, _expect_native_case_file_chooser(page, events))
                    self.assertEqual(2, chooser.element.get_attribute.call_count)
                    chooser.element.get_attribute.assert_called_with("id")
                else:
                    with self.assertRaises(AssertionError):
                        _expect_native_case_file_chooser(page, events)
                if mode == "already-open":
                    page.expect_file_chooser.assert_not_called()
                    page.keyboard.press.assert_not_called()
                else:
                    page.expect_file_chooser.assert_called_once_with(timeout=30000)
                    page.keyboard.press.assert_called_once_with("Enter")
                chooser.set_files.assert_not_called()
                page.click.assert_not_called()

    @unittest.skipUnless(shutil.which("node"), "Node.js is needed for the picker diagnostic check")
    def test_picker_diagnostic_records_bounded_focus_and_activation_without_acting(self):
        # The collector itself is verified with synthetic DOM events, not a
        # substitute for the real file chooser assertion in Chromium.
        harness = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const listeners = new Map(), docListeners = new Map();
const add = target => (type, cb, capture=false) => target.set(type+':'+capture, cb);
const input = {id:'case-new-file',disabled:false,isConnected:true,
  getBoundingClientRect:()=>({width:200,height:28,top:50,left:50,bottom:78,right:250}),
  click(){assert.fail('diagnostic must not click')},
  focus(){assert.fail('diagnostic must not focus')}};
const context = {window:{addEventListener:add(listeners)},
  document:{querySelector:()=>input,activeElement:input,hasFocus:()=>true,
    visibilityState:'visible',addEventListener:add(docListeners)},
  navigator:{userActivation:{isActive:true,hasBeenActive:true}},innerWidth:390,innerHeight:900};
const event = {type:'keydown',key:'Enter',target:input,isTrusted:true,defaultPrevented:false,
  preventDefault(){assert.fail('diagnostic must not cancel')},
  stopPropagation(){assert.fail('diagnostic must not stop propagation')}};
vm.runInNewContext('('+process.argv[1]+')()',context);
const trace=context.window.__casePickerQa;
listeners.get('keydown:true')(event);
event.defaultPrevented=true;
listeners.get('keydown:false')(event);
assert.equal(trace.events[0].stage,'capture');
assert.equal(trace.events[0].prevented,false);
assert.equal(trace.events[1].stage,'bubble');
assert.equal(trace.events[1].prevented,true);
assert.equal(trace.events[1].trusted,true);
assert.equal(trace.events[1].activation,true);
assert.equal(trace.events[1].intersectViewport,true);
assert.equal(trace.events[1].picker,true);
context.document.activeElement={id:'synthetic-other'};
context.navigator.userActivation.isActive=false;
docListeners.get('visibilitychange:false')({type:'visibilitychange',target:context.document,isTrusted:true,defaultPrevented:false});
assert.equal(trace.events[2].active,false);
assert.equal(trace.events[2].activation,false);
for(let index=0;index<50;index++) listeners.get('click:true')({...event,type:'click'});
assert.equal(trace.events.length,32);
assert.ok(!JSON.stringify(trace.events).includes('synthetic-other'));
"""
        subprocess.run(["node", "-e", harness, _CASE_PICKER_TRACE_SETUP],
                       check=True, timeout=10)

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

    def test_archive_error_return_and_retry_revalidate_visible_originals(self):
        from bs4 import BeautifulSoup
        from app.document_case_archive import ZIP_SLOT, build_case_zip

        store, first, second = self._documents()
        ids = [first["document_id"], second["document_id"]]
        originals = {first["document_id"]: b"first original", second["document_id"]: b"second original"}
        case = self._create("Retry case")
        self.assertEqual(303, self._assign(case, ids).status_code)
        url = case + "/archive"
        args = {"data": {"download": "1"}, "headers": self._csrf_headers(self.client, case)}
        with patch("app.documents_routes_cases.build_case_zip", wraps=build_case_zip) as pack:
            with patch("app.documents_routes_cases.ZIP_INPUT_LIMIT", 1):
                limited = self.client.post(url, **args)
            self.assertEqual(413, limited.status_code)
            self.assertTrue(ZIP_SLOT.acquire(blocking=False))
            try:
                busy = self.client.post(url, **args)
            finally:
                ZIP_SLOT.release()
            self.assertEqual(503, busy.status_code)
            pack.assert_not_called()  # Neither rejected request reads original archive members.
        for response in (limited, busy):
            self.assertEqual("private, no-store", response.headers["Cache-Control"])
            back = BeautifulSoup(response.data, "html.parser").select_one(f'main a[href="{case}"]')
            self.assertIsNotNone(back)
            self.assertNotIn("rechnung-a.txt", response.get_data(as_text=True))
            self.assertNotIn("beleg-b.txt", response.get_data(as_text=True))
        # Permission changes after the error, before the user follows the old link.
        store.update_metadata(ids[0], attributes={"chat_attachment": {
            "visibility": "chat", "allowed_local_users": ["other"],
        }}, author="owner")
        with app.app_context():
            db = get_db()
            db.execute("UPDATE user SET is_admin = 0 WHERE username = ?", ("owner",))
            db.commit()
        returned = self.client.get(back["href"])
        self.assertEqual(200, returned.status_code)
        self.assertEqual("private, no-store", returned.headers["Cache-Control"])
        html = returned.get_data(as_text=True)
        self.assertNotIn(ids[0], html)
        self.assertNotIn("rechnung-a.txt", html)
        self.assertIn("beleg-b.txt", html)
        self.assertEqual(404, self.client.get(f"/documents/{ids[0]}/transfer/download").status_code)
        retry = self.client.post(url, **args)
        self.assertEqual(200, retry.status_code)
        self.assertEqual("private, no-store", retry.headers["Cache-Control"])
        with ZipFile(io.BytesIO(retry.data)) as archive:
            self.assertEqual(["beleg-b.txt"], archive.namelist())
            self.assertEqual(originals[ids[1]], archive.read("beleg-b.txt"))
        retry.close()

        # In a later explicit retry, the one remaining member becomes private
        # after a genuine ZIP is staged but before the route sends any bytes.
        staged = []
        def change_visibility(entries, storage):
            payload = build_case_zip(entries, storage)
            try:
                staged.append(payload)
                store.update_metadata(ids[1], attributes={"chat_attachment": {
                    "visibility": "chat", "allowed_local_users": ["other"],
                }}, author="owner")
                return payload
            except BaseException:
                payload.close()
                raise

        with patch("app.documents_routes_cases.build_case_zip", side_effect=change_visibility):
            denied = self.client.post(url, **args)
        self.assertEqual(404, denied.status_code)
        self.assertNotIn("Content-Disposition", denied.headers)
        self.assertNotIn(originals[ids[1]], denied.data)
        self.assertEqual(1, len(staged))
        self.assertTrue(staged[0].closed)
        self.assertTrue(ZIP_SLOT.acquire(blocking=False), "Failed revalidation releases the pack slot")
        ZIP_SLOT.release()
        no_readable = self.client.post(url, **args)
        self.assertEqual(404, no_readable.status_code)
        self.assertIsNone(BeautifulSoup(no_readable.data, "html.parser").select_one(f'main a[href="{case}"]'))
        self.assertEqual(404, self.client.get(f"/documents/{ids[1]}/transfer/download").status_code)
        after = self.client.get(case).get_data(as_text=True)
        self.assertNotIn(ids[0], after)
        self.assertNotIn(ids[1], after)
        self.assertIsNone(BeautifulSoup(after, "html.parser").select_one(f'form[action="{url}"]'))
        self.assertEqual(ids, DocumentCases(store.root, self._owner_key()).get(case.rsplit("/", 1)[-1])["members"])
        self.assertEqual(set(ids), {row["document_id"] for row in store.list_documents()})
        for document_id, original in originals.items():
            saved = store.get_document(document_id)
            self.assertEqual(hashlib.sha256(original).hexdigest(), saved["sha256"])
            self.assertEqual(original, (store.root / saved["last_path"]).read_bytes())

    def test_archive_recovery_link_does_not_authorize_revoked_documents_feature(self):
        from bs4 import BeautifulSoup
        from app.document_case_archive import build_case_zip

        store, first, _ = self._documents()
        case = self._create("Private synthetic recovery case")
        self.assertEqual(303, self._assign(case, [first["document_id"]]).status_code)
        url = case + "/archive"
        args = {"data": {"download": "1"}, "headers": self._csrf_headers(self.client, case)}
        with patch("app.documents_routes_cases.ZIP_INPUT_LIMIT", 1):
            limited = self.client.post(url, **args)
        self.assertEqual(413, limited.status_code)
        link = BeautifulSoup(limited.data, "html.parser").select_one(f'main a[href="{case}"]')
        self.assertIsNotNone(link)

        # The link is not a capability: an administrator denies Documents
        # while the original error page remains open in the owner's browser.
        with app.app_context():
            con = get_db()
            uid = con.execute("SELECT id FROM user WHERE username='owner'").fetchone()["id"]
            con.execute("UPDATE user SET is_admin=0 WHERE id=?", (uid,))
            con.execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES(?, 'documents',0,CURRENT_TIMESTAMP) "
                        "ON CONFLICT(user_id,feature) DO UPDATE SET enabled=0", (uid,))
            con.commit()
        with patch("app.documents_routes_cases.build_case_zip", wraps=build_case_zip) as pack:
            for denied in (self.client.get(link["href"]), self.client.post(url, **args)):
                self.assertEqual(403, denied.status_code)
                self.assertNotIn("Content-Disposition", denied.headers)
                self.assertNotIn("Private synthetic recovery case", denied.get_data(as_text=True))
                self.assertNotIn(first["document_id"], denied.get_data(as_text=True))
                self.assertIsNone(BeautifulSoup(denied.data, "html.parser").select_one(f'main a[href="{case}"]'))
            pack.assert_not_called()
            # Restoring the feature makes the same stable case link usable,
            # but a GET is still just navigation and never retries the ZIP.
            with app.app_context():
                con = get_db()
                con.execute("UPDATE user_permission SET enabled=1 WHERE user_id=? AND feature='documents'", (uid,))
                con.commit()
            returned = self.client.get(link["href"])
            self.assertEqual(200, returned.status_code)
            self.assertEqual("private, no-store", returned.headers["Cache-Control"])
            self.assertIn("Private synthetic recovery case", returned.get_data(as_text=True))
            pack.assert_not_called()
            retry = self.client.post(url, **args)
            self.assertEqual(200, retry.status_code)
            self.assertEqual(1, pack.call_count)
            with ZipFile(io.BytesIO(retry.data)) as archive:
                self.assertEqual(["rechnung-a.txt"], archive.namelist())
                self.assertEqual(b"first original", archive.read("rechnung-a.txt"))
            retry.close()
        self.assertEqual([first["document_id"]], DocumentCases(
            store.root, self._owner_key()).get(case.rsplit("/", 1)[-1])["members"])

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
                                # Subscribe before navigation; keep interception active through
                                # the download and all intervening keyboard interactions.
                                chooser_events = _register_case_chooser_events(page)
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
                                checkbox_help = page.locator(
                                    "[data-case-candidate] .so-field-help[role='button'][tabindex='0']"
                                )
                                link_button = page.get_by_role("button", name=(
                                    "Ausgewählte Dokumente verknüpfen" if language == "de"
                                    else "Link selected documents"
                                ))
                                try:
                                    expect(checkbox_help).to_have_count(1)
                                    expect(checkbox_help).to_be_visible()
                                    document.press("Space")
                                    expect(document).to_be_checked()
                                    document.press("Tab")
                                    expect(checkbox_help).to_be_focused()
                                    page.keyboard.press("Tab")
                                    expect(link_button).to_be_focused()
                                except AssertionError as exc:
                                    state = page.evaluate("""() => {
                                        const active = document.activeElement;
                                        const checkbox = document.querySelector('[data-case-candidate] input');
                                        const help = document.querySelector('[data-case-candidate] .so-field-help');
                                        const link = document.querySelector('[data-case-candidate]')?.closest('fieldset')
                                          ?.querySelector('button[name=action][value=add]');
                                        const visible = node => !!(node && node.getClientRects().length
                                          && getComputedStyle(node).visibility !== 'hidden');
                                        return {ready: document.readyState,
                                          activeTag: active?.tagName, activeType: active?.getAttribute('type'),
                                          activeRole: active?.getAttribute('role'), activeTabIndex: active?.tabIndex,
                                          activeIsCheckbox: active === checkbox, activeIsHelp: active === help,
                                          activeIsLink: active === link, checkboxChecked: checkbox?.checked,
                                          helpVisible: visible(help), linkVisible: visible(link)};
                                    }""")
                                    raise AssertionError(f"{exc}\nCase link keyboard focus: {state}") from exc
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
                                    page, expect, language, download_button, chooser_events,
                                )
                                self.assertEqual(1, len(chooser_events))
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

    def _verify_keyboard_upload_shared_between_cases(self, page, expect, language, download_button, chooser_events):
        """Upload once through the actual case form and export that same original twice."""
        de = language == "de"
        filename = f"synthetic-case-upload-{language}.txt"
        payload = f"one synthetic case original: {language}\n".encode()
        store = DocumentStore(app.config["DOCUMENT_ROOT"])
        before = {item["document_id"] for item in store.list_documents()}

        # Returning to the document after downloading a ZIP is part of the
        # keyboard journey; window activation is distinct from DOM focus.
        page.bring_to_front()
        page.wait_for_function("document.hasFocus()")
        file_input = page.locator("#case-new-file")
        expect(file_input).to_have_attribute("type", "file")
        expect(file_input).to_have_accessible_name("Datei zum Importieren" if de else "File to import")
        expect(file_input).to_be_visible()
        expect(file_input).to_be_enabled()
        page.evaluate(_CASE_PICKER_TRACE_SETUP)
        file_input.focus()
        expect(file_input).to_be_focused()
        from playwright.sync_api import Error as BrowserError, TimeoutError as BrowserTimeout
        try:
            chooser = _expect_native_case_file_chooser(page, chooser_events)
        except BrowserTimeout as error:
            # Keep the original timeout and its traceback. Only bounded,
            # non-content status is recorded; no input/file data or fallback.
            status = {"observed_events": len(chooser_events)}
            try:
                status.update(page.evaluate("""() => ({
                    events: window.__casePickerQa?.events,
                    final: window.__casePickerQa?.snapshot(),
                })"""))
            except BrowserError:
                status["documentAvailable"] = False
            error.add_note(f"Native file chooser diagnostic: {status}")
            raise
        chooser.set_files({"name": filename, "mimeType": "text/plain", "buffer": payload})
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

        # Extend the existing required 390/1280 browser path with real keyboard sorting.
        page.bring_to_front()
        page.wait_for_function("document.hasFocus()")
        members = page.locator("[data-case-member] > a")
        ascending = [re.compile(r"rechnung-a\.txt$"), re.compile(re.escape(filename) + "$")]
        expect(members).to_have_text(ascending)
        for order, key, expected in (
            ("name-desc", "End", list(reversed(ascending))),
            ("name-asc", "Home", ascending),
        ):
            selector = page.locator("#case-member-sort")
            expect(selector).to_have_accessible_name("Sortierung der Aktendokumente" if de else "Sort case documents")
            expect(selector).to_have_attribute("aria-labelledby", "case-member-sort-label")
            help_name = ("Hilfe: Sortierung der Aktendokumente: gewünschte Option auswählen." if de
                         else "Help: Sort case documents: choose the desired option.")
            help_button = page.locator('label[for="case-member-sort"]').get_by_role("button", name=help_name, exact=True)
            expect(help_button).to_be_visible()
            expect(help_button).to_have_attribute("tabindex", "0")
            help_id = help_button.get_attribute("id")
            self.assertEqual({"case-member-sort-help", help_id}, set(selector.get_attribute("aria-describedby").split()))
            expect(page.locator("#case-member-sort-help")).to_be_visible()
            selector.focus()
            expect(selector).to_be_focused()
            page.keyboard.press(key)
            expect(selector).to_have_value(order)
            apply_sort = page.get_by_role("button", name="Sortierung anwenden" if de else "Apply sorting", exact=True)
            for _ in range(4):
                page.keyboard.press("Tab")
                if apply_sort.evaluate("element => element === document.activeElement"):
                    break
            expect(apply_sort).to_be_focused()
            with page.expect_response(lambda response: response.request.method == "GET" and f"member_sort={order}" in response.url) as sorted_response:
                page.keyboard.press("Enter")
            self.assertEqual(200, sorted_response.value.status)
            expect(selector).to_have_value(order)
            expect(members).to_have_text(expected)
            self.assertLessEqual(page.locator("body").evaluate("body => body.scrollWidth"), page.viewport_size["width"] + 2)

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
