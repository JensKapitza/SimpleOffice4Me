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

    def confirm(self, path, preview, headers):
        token = BeautifulSoup(preview.data, "html.parser").select_one('[name="confirmation"]')["value"]
        return self.client.post(path, headers=headers, data={"confirmation": token})
