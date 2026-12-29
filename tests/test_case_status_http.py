"""Private document-case status: explicit transitions without document side effects."""
from concurrent.futures import ThreadPoolExecutor
import io
from pathlib import PurePosixPath
import tempfile
from threading import Barrier
import unittest
from zipfile import ZipFile

from bs4 import BeautifulSoup
from werkzeug.datastructures import MultiDict

from app import app
from app.db import get_db
from app.document_cases import DocumentCases
from app.document_store import DocumentStore
from tests.http_api_fixture import PublicHttpTestCase


URL = "/documents/case-files"


class CaseStatusHttpTests(PublicHttpTestCase):
    def _create(self, client, title="Same synthetic case"):
        result = client.post(URL, data={"title": title}, headers=self._csrf_headers(client, URL))
        self.assertEqual(303, result.status_code)
        return result.location

    def _cases(self, username="owner"):
        with app.app_context():
            db = get_db()
            namespace = db.execute("SELECT namespace FROM document_case_identity WHERE id=1").fetchone()["namespace"]
            owner = db.execute("SELECT id FROM user WHERE username=?", (username,)).fetchone()["id"]
        return DocumentCases(app.config["DOCUMENT_ROOT"], f"{namespace}:user:{owner}")

    def _assign(self, case, docs):
        result = self.client.post(case + "/documents", data={"action": "add", "document_ids": docs},
                                  headers=self._csrf_headers(self.client, case))
        self.assertEqual(303, result.status_code)

    def _archive(self, case):
        with self.client.post(case + "/archive", data={"download": "1"},
                              headers=self._csrf_headers(self.client, case)) as response:
            self.assertEqual(200, response.status_code)
            with ZipFile(io.BytesIO(response.data)) as archive:
                return [(name, archive.read(name)) for name in archive.namelist()]

    def _page(self, case):
        response = self.client.get(case)
        self.assertEqual(200, response.status_code)
        self.assertEqual("private, no-store", response.headers["Cache-Control"])
        self.assertEqual("no-referrer", response.headers["Referrer-Policy"])
        return BeautifulSoup(response.data, "html.parser")

    def _form(self, dom, expected, label, action, current):
        current_node = dom.select_one("[data-case-current-status]")
        self.assertIsNotNone(current_node)
        self.assertEqual(current, current_node.get_text(strip=True))
        selector = dom.select_one("#case-status")
        self.assertIsNotNone(selector)
        native_label = dom.select_one('label[for="case-status"]')
        self.assertEqual(label, native_label.get_text(strip=True))
        label_text = native_label.select_one("#case-status-label")
        self.assertIsNotNone(label_text)
        self.assertEqual(label, label_text.get_text(strip=True))
        self.assertEqual("case-status-label", selector["aria-labelledby"])
        self.assertEqual("case-status-help", selector["aria-describedby"])
        self.assertIsNotNone(dom.select_one("#case-status-help"))
        self.assertTrue(selector.has_attr("required"))
        form = selector.find_parent("form")
        self.assertEqual("post", form["method"])
        self.assertEqual(expected, form.select_one('input[name="expected_status"]')["value"])
        self.assertEqual(action, form.select_one('button[type="submit"]').get_text(strip=True))
        self.assertEqual(["", "open", "in_progress", "closed"], [x["value"] for x in selector.select("option")])
        selected = selector.select_one("option[selected]")
        self.assertEqual("" if expected == "unset" else expected, selected["value"])
        self.assertTrue(selector.select_one('option[value=""]').has_attr("disabled"))
        return form

    def test_explicit_de_en_state_keeps_legacy_members_originals_sort_and_archive(self):
        case, other = self._create(self.client), self._create(self.client)
        cases = self._cases()
        first_id, second_id = case.rsplit("/", 1)[-1], other.rsplit("/", 1)[-1]
        # Creation uses the existing legacy-compatible format; no implicit classification.
        self.assertEqual({"title": "Same synthetic case", "members": []}, cases.get(first_id))
        self.assertEqual({"title": "Same synthetic case", "members": []}, cases.get(second_id))
        store = DocumentStore(app.config["DOCUMENT_ROOT"])
        originals = [("Zeta.txt", b"z original"), ("alpha.txt", b"a original")]
        docs = [store.import_upload(io.BytesIO(payload), name, "owner") for name, payload in originals]
        ids = [doc["document_id"] for doc in docs]
        self._assign(case, ids)
        self._assign(other, [ids[0]])
        self.assertNotIn("status", cases.get(first_id))
        self.assertNotIn("status", cases.get(second_id))
        legacy_bytes = cases.path.read_bytes()
        self.assertEqual(originals, self._archive(case))
        view = case + "?member_sort=name-desc"
        for language, unset, label, action in (
            ("de", "Nicht festgelegt", "Aktenstatus ändern", "Status speichern"),
            ("en", "Not set", "Change case status", "Save status"),
        ):
            with self.client.session_transaction() as state:
                state["simpleoffice_language"] = language
            dom = self._page(view)
            self._form(dom, "unset", label, action, unset)
            self.assertEqual([unset, unset], [item.get_text(strip=True) for item in dom.select("[data-case-list-status]")])
        self.assertEqual(legacy_bytes, cases.path.read_bytes())
        expected = "unset"
        for language, selection, label, title, action in (
            ("de", "open", "Offen", "Aktenstatus ändern", "Status speichern"),
            ("en", "in_progress", "In progress", "Change case status", "Save status"),
            ("de", "closed", "Abgeschlossen", "Aktenstatus ändern", "Status speichern"),
        ):
            with self.client.session_transaction() as state:
                state["simpleoffice_language"] = language
            dom = self._page(view)
            form = dom.select_one("#case-status").find_parent("form")
            self.assertEqual(expected, form.select_one('input[name="expected_status"]')["value"])
            self.assertEqual(case + "/status?member_sort=name-desc", form["action"])
            result = self.client.post(form["action"], data={
                "expected_status": expected, "status": selection,
            }, headers=self._csrf_headers(self.client, view))
            self.assertEqual((303, view), (result.status_code, result.location))
            self.assertEqual(selection, cases.get(first_id)["status"])
            self.assertEqual(ids, cases.get(first_id)["members"])
            self.assertEqual([ids[0]], cases.get(second_id)["members"])
            self.assertNotIn("status", cases.get(second_id))
            dom = self._page(result.location)
            self._form(dom, selection, title, action, label)
            # Equal titles do not confuse the two distinct links/status summaries.
            self.assertEqual(label, dom.select_one(f'a[href^="{case}?"]').find_parent("li")
                             .select_one("[data-case-list-status]").get_text(strip=True))
            self.assertEqual("Not set" if language == "en" else "Nicht festgelegt",
                             dom.select_one(f'a[href^="{other}?"]').find_parent("li")
                             .select_one("[data-case-list-status]").get_text(strip=True))
            self.assertEqual(["Zeta.txt", "alpha.txt"], [PurePosixPath(item.get_text(strip=True)).name
                             for item in dom.select("[data-case-member] > a")])
            # Plain visit or repeated explicit current status does not write.
            stored = cases.path.read_bytes()
            self._page(view)
            repeated = self.client.post(form["action"], data={"expected_status": selection, "status": selection},
                                        headers=self._csrf_headers(self.client, view))
            self.assertEqual(303, repeated.status_code)
            self.assertEqual(stored, cases.path.read_bytes())
            expected = selection
        self.assertEqual(originals, self._archive(case))
        # Existing membership changes remain functional even while the status is closed.
        extra = store.import_upload(io.BytesIO(b"extra original"), "extra.txt", "owner")
        self._assign(case, [extra["document_id"]])
        self.assertEqual("closed", cases.get(first_id)["status"])
        self.assertEqual(ids + [extra["document_id"]], cases.get(first_id)["members"])
        self.assertEqual(originals + [("extra.txt", b"extra original")], self._archive(case))
        removed = self.client.post(case + "/documents", data={"action": "remove", "document_ids": extra["document_id"]},
                                   headers=self._csrf_headers(self.client, case))
        self.assertEqual(303, removed.status_code)
        self.assertEqual("closed", cases.get(first_id)["status"])
        self.assertEqual(ids, cases.get(first_id)["members"])
        self.assertEqual(originals, self._archive(case))
        self.assertEqual(b"extra original", (store.root / extra["last_path"]).read_bytes())
        for document, (_, payload) in zip(docs, originals, strict=True):
            after = store.get_document(document["document_id"])
            self.assertEqual((document["last_path"], document["sha256"]), (after["last_path"], after["sha256"]))
            self.assertEqual(payload, (store.root / after["last_path"]).read_bytes())
        self.assertEqual({"id", "title"}, set(cases.summaries()[0]))
        search = self.client.get("/documents/quick-search/api", query_string={"q": "Name:Same synthetic case", "type": "case"})
        self.assertEqual(200, search.status_code)
        self.assertEqual(2, len(search.get_json()["matches"]))
        self.assertTrue(all(item["detail"] == "" for item in search.get_json()["matches"]))

    def test_stale_malformed_foreign_and_revoked_forms_fail_without_writes(self):
        case = self._create(self.client)
        cases = self._cases()
        case_id = case.rsplit("/", 1)[-1]
        headers = self._csrf_headers(self.client, case)
        url = case + "/status"
        initial = cases.path.read_bytes()
        self.assertEqual(405, self.client.get(url).status_code)
        self.assertEqual(403, self.client.post(url, data={"expected_status": "unset", "status": "open"}).status_code)
        for invalid in (
            {"status": "open"}, {"expected_status": "unset"}, {"expected_status": "unset", "status": ""},
            {"expected_status": "bogus", "status": "open"}, {"expected_status": "unset", "status": "bogus"},
            MultiDict([("expected_status", "unset"), ("expected_status", "open"), ("status", "closed")]),
            MultiDict([("expected_status", "unset"), ("status", "open"), ("status", "closed")]),
        ):
            with self.subTest(invalid=invalid):
                self.assertEqual(400, self.client.post(url, data=invalid, headers=headers).status_code)
                self.assertEqual(initial, cases.path.read_bytes())
        self.assertEqual(400, self.client.post(url, data=b"", content_type="multipart/form-data", headers=headers).status_code)
        self._register(self.client, "other")
        other = app.test_client()
        self._login(other, "other")
        other_case = self._create(other)
        other_cases = self._cases("other")
        other_bytes = other_cases.path.read_bytes()
        response = other.post(url, data={"expected_status": "unset", "status": "closed"},
                              headers=self._csrf_headers(other, other_case))
        self.assertEqual(404, response.status_code)
        self.assertNotIn(b"Same synthetic case", response.data)
        self.assertEqual(initial, cases.path.read_bytes())
        self.assertEqual(other_bytes, other_cases.path.read_bytes())
        self.assertEqual(303, self.client.post(url, data={"expected_status": "unset", "status": "open"},
                                              headers=headers).status_code)
        stored = cases.path.read_bytes()
        for language, explanation in (("de", "Bitte Akte neu laden"), ("en", "Reload the case")):
            with self.client.session_transaction() as state:
                state["simpleoffice_language"] = language
            conflict = self.client.post(url, data={"expected_status": "unset", "status": "closed"}, headers=headers)
            self.assertEqual(409, conflict.status_code)
            self.assertEqual("private, no-store", conflict.headers["Cache-Control"])
            self.assertIn(explanation, conflict.get_data(as_text=True))
            self.assertNotIn(case_id, conflict.get_data(as_text=True))
            self.assertNotIn("Same synthetic case", conflict.get_data(as_text=True))
            self.assertEqual(stored, cases.path.read_bytes())
        # Revoke the feature after an authorized form has been loaded. Old form is not a capability.
        headers = self._csrf_headers(self.client, case)
        with app.app_context():
            con = get_db()
            uid = con.execute("SELECT id FROM user WHERE username='owner'").fetchone()["id"]
            con.execute("UPDATE user SET is_admin=0 WHERE id=?", (uid,))
            con.execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES(?, 'documents',0,CURRENT_TIMESTAMP) "
                        "ON CONFLICT(user_id,feature) DO UPDATE SET enabled=0", (uid,))
            con.commit()
        self.assertEqual(403, self.client.get(case).status_code)
        self.assertEqual(403, self.client.post(url, data={"expected_status": "open", "status": "closed"},
                                              headers=headers).status_code)
        self.assertEqual(stored, cases.path.read_bytes())
        self.assertEqual("open", cases.get(case_id)["status"])


class CaseStatusStoreTests(unittest.TestCase):
    def test_compare_and_set_under_same_case_lock_rejects_competing_stale_update(self):
        from app.document_cases import CaseStatusChanged

        with tempfile.TemporaryDirectory() as root:
            cases = DocumentCases(root, "synthetic actor")
            case_id = cases.create("Concurrency fixture")
            cases.add(case_id, ["synthetic-document"], lambda _: True)
            barrier = Barrier(2)

            def change(status):
                barrier.wait(timeout=5)
                try:
                    DocumentCases(root, "synthetic actor").set_status(case_id, None, status)
                    return status
                except CaseStatusChanged:
                    return "stale"

            with ThreadPoolExecutor(max_workers=2) as pool:
                outcomes = list(pool.map(change, ["open", "closed"]))
            self.assertEqual(1, outcomes.count("stale"))
            winner = next(value for value in outcomes if value != "stale")
            self.assertEqual({"title": "Concurrency fixture", "members": ["synthetic-document"], "status": winner},
                             cases.get(case_id))
