"""Private cases in quick search, exercising authenticated HTTP entry points."""
import io
from urllib.parse import urlsplit

from app import app
from app.db import get_db
from app.document_cases import DocumentCases
from app.document_store import DocumentStore
from tests.http_api_fixture import PublicHttpTestCase


class CaseQuickSearchHttpTests(PublicHttpTestCase):
    def _create_case(self, client, title):
        response = client.post(
            "/documents/case-files", data={"title": title},
            headers=self._csrf_headers(client, "/documents/case-files"),
        )
        self.assertEqual(303, response.status_code)
        return urlsplit(response.location).path

    def _matches(self, client, query, **params):
        response = client.get("/documents/quick-search/api", query_string={"q": query, **params})
        self.assertEqual(200, response.status_code)
        self.assertIn("no-store", response.headers["Cache-Control"])
        return response.get_json()["matches"]

    def test_unique_case_redirect_and_private_preview(self):
        target = self._create_case(self.client, "UniqueCaseFixture")
        response = self.client.get("/documents/quick-search", query_string={"q": "Name:UniqueCaseFixture"})
        self.assertEqual(302, response.status_code)
        self.assertEqual(target, urlsplit(response.location).path)
        self.assertIn("no-store", response.headers["Cache-Control"])
        matches = self._matches(self.client, "name:uniquecasefixture", type="case")
        self.assertEqual(1, len(matches))
        self.assertEqual(("case", target), (matches[0]["kind"], matches[0]["url"]))
        ref = matches[0]["ref"]
        preview = self.client.get("/documents/quick-search/preview", query_string={"kind": "case", "id": ref})
        self.assertEqual(200, preview.status_code)
        self.assertEqual([], preview.get_json()["rows"])
        self._register(self.client, "other")
        other = app.test_client()
        self._login(other, "other")
        self.assertEqual([], self._matches(other, "name:UniqueCaseFixture", type="case"))
        self.assertEqual(404, other.get("/documents/quick-search/preview",
                                       query_string={"kind": "case", "id": ref}).status_code)
        self.assertEqual(404, other.get(target).status_code)

    def test_ambiguous_names_keep_both_cases_and_empty_name_returns_no_matches(self):
        first = self._create_case(self.client, "DuplicateCaseFixture")
        second = self._create_case(self.client, "DuplicateCaseFixture")
        self.assertNotEqual(first, second)
        matches = self._matches(self.client, "Name:DuplicateCaseFixture")
        self.assertEqual({first, second}, {row["url"] for row in matches})
        response = self.client.get("/documents/quick-search", query_string={"q": "Name:DuplicateCaseFixture"})
        self.assertEqual(200, response.status_code)
        self.assertEqual(2, response.get_data(as_text=True).count('data-quick-match="case"'))
        self.assertEqual([], self._matches(self.client, "name: "))
        self.assertEqual([], self._matches(self.client, "Name:DuplicateCaseFixture", type="task"))

    def test_api_query_responses_are_private_even_for_early_returns(self):
        self._create_case(self.client, "CacheFixture")
        for params, status in (
            ({"q": "x"}, 200),
            ({"q": "x" * 201}, 400),
            ({"q": "Name:CacheFixture", "type": "unknown"}, 200),
            ({"q": "Name:CacheFixture", "type": " "}, 200),
        ):
            with self.subTest(params=params):
                response = self.client.get("/documents/quick-search/api", query_string=params)
                self.assertEqual(status, response.status_code)
                self.assertEqual("private, no-store", response.headers["Cache-Control"])
                self.assertEqual("no-referrer", response.headers["Referrer-Policy"])
                if status == 200:
                    self.assertEqual([], response.get_json()["matches"])
        response = self.client.get("/documents/quick-search/api", query_string=[
            ("q", "Name:CacheFixture"), ("type", "unknown"), ("type", "case"),
        ])
        self.assertEqual(200, response.status_code)
        self.assertEqual(["case"], [row["kind"] for row in response.get_json()["matches"]])
        self.assertEqual("private, no-store", response.headers["Cache-Control"])
        self.assertEqual("no-referrer", response.headers["Referrer-Policy"])

    def test_member_view_sorts_filename_without_changing_original_or_membership(self):
        target = self._create_case(self.client, "OrderedFixture")
        store = DocumentStore(app.config["DOCUMENT_ROOT"])
        z = store.import_upload(io.BytesIO(b"z original"), "Z-fixture.txt", "owner")
        a = store.import_upload(io.BytesIO(b"a original"), "A-fixture.txt", "owner")
        ids = [z["document_id"], a["document_id"]]
        response = self.client.post(target + "/documents",
                                    data={"document_ids": ids, "action": "add"},
                                    headers=self._csrf_headers(self.client, target))
        self.assertEqual(303, response.status_code)
        page = self.client.get(target)
        self.assertEqual(200, page.status_code)
        html = page.get_data(as_text=True)
        members = html.split("data-case-member")[1:]
        self.assertEqual(2, len(members))
        self.assertIn("A-fixture.txt", members[0])
        self.assertIn("Z-fixture.txt", members[1])
        with app.app_context():
            db = get_db()
            namespace = db.execute("SELECT namespace FROM document_case_identity WHERE id=1").fetchone()["namespace"]
            actor_id = db.execute("SELECT id FROM user WHERE username='owner'").fetchone()["id"]
        case = DocumentCases(store.root, f"{namespace}:user:{actor_id}").get(target.rsplit("/", 1)[-1])
        self.assertEqual(ids, case["members"])
        for original, payload in ((z, b"z original"), (a, b"a original")):
            saved = store.get_document(original["document_id"])
            self.assertEqual(original["last_path"], saved["last_path"])
            self.assertEqual(original["sha256"], saved["sha256"])
            self.assertEqual(payload, (store.root / saved["last_path"]).read_bytes())
