"""One physical lot can have multiple independently evidenced recycler visits."""

from datetime import datetime
from pathlib import Path
from uuid import uuid4

from bs4 import BeautifulSoup

from app import app
from app.contact_store import ContactStore
from app.document_store import DocumentStore
from app.library.lot_mass_balance import Mass
from app.library.lot_movements import LotMovementLog, RETURN_REASONS
from app.library.store import LibraryStore
from app.object_store import ObjectStore
from tests.http_api_fixture import PublicHttpTestCase


class LotHandoffFinanceHttpTest(PublicHttpTestCase):
    def test_return_and_second_visit_keep_separate_document_amounts(self):
        root = Path(app.config["DOCUMENT_ROOT"])
        objects, contacts, catalog = ObjectStore(root), ContactStore(root), DocumentStore(root)
        pallet, scrap, remainder = (objects.create({"type": "item", "name": label}, "owner")["object_id"]
                                    for label in ("Palette", "Schrott", "Rest"))
        first, second = (contacts.upsert({"display_name": label}, "owner")["contact_id"]
                         for label in ("Verwerter A", "Verwerter B"))
        store = LibraryStore(root)
        movement = LotMovementLog(store)
        at = datetime.fromisoformat("2026-12-01T10:00:00+00:00")
        movement.confirm_receipt(str(uuid4()), pallet, Mass(100_000, "entered", "order"),
                                 Mass(100_000, "weighed", "scale"), actor="owner", at=at)
        outputs = ((scrap, Mass(60_000, "weighed", "scrap-scale")), (remainder, None))
        _, revision = movement.preview_split(pallet, outputs, actor="owner", at=at)
        movement.confirm_split(str(uuid4()), pallet, outputs, actor="owner", at=at, expected=revision)
        self.assertEqual(40_000, movement.describe(remainder)["mass"]["grams"])

        def handoff(lot, receiver, time):
            identifier = str(uuid4())
            movement.confirm_handoff(identifier, lot, receiver, actor="owner", at=datetime.fromisoformat(time),
                                     expected=movement.preview_handoff(lot, receiver))
            return identifier

        a = handoff(scrap, first, "2026-12-01T11:00:00+00:00")
        movement.confirm_return(str(uuid4()), scrap, actor="owner", at=datetime.fromisoformat("2026-12-02T09:00:00+00:00"),
                                reason=next(iter(RETURN_REASONS)), expected_handoff=a)
        b = handoff(scrap, second, "2026-12-03T11:00:00+00:00")
        outside = handoff(remainder, second, "2026-12-03T11:00:00+00:00")
        before_stock = store._read()
        path = f"/library/lots/evidence/{scrap}"
        headers = self._csrf_headers(self.client, path)

        def document(name):
            ref = catalog.create_document_at(name + ".txt", name.encode(), "owner")["document_id"]
            objects.attach_document(scrap, ref, "owner")
            return ref

        def submit(ref, category, amount, departure):
            return self.client.post(path + "/cost/review", headers=headers, data={
                "document": ref, "category": category, "amount": amount, "whole": "yes", "handoff": departure,
            })

        cost, proceeds, whole_lot = (document(name) for name in ("Kosten A", "Erlös B", "Nur Los"))
        foreign = submit(cost, "processing", "19,00", outside)
        self.assertEqual(400, foreign.status_code)
        self.assertEqual(400, submit(cost, "procurement", "19,00", a).status_code)
        for ref, category, amount, departure in (
            (cost, "processing", "19,00", a),
            (proceeds, "recycler_proceeds", "110,00", b),
            (whole_lot, "processing", "7,00", ""),
        ):
            preview = submit(ref, category, amount, departure)
            self.assertEqual(200, preview.status_code)
            token = BeautifulSoup(preview.data, "html.parser").select_one('input[name="confirmation"]')["value"]
            self.assertEqual(303, self.client.post(path + "/cost/confirm", headers=headers,
                                                   data={"confirmation": token}).status_code)

        attempted_move = submit(cost, "processing", "19,00", b)
        self.assertEqual(200, attempted_move.status_code)
        move_token = BeautifulSoup(attempted_move.data, "html.parser").select_one('input[name="confirmation"]')["value"]
        self.assertEqual(409, self.client.post(path + "/cost/confirm", headers=headers,
                                               data={"confirmation": move_token}).status_code)
        self.assertEqual(before_stock, store._read(), "Financial evidence must not alter stock movement records")
        page = BeautifulSoup(self.client.get(path).data, "html.parser")
        visits = {row["data-handoff-id"]: row for row in page.select("#lot-recycling-handoffs tbody tr")}
        self.assertEqual({a, b}, set(visits))
        self.assertIn("Verwerter A", visits[a].th.text)
        self.assertIn("zurückgenommen", visits[a].th.text)
        self.assertIn("Verwerter B", visits[b].th.text)
        self.assertEqual(["19,00 €", "Offen", "Kein Nachweis je Besuch"],
                         [cell.get_text(strip=True) for cell in visits[a].select("td")])
        self.assertEqual(["Offen", "110,00 €", "Kein Nachweis je Besuch"],
                         [cell.get_text(strip=True) for cell in visits[b].select("td")])
        self.assertEqual("26,00 €", page.select_one("#lot-costs-total").get_text(strip=True))
        self.assertIn("1 Verwertungsbeleg", page.select_one("#lot-recycling-unallocated").get_text(strip=True))
        objects.detach_document(scrap, cost, "owner")
        changed = BeautifulSoup(self.client.get(path).data, "html.parser")
        self.assertEqual("Offen", changed.select_one(f'[data-handoff-id="{a}"] td').get_text(strip=True))
