"""One physical lot can have multiple independently evidenced recycler visits."""

from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from bs4 import BeautifulSoup

from app import app
from app.contact_store import ContactStore
from app.document_store import DocumentStore
from app.library.lot_mass_balance import Mass
from app.library.lot_movements import LotMovementLog, RETURN_REASONS
from app.library.store import LibraryStore
from app.object_store import ObjectStore
from app.project_store import ProjectStore
from app.todo_store import TodoStore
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
        self.assertEqual(["19,00 €", "Offen", "Kein Nachweis je Besuch", "Offen"],
                         [cell.get_text(strip=True) for cell in visits[a].select("td")])
        self.assertEqual(["Offen", "110,00 €", "Kein Nachweis je Besuch", "Offen"],
                         [cell.get_text(strip=True) for cell in visits[b].select("td")])
        self.assertEqual("26,00 €", page.select_one("#lot-costs-total").get_text(strip=True))
        self.assertIn("1 Verwertungsbeleg", page.select_one("#lot-recycling-unallocated").get_text(strip=True))
        extra_cost = submit(document("Kosten B"), "processing", "10,00", b)
        self.assertEqual(200, extra_cost.status_code)
        cost_token = BeautifulSoup(extra_cost.data, "html.parser").select_one('input[name="confirmation"]')["value"]
        self.assertEqual(303, self.client.post(path + "/cost/confirm", headers=headers,
                                               data={"confirmation": cost_token}).status_code)
        project = ProjectStore(root).create_project({"title": "Synthetic recycler visit"}, "owner")["project_id"]
        todo = TodoStore(root)
        task = todo.add("Synthetic sorting", "owner", {"project_id": project})["id"]
        entry = todo.book_time(task, 30, "private fixture note", "owner", "2026-12-03")
        other_entry = todo.book_time(task, 60, "", "owner", "2026-12-04")
        labor_path = "/library/lots/labor"
        fields = {"lot": scrap, "project": project, "task": task, "entry": entry["entry_id"], "rate": "30"}
        choose = BeautifulSoup(self.client.get(labor_path, query_string=fields).data, "html.parser")
        self.assertEqual({"", a, b}, {option["value"] for option in choose.select("#labor-handoff option")})
        self.assertEqual(400, self.client.post(labor_path + "/review", headers=headers,
                                               data={**fields, "handoff": outside}).status_code)

        def confirm_labor(values, departure):
            preview = self.client.post(labor_path + "/review", headers=headers,
                                       data={**values, "handoff": departure})
            self.assertEqual(200, preview.status_code)
            self.assertNotIn(b"private fixture note", preview.data)
            token = BeautifulSoup(preview.data, "html.parser").select_one('input[name="confirmation"]')["value"]
            return self.client.post(labor_path + "/confirm", headers=headers, data={"confirmation": token})

        self.assertEqual(303, confirm_labor(fields, b).status_code)
        self.assertEqual(409, confirm_labor(fields, a).status_code)
        self.assertEqual(303, confirm_labor({**fields, "entry": other_entry["entry_id"]}, "").status_code)
        verified = BeautifulSoup(self.client.get(path).data, "html.parser")
        self.assertEqual(["10,00 €", "110,00 €", "15,00 €", "85,00 €"],
                         [cell.get_text(strip=True) for cell in verified.select(f'[data-handoff-id="{b}"] td')])
        self.assertEqual("45,00 €", verified.select_one("#lot-labor").get_text(strip=True))
        self.assertEqual("Kein Nachweis je Besuch",
                         verified.select(f'[data-handoff-id="{a}"] td')[2].get_text(strip=True))

        todo.update(task, {"time_entries": [{**entry, "minutes": 45}, other_entry]}, "owner")
        not_ready = BeautifulSoup(self.client.get(path).data, "html.parser")
        self.assertEqual("Offen", not_ready.select(f'[data-handoff-id="{b}"] td')[-1].get_text(strip=True))
        correction = self.client.post(labor_path + "/review", headers=headers,
                                      data={"operation": "correct", "entry": entry["entry_id"], "lot": scrap})
        self.assertEqual(200, correction.status_code)
        token = BeautifulSoup(correction.data, "html.parser").select_one('input[name="confirmation"]')["value"]
        self.assertEqual(303, self.client.post(labor_path + "/confirm", headers=headers,
                                               data={"confirmation": token}).status_code)
        recalculated = BeautifulSoup(self.client.get(path).data, "html.parser")
        self.assertEqual(["22,50 €", "77,50 €"],
                         [cell.get_text(strip=True) for cell in recalculated.select(f'[data-handoff-id="{b}"] td')[-2:]])

        report_path = "/library/lots/evidence/recyclers"
        third_lot = objects.create({"type": "item", "name": "Privater Posten"}, "owner")["object_id"]
        hidden = contacts.upsert({"display_name": "Privater Verwerter"}, "other")["contact_id"]
        movement.confirm_receipt(str(uuid4()), third_lot, Mass(5_000, "entered", "private-order"),
                                 Mass(5_000, "weighed", "private-scale"), actor="owner", at=at)
        hidden_handoff = handoff(third_lot, hidden, "2026-12-03T11:00:00+00:00")
        same_label = contacts.upsert({"display_name": "Verwerter B", "email": "same-label@example.test"}, "owner")["contact_id"]
        other_lot = objects.create({"type": "item", "name": "Anderer Betrieb"}, "owner")["object_id"]
        movement.confirm_receipt(str(uuid4()), other_lot, Mass(5_000, "entered", "other-order"),
                                 Mass(5_000, "weighed", "other-scale"), actor="owner", at=at)
        same_label_handoff = handoff(other_lot, same_label, "2026-12-03T11:00:00+00:00")
        filters = {"first": "2026-12-01", "last": "2026-12-03"}
        report = self.client.get(report_path, query_string=filters)
        self.assertEqual((200, "private, no-store"), (report.status_code, report.headers["Cache-Control"]))
        self.assertNotIn(hidden_handoff.encode(), report.data)
        self.assertNotIn(b"Privater Verwerter", report.data)
        kind = BeautifulSoup(report.data, "html.parser")
        groups = {item["data-recycler-id"]: item for item in kind.select("[data-recycler-id]")}
        self.assertEqual({first, second, same_label}, set(groups))
        self.assertIn("1 von 2", groups[second].select_one("[data-recycler-coverage]").text)
        self.assertIn("0 von 1", groups[same_label].select_one("[data-recycler-coverage]").text)
        self.assertNotIn(same_label_handoff, str(groups[second]))
        self.assertIn("77,50 €", groups[second].select_one("[data-recycler-subtotal]").text)
        self.assertEqual({b, outside}, {item["data-handoff-id"] for item in groups[second].select("[data-handoff-id]")})
        self.assertIn("zurückgenommen", groups[first].select_one("th[scope=row]").text)
        names = self.client.get(report_path, query_string={**filters, "q": " vErWeRtEr b "})
        parsed = BeautifulSoup(names.data, "html.parser")
        self.assertEqual({second, same_label},
                         {row["data-recycler-id"] for row in parsed.select("[data-recycler-id]")})
        self.assertEqual("vErWeRtEr b", parsed.select_one("#recycler-name")["value"])
        only_second = next(section for section in parsed.select("[data-recycler-id]")
                           if section["data-recycler-id"] == second)
        drill = BeautifulSoup(self.client.get(only_second.select_one("h2 a")["href"]).data, "html.parser")
        self.assertEqual([second], [row["data-recycler-id"] for row in drill.select("[data-recycler-id]")])
        self.assertIn("Wieder alle passenden Verwerter anzeigen", drill.get_text())
        private_search = self.client.get(report_path, query_string={**filters, "q": "Privater Verwerter"})
        self.assertNotIn(hidden_handoff.encode(), private_search.data)
        self.assertIn("Keine sichtbaren Übergaben", private_search.get_data(as_text=True))
        self.assertEqual(400, self.client.get(report_path, query_string={**filters, "q": "x" * 97}).status_code)
        with patch("app.library.lot_recycler_comparison_routes.MAX_VISITS", 1):
            self.assertEqual(400, self.client.get(report_path, query_string=filters).status_code)
            narrower = self.client.get(report_path, query_string={**filters, "q": "Verwerter A"})
            self.assertEqual(200, narrower.status_code)
            self.assertEqual([first], [row["data-recycler-id"] for row in
                                      BeautifulSoup(narrower.data, "html.parser").select("[data-recycler-id]")])
        selected = self.client.get(report_path, query_string={**filters, "first": "2026-12-03", "recipient": second})
        self.assertNotIn(a.encode(), selected.data)
        self.assertIn(outside.encode(), selected.data)
        self.assertEqual(400, self.client.get(report_path, query_string={**filters, "recipient": hidden}).status_code)
        self.assertEqual(400, self.client.get(report_path, query_string={**filters, "last": "2028-01-01"}).status_code)
        self._register(self.client, "recycler-report-viewer")
        viewer = app.test_client()
        self._login(viewer, "recycler-report-viewer")
        self.assertEqual(403, viewer.get(report_path, query_string=filters).status_code)

        objects.detach_document(scrap, cost, "owner")
        changed = BeautifulSoup(self.client.get(path).data, "html.parser")
        self.assertEqual("Offen", changed.select_one(f'[data-handoff-id="{a}"] td').get_text(strip=True))
