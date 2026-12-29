"""Display-only sorting of a case's already readable original documents."""
import io
from pathlib import PurePosixPath
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile

from bs4 import BeautifulSoup

from app import app
from app.db import get_db
from app.document_cases import DocumentCases
from app.document_store import DocumentStore
from tests.http_api_fixture import PublicHttpTestCase


URL = "/documents/case-files"


def _names(dom, selector):
    return [PurePosixPath(node.get_text(strip=True)).name for node in dom.select(selector)]


class CaseMemberSortHttpTests(PublicHttpTestCase):
    def _fixture(self):
        store = DocumentStore(app.config["DOCUMENT_ROOT"])
        originals = [("Zeta.txt", b"z original"), ("alpha.txt", b"a original"), ("Beta.txt", b"b original")]
        docs = [store.import_upload(io.BytesIO(payload), name, "owner") for name, payload in originals]
        pinned = store.import_upload(io.BytesIO(b"candidate original"), "Candidate.txt", "owner")
        store.set_tags(pinned["document_id"], ["Projekt"], "owner")
        created = self.client.post(URL, data={"title": "Synthetic sorted case"},
                                   headers=self._csrf_headers(self.client, URL))
        self.assertEqual(303, created.status_code)
        case_url = created.location
        linked = self.client.post(case_url + "/documents", data={
            "action": "add", "document_ids": [doc["document_id"] for doc in docs],
        }, headers=self._csrf_headers(self.client, case_url))
        self.assertEqual(303, linked.status_code)
        with app.app_context():
            db = get_db()
            namespace = db.execute("SELECT namespace FROM document_case_identity WHERE id=1").fetchone()["namespace"]
            owner = db.execute("SELECT id FROM user WHERE username='owner'").fetchone()["id"]
        cases = DocumentCases(store.root, f"{namespace}:user:{owner}")
        return store, originals, docs, pinned, case_url, cases

    def _view(self, case_url, **params):
        response = self.client.get(case_url, query_string=params)
        self.assertEqual(200, response.status_code)
        self.assertEqual("private, no-store", response.headers["Cache-Control"])
        self.assertEqual("no-referrer", response.headers["Referrer-Policy"])
        return BeautifulSoup(response.data, "html.parser")

    def test_sort_selection_de_en_is_view_only_and_keeps_filter_context(self):
        store, originals, docs, pinned, case, cases = self._fixture()
        case_bytes = cases.path.read_bytes()
        pinned_id = pinned["document_id"]
        params = {"document": pinned_id, "tag": "projekt", "q": "Candidate"}
        member_selector = "[data-case-member] > a"
        for language, label, action in (
            ("de", "Sortierung der Aktendokumente", "Sortierung anwenden"),
            ("en", "Sort case documents", "Apply sorting"),
        ):
            with self.client.session_transaction() as state:
                state["simpleoffice_language"] = language
            for order, expected in (
                ("name-asc", ["alpha.txt", "Beta.txt", "Zeta.txt"]),
                ("name-desc", ["Zeta.txt", "Beta.txt", "alpha.txt"]),
                ("name-random", ["alpha.txt", "Beta.txt", "Zeta.txt"]),
                ("<arbitrary-value>", ["alpha.txt", "Beta.txt", "Zeta.txt"]),
                ("", ["alpha.txt", "Beta.txt", "Zeta.txt"]),
            ):
                with self.subTest(language=language, order=order):
                    dom = self._view(case, **params, member_sort=order)
                    self.assertEqual(expected, _names(dom, member_selector))
                    self.assertEqual(["Candidate.txt"], _names(dom, "[data-case-candidate] span"))
                    selected_order = "name-desc" if order == "name-desc" else "name-asc"
                    sort = dom.select_one("#case-member-sort")
                    self.assertIsNotNone(sort)
                    self.assertEqual(label, dom.select_one('label[for="case-member-sort"]').get_text(strip=True))
                    native_label = dom.select_one('label[for="case-member-sort"]')
                    label_text = native_label.select_one("#case-member-sort-label")
                    self.assertIsNotNone(label_text)
                    self.assertEqual(label, label_text.get_text(strip=True))
                    self.assertEqual("case-member-sort-label", sort["aria-labelledby"])
                    self.assertEqual("case-member-sort-help", sort["aria-describedby"])
                    self.assertIsNotNone(dom.select_one("#case-member-sort-help"))
                    self.assertEqual(selected_order, sort.select_one("option[selected]")["value"])
                    self.assertEqual(["name-asc", "name-desc"], [node["value"] for node in sort.select("option")])
                    form = sort.find_parent("form")
                    self.assertEqual(("get", case), (form["method"], form["action"]))
                    self.assertEqual(action, form.select_one('button[type="submit"]').get_text(strip=True))
                    self.assertEqual(params, {field["name"]: field["value"] for field in form.select('input[type="hidden"]')})
                    candidate_filter = dom.select_one("#case-filter").find_parent("form")
                    sort_field = candidate_filter.select_one('input[name="member_sort"]')
                    self.assertEqual("name-desc" if selected_order == "name-desc" else None,
                                     sort_field["value"] if sort_field else None)
                    tag = dom.select_one("[data-case-tag]")
                    self.assertIsNotNone(tag)
                    query = parse_qs(urlsplit(tag["href"]).query)
                    self.assertEqual([pinned_id], query.get("document"))
                    self.assertEqual(["name-desc"] if selected_order == "name-desc" else None,
                                     query.get("member_sort"))
        self.assertEqual(["alpha.txt", "Beta.txt", "Zeta.txt"], _names(self._view(case), member_selector))
        self.assertIsNone(self._view(URL, member_sort="name-desc").select_one("#case-member-sort"))
        self.assertEqual(case_bytes, cases.path.read_bytes())
        self.assertEqual([doc["document_id"] for doc in docs], cases.get(case.rsplit("/", 1)[-1])["members"])
        for document, (_, payload) in zip(docs, originals, strict=True):
            after = store.get_document(document["document_id"])
            self.assertEqual((document["last_path"], document["sha256"]), (after["last_path"], after["sha256"]))
            self.assertEqual(payload, (store.root / after["last_path"]).read_bytes())
        # Even with a reverse selection in the request, ZIP member order and payloads stay the same.
        with self.client.post(case + "/archive?member_sort=name-desc", data={"download": "1"},
                              headers=self._csrf_headers(self.client, case)) as response:
            self.assertEqual(200, response.status_code)
            with ZipFile(io.BytesIO(response.data)) as archive:
                self.assertEqual([name for name, _ in originals], archive.namelist())
                for name, payload in originals:
                    self.assertEqual(payload, archive.read(name))
        self.assertEqual(case_bytes, cases.path.read_bytes())

    def test_descending_sort_keeps_current_visibility_and_case_rights(self):
        store, _, docs, _, case, cases = self._fixture()
        case_bytes = cases.path.read_bytes()
        self._register(self.client, "other")
        other = app.test_client()
        self._login(other, "other")
        denied = other.get(case, query_string={"member_sort": "name-desc"})
        self.assertEqual(404, denied.status_code)
        self.assertNotIn(b"Synthetic sorted case", denied.data)
        hidden_id = docs[0]["document_id"]
        store.update_metadata(hidden_id, attributes={"chat_attachment": {
            "visibility": "chat", "allowed_local_users": ["other"],
        }}, author="owner")
        with app.app_context():
            db = get_db()
            db.execute("UPDATE user SET is_admin = 0 WHERE username = 'owner'")
            db.commit()
        dom = self._view(case, member_sort="name-desc")
        self.assertEqual(["Beta.txt", "alpha.txt"], _names(dom, "[data-case-member] > a"))
        self.assertNotIn(hidden_id, str(dom))
        self.assertNotIn("Zeta.txt", str(dom))
        self.assertEqual(case_bytes, cases.path.read_bytes())
