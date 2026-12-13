import io
import json

from app.library.catalog_json_preview import FORMAT
from tests import test_library_migration_http


class JsonPreviewHttpTests(test_library_migration_http.LibraryMigrationHttpTests):
    PREVIEW = "/library/import/own-books.json/preview"

    def post_preview(self, client=None, *, csrf=True, **extra):
        books = [
            {"source_id": key, "title": "Ein Buch", "metadata": {"isbn": "9783161484100"},
             "identities": {}, "location": key}
            for key in ("Fach 1", "Fach 2")
        ]
        data = {"source": "sonstige-anlage", "file": (
            io.BytesIO(json.dumps({"format": FORMAT, "version": 1, "books": books}).encode()), "Bücher.json"),
            **extra}
        if csrf:
            data["_csrf_token"] = self.CSRF
        return (client if client is not None else self.client).post(self.PREVIEW, data=data)

    def test_preview_has_counts_and_samples_but_no_write_token(self):
        for _ in range(2):
            response = self.post_preview()
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            result = response.get_json()
            self.assertEqual(result["summary"], {"new": 2})
            self.assertEqual([x["values"]["location"] for x in result["samples"]], ["Fach 1", "Fach 2"])
            self.assertTrue(result["preview_only"])
            self.assertNotIn("token", result)
            self.assertFalse(self.objects.directory.exists())

    def test_no_access_for_member_missing_csrf_or_commit_request(self):
        self.assertEqual(self.post_preview(self._session(admin=False)).status_code, 403)
        self.assertEqual(self.post_preview(csrf=False).status_code, 403)
        self.assertEqual(self.post_preview(action="commit").get_json(), {"error": "preview_only"})
        self.assertEqual(self.client.get(self.PREVIEW).status_code, 405)
        self.assertFalse(self.objects.directory.exists())
