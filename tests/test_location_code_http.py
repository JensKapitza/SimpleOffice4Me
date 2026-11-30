"""Authenticated review and confirmation using the original inventory state."""
from app import app
from app.library.store import LibraryStore
from bs4 import BeautifulSoup
from tests.http_api_fixture import PublicHttpTestCase


class LocationCodeHttpTests(PublicHttpTestCase):
    endpoint = "/library/locations/codes"

    def setUp(self):
        super().setUp()
        self.store = LibraryStore(app.config["DOCUMENT_ROOT"])
        self.original = self.store.create_location("Regal A", "owner", code="OLD-123")
        self.target = self.store.create_location("Regal B", "owner")

    def review(self, action, target, *, client=None):
        client = client or self.client
        return client.post(self.endpoint + "/review", headers=self._csrf_headers(client, self.endpoint),
                           data={"code": "old-123", "action": action, "target": target})

    @staticmethod
    def token(response):
        form = BeautifulSoup(response.get_data(as_text=True), "html.parser")
        return form.select_one('input[name="confirmation"]')["value"]

    def confirm(self, token):
        return self.client.post(self.endpoint + "/confirm", headers=self._csrf_headers(self.client, self.endpoint),
                                data={"confirmation": token})

    def test_explicit_review_then_shared_and_inactive_states(self):
        target = self.target["location_id"]
        old = self.original["location_id"]
        self.assertEqual(409, self.review("create", target).status_code)
        pending = self.review("add", target)
        self.assertEqual(200, pending.status_code)
        html = pending.get_data(as_text=True)
        for actual in ("Regal A", "Regal B", "Änderung ausdrücklich freigeben"):
            self.assertIn(actual, html)
        self.assertEqual([old], self.store.resolve_location_code("OLD-123")["active"])
        token = self.token(pending)
        self.assertEqual(400, self.confirm(token + "bad").status_code)
        self.assertEqual(303, self.confirm(token).status_code)
        self.assertEqual({old, target}, set(self.store.resolve_location_code("OLD-123")["active"]))
        self.assertEqual(409, self.confirm(token).status_code)

        inactive = self.token(self.review("deactivate", target))
        self.assertEqual(303, self.confirm(inactive).status_code)
        self.assertEqual([target], self.store.resolve_location_code("OLD-123")["inactive"])
        reactivation = self.review("reactivate", target)
        self.assertIn("bisher inaktive Zuordnung", reactivation.get_data(as_text=True))
        self.assertEqual(303, self.confirm(self.token(reactivation)).status_code)
        self.assertEqual("shared", self.store.resolve_location_code("OLD-123")["status"])

    def test_non_admin_and_stale_review_do_not_change_store(self):
        self._register(self.client, "viewer")
        viewer = app.test_client()
        self._login(viewer, "viewer")
        self.assertEqual(403, self.review("add", self.target["location_id"], client=viewer).status_code)
        self.assertEqual(302, app.test_client().get(self.endpoint).status_code)
        stale = self.token(self.review("add", self.target["location_id"]))
        old = self.original["location_id"]
        change = self.store.plan_location_code_change("OLD-123", "deactivate", old, "owner")
        self.store.apply_location_code_change("OLD-123", "deactivate", old, "owner", expected=change["revision"])
        self.assertEqual(409, self.confirm(stale).status_code)
        self.assertEqual("inactive", self.store.resolve_location_code("OLD-123")["status"])
