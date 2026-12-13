import io
import json

from app.library.catalog_json_preview import FORMAT
from tests import test_library_migration_http


class JsonConfirmHttpTests(test_library_migration_http.LibraryMigrationHttpTests):
    PREVIEW = "/library/import/own-books.json/preview"
    CONFIRM = "/library/import/own-books.json/confirm"

    def send(self, path, *, client=None, csrf=None, note="", **values):
        csrf = csrf or self.CSRF
        books = [{"source_id": key, "title": f"Atlas{note}", "identities": {},
                  "metadata": {"isbn": "9783161484100"}, "location": key}
                 for key in ("Regal A", "Regal B")]
        raw = json.dumps({"format": FORMAT, "version": 1, "books": books}).encode()
        data = {"_csrf_token": csrf, "source": "probe", "file": (io.BytesIO(raw), "books.json"), **values}
        return (self.client if client is None else client).post(path, data=data)

    def test_exact_confirmation_adds_two_and_replay_adds_none(self):
        token = self.send(self.PREVIEW).get_json()["confirmation"]
        self.assertFalse(self.objects.directory.exists())
        for options, status in (
            ({}, 409), ({"confirmation": token}, 400), ({"confirmation": token + "a", "approve": "1"}, 409),
            ({"confirmation": token, "approve": "1", "source": "other"}, 409),
            ({"confirmation": token, "approve": "1", "note": " changed"}, 409),
            ({"confirmation": token, "approve": "1", "client": self._session(self.OTHER_CSRF),
              "csrf": self.OTHER_CSRF}, 409),
            ({"confirmation": token, "approve": "1", "client": self._session(admin=False)}, 403),
        ):
            with self.subTest(options=tuple(options)):
                self.assertEqual(self.send(self.CONFIRM, **options).status_code, status)
                self.assertFalse(self.objects.directory.exists())
        response = self.send(self.CONFIRM, confirmation=token, approve="1")
        self.assertEqual(response.get_json(), {"imported": True, "summary": {"created": 2}})
        self.assertEqual(self.send(self.CONFIRM, confirmation=token, approve="1").get_json(),
                         {"imported": True, "summary": {"already_imported": 2}})
        self.assertEqual({row["location"] for row in self.objects.iter_owned_inventory("admin")}, {"Regal A", "Regal B"})
