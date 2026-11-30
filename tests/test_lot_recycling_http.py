"""Existing recycler/contact and file records through the live lot HTTP workflow."""

from pathlib import Path

from bs4 import BeautifulSoup

from app import app
from app.contact_store import ContactStore
from app.document_store import DocumentStore
from app.library.lot_movements import LotMovementLog
from app.library.store import LibraryStore
from app.object_store import ObjectStore
from tests.http_api_fixture import PublicHttpTestCase


class LotRecyclingHttpTests(PublicHttpTestCase):
    path = "/library/lots/recycling"

    def test_explicit_recycler_evidence_keeps_mass_and_rechecks_associations(self):
        root = Path(app.config["DOCUMENT_ROOT"])
        root.mkdir(parents=True, exist_ok=True)
        catalog = DocumentStore(root)
        objects, contacts = ObjectStore(root), ContactStore(root)
        lot = objects.create({"type": "item", "name": "Metall Los"}, "owner")["object_id"]
        recycler = contacts.upsert({"display_name": "Test Recycler"}, "owner")["contact_id"]
        private = contacts.upsert({"display_name": "Privater Betrieb"}, "someone")["contact_id"]
        doc = catalog.create_document_at("Abgabe-Test.txt", b"Generated test receipt", "owner")["document_id"]
        other = catalog.create_document_at("Unverknuepft.txt", b"Other test receipt", "owner")["document_id"]
        objects.attach_document(lot, doc, "owner")
        headers = self._csrf_headers(self.client, "/library/lots")
        receipt = self.client.post("/library/lots/review", headers=headers, data={
            "operation": "receipt", "lot": lot, "ordered": "60", "delivered": "60",
        })
        self.assertEqual(303, self.confirm("/library/lots/confirm", receipt, headers).status_code)
        page = self.client.get(self.path, query_string={"lot": lot})
        self.assertEqual(200, page.status_code)
        self.assertIn(b"Test Recycler", page.data)
        self.assertNotIn(b"Privater Betrieb", page.data)
        self.assertNotIn(b"Unverknuepft", page.data)
        fields = {"lot": lot, "contact": recycler, "document": doc}
        self.assertEqual(400, self.client.post(self.path + "/review", headers=headers,
                                               data={**fields, "contact": private}).status_code)
        self.assertEqual(400, self.client.post(self.path + "/review", headers=headers,
                                               data={**fields, "document": other}).status_code)
        preview = self.client.post(self.path + "/review", headers=headers, data=fields)
        self.assertEqual(200, preview.status_code)
        log = LotMovementLog(LibraryStore(root))
        self.assertIsNone(log.describe(lot)["recycling_receipt"])
        objects.detach_document(lot, doc, "owner")
        self.assertEqual(409, self.confirm(self.path + "/confirm", preview, headers).status_code)
        objects.attach_document(lot, doc, "owner")
        fresh = self.client.post(self.path + "/review", headers=headers, data=fields)
        for _ in range(2):
            self.assertEqual(303, self.confirm(self.path + "/confirm", fresh, headers).status_code)
        result = log.describe(lot)
        self.assertEqual(60000, result["mass"]["grams"])
        self.assertEqual((recycler, doc), (result["recycling_receipt"]["contact_id"],
                                          result["recycling_receipt"]["document_id"]))
        self.assertIsNone(result["assigned_location"])
        self.assertEqual(2, len(LibraryStore(root)._read()["lot_provenance"]["events"]))
        stored = self.client.get(self.path, query_string={"lot": lot})
        self.assertIn(b"Abgabe dokumentiert", stored.data)
        self.assertIn("no-store", stored.headers["Cache-Control"])

    def test_scanner_removal_and_handoff_leave_only_the_40_kg_sibling_on_hand(self):
        root = Path(app.config["DOCUMENT_ROOT"])
        root.mkdir(parents=True, exist_ok=True)
        objects, contacts = ObjectStore(root), ContactStore(root)
        pallet, scrap, rest = [objects.create({"type": "item", "name": label}, "owner")["object_id"]
                               for label in ("Palette", "Verwertung", "Rest")]
        recycler = contacts.upsert({"display_name": "Test Recycler"}, "owner")["contact_id"]
        library = LibraryStore(root)
        shelf = library.create_location("Abholregal", "owner")["location_id"]
        headers = self._csrf_headers(self.client, "/library/lots")

        def move(mode):
            return self.client.post("/library/scan", headers=headers,
                                    json={"code": scrap, "mode": mode, "target": shelf})

        for operation in ({"operation": "receipt", "lot": pallet, "ordered": "100", "delivered": "100"},
                          {"operation": "split", "lot": pallet, "target_a": scrap, "weight_a": "60",
                           "target_b": rest, "weight_b": ""}):
            preview = self.client.post("/library/lots/review", headers=headers, data=operation)
            self.assertEqual(303, self.confirm("/library/lots/confirm", preview, headers).status_code)
        self.assertEqual(200, move("einlagern").status_code)
        fields = {"lot": scrap, "contact": recycler}
        path = self.path + "/pickup"
        self.assertEqual(409, self.client.post(path + "/review", headers=headers, data=fields).status_code)
        self.assertEqual(200, move("entnehmen").status_code)
        log = LotMovementLog(library)
        self.assertEqual(100_000, log.describe(pallet)["balance"]["on_hand"])
        stale = self.client.post(path + "/review", headers=headers, data=fields)
        self.assertEqual(200, move("einlagern").status_code)
        self.assertEqual(200, move("entnehmen").status_code)
        self.assertEqual(409, self.confirm(path + "/confirm", stale, headers).status_code)
        reviewed = self.client.post(path + "/review", headers=headers, data=fields)
        for _ in range(2):
            self.assertEqual(303, self.confirm(path + "/confirm", reviewed, headers).status_code)
        self.assertIsNone(library.assignment(scrap))
        self.assertEqual("", objects.object(scrap)["location"])
        self.assertEqual((40_000, 60_000, True), tuple(log.describe(pallet)["balance"].values()))
        self.assertEqual((pallet,), log.describe(scrap)["upstream"])
        self.assertEqual(400, move("einlagern").status_code)
        self.assertIsNone(library.assignment(scrap))
        doc = DocumentStore(root).create_document_at("Nachgereicht.txt", b"Late receipt", "owner")["document_id"]
        objects.attach_document(scrap, doc, "owner")
        evidence = self.client.post(self.path + "/review", headers=headers, data={**fields, "document": doc})
        self.assertEqual(303, self.confirm(self.path + "/confirm", evidence, headers).status_code)
        self.assertEqual((40_000, 60_000, True), tuple(log.describe(pallet)["balance"].values()))
        all_events = library._read()["lot_provenance"]["events"].values()
        self.assertEqual(1, sum(row["kind"] == "recycling-handoff" for row in all_events))

        return_path = self.path + "/return"
        return_fields = {"lot": scrap, "reason": "returned_for_processing"}
        self.assertEqual(409, self.client.post(return_path + "/review", headers=headers,
                                               data={**return_fields, "reason": "unbekannt"}).status_code)
        review_return = self.client.post(return_path + "/review", headers=headers, data=return_fields)
        other_return = self.client.post(return_path + "/review", headers=headers, data=return_fields)
        self.assertEqual(200, review_return.status_code)
        self.assertEqual(40_000, log.describe(pallet)["balance"]["on_hand"])
        self.assertEqual(303, self.confirm(return_path + "/confirm", review_return, headers).status_code)
        self.assertEqual(409, self.confirm(return_path + "/confirm", other_return, headers).status_code)
        self.assertEqual(200, move("einlagern").status_code)
        self.assertEqual(303, self.confirm(return_path + "/confirm", review_return, headers).status_code)
        result = log.describe(scrap)
        self.assertEqual((100_000, 0, True), tuple(log.describe(pallet)["balance"].values()))
        self.assertEqual(shelf, result["assigned_location"]["id"])
        self.assertEqual(1, len(result["returns"]))
        self.assertEqual("recycling-handoff", result["returns"][0]["departure"]["kind"])
        self.assertIsNotNone(result["recycling_receipt"])
        page = self.client.get("/library/lots", query_string={"lot": scrap}).get_data(as_text=True)
        self.assertIn("Zur Nachbearbeitung zurück", page)

    def test_device_agnostic_entry_returns_to_lot_selection(self):
        for path in (self.path, self.path + "/pickup"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(302, response.status_code)
                self.assertTrue(response.location.endswith("/library/lots"))
                self.assertEqual(200, self.client.get(response.location).status_code)
                self.assertEqual(404, self.client.get(path, query_string={"lot": "does-not-exist"}).status_code)
        self.assertNotIn("lot_provenance", LibraryStore(app.config["DOCUMENT_ROOT"])._read())

    def confirm(self, path, preview, headers):
        token = BeautifulSoup(preview.data, "html.parser").select_one('[name="confirmation"]')["value"]
        return self.client.post(path, headers=headers, data={"confirmation": token})
