"""Private cases in quick search, exercising authenticated HTTP entry points."""
from urllib.parse import urlsplit

from app import app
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
        other = app.test_client()
        self._register(other, "other")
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
