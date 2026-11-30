"""Authenticated review, confirmation and readback using the actual LibraryStore."""
from app import app
from app.library.lot_movements import LotMovementLog
from app.library.store import LibraryStore
from app.object_store import ObjectStore
from bs4 import BeautifulSoup
from tests.http_api_fixture import PublicHttpTestCase


class LotMovementsHttpTests(PublicHttpTestCase):
    endpoint = "/library/lots"

    def review(self, fields):
        return self.client.post(self.endpoint + "/review", data=fields,
                                headers=self._csrf_headers(self.client, self.endpoint))

    def confirm(self, preview):
        token = BeautifulSoup(preview.data, "html.parser").select_one('input[name="confirmation"]')["value"]
        return self.client.post(self.endpoint + "/confirm", data={"confirmation": token},
                                headers=self._csrf_headers(self.client, self.endpoint))

    def test_confirmed_receipt_and_split_keep_one_exact_calculated_ancestry(self):
        objects = ObjectStore(app.config["DOCUMENT_ROOT"])
        pallet, scrap, box = [objects.create({"name": name, "type": "item"}, "owner")["object_id"]
                              for name in ("Test Palette", "Test Schrott", "Test Kiste")]
        library = LibraryStore(app.config["DOCUMENT_ROOT"])
        preview = self.review({"operation": "receipt", "lot": pallet, "ordered": "100", "delivered": "100"})
        self.assertEqual(200, preview.status_code)
        self.assertNotIn("lot_provenance", library._read())
        self.assertEqual(303, self.confirm(preview).status_code)
        request_data = {"operation": "split", "lot": pallet, "target_a": scrap, "weight_a": "60",
                        "target_b": box, "weight_b": ""}
        review = self.review(request_data)
        self.assertEqual(200, review.status_code)
        self.assertIn("40 kg", review.get_data(as_text=True))
        self.assertIn("Berechnet", review.get_data(as_text=True))
        self.assertEqual(1, len(library._read()["lot_provenance"]["events"]))
        self.assertEqual(303, self.confirm(review).status_code)
        self.assertEqual(303, self.confirm(review).status_code)
        self.assertEqual(2, len(library._read()["lot_provenance"]["events"]))
        lot = LotMovementLog(library).describe(box)
        self.assertEqual((40_000, "calculated"), (lot["mass"]["grams"], lot["mass"]["provenance"]))
        self.assertEqual((pallet,), lot["upstream"])
        self.assertEqual(3, len(objects.objects("Test")))
        page = self.client.get(self.endpoint, query_string={"lot": box})
        self.assertIn("Berechnet", page.get_data(as_text=True))
        self.assertIn("no-store", page.headers["Cache-Control"])

    def test_non_admin_cannot_read_or_review(self):
        self._register(self.client, "viewer-lot")
        viewer = app.test_client()
        self._login(viewer, "viewer-lot")
        self.assertEqual(403, viewer.get(self.endpoint).status_code)
        # Reuse an ordinary public logged-in page only to obtain a valid CSRF token.
        headers = self._csrf_headers(viewer, "/library")
        self.assertEqual(403, viewer.post(self.endpoint + "/review", data={"operation": "receipt"}, headers=headers).status_code)
        self.assertEqual(302, app.test_client().get(self.endpoint).status_code)
