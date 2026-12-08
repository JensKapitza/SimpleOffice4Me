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

    def test_admin_can_find_exact_internal_case_without_putting_it_in_url_or_booking(self):
        objects = ObjectStore(app.config["DOCUMENT_ROOT"])
        store = LibraryStore(app.config["DOCUMENT_ROOT"])
        first, second, unrelated = [objects.create({"name": name, "type": "item"}, "owner")["object_id"]
                                    for name in ("Kiste A", "Kiste B", "Falscher Präfix")]
        for lot in (first, second, unrelated):
            self.assertEqual(303, self.confirm(self.review(
                {"operation": "receipt", "lot": lot, "ordered": "10", "delivered": "10"})).status_code)
            self.assertEqual(303, self.confirm(self.review({
                "operation": "incident", "lot": lot, "reason": "customer_report",
                "case_reference": "RMA-29" if lot != unrelated else "RMA-290",
            })).status_code)
        before = store._read()
        initial = BeautifulSoup(self.client.get(self.endpoint).data, "html.parser")
        target = initial.select_one('#lot-incident-query').find_parent("form")["action"].split("#")[0]
        headers = self._csrf_headers(self.client, self.endpoint)
        reply = self.client.post(target, headers=headers, data={"case_reference": " rma-29 "})
        self.assertEqual(200, reply.status_code)
        self.assertIn("no-store", reply.headers["Cache-Control"])
        self.assertEqual("no-referrer", reply.headers["Referrer-Policy"])
        self.assertNotIn("RMA-29", reply.get_data(as_text=True))
        result = BeautifulSoup(reply.data, "html.parser")
        links = result.select('ul[aria-label="Gefundene Prüfhinweise"] a')
        self.assertEqual(2, len(links))
        incidents = {row["lot_id"]: row["event_id"] for row in before["lot_provenance"]["events"].values()
                     if row["kind"] == "incident"}
        expected = {f"{self.endpoint}?lot={lot}&incident={incidents[lot]}#lot-event-{incidents[lot]}"
                    for lot in (first, second)}
        self.assertEqual(expected, {link["href"] for link in links})
        for link in links:
            url, row_id = link["href"].rsplit("#", 1)
            opened = self.client.get(url)
            self.assertEqual(200, opened.status_code)
            row = BeautifulSoup(opened.data, "html.parser").find(id=row_id)
            self.assertIn("Gesuchter Prüfhinweis", row.get_text())
            self.assertNotIn("RMA-29", url)
        for invalid in ("", "A" * 49, "Kunde Name", "<x>"):
            invalid_reply = self.client.post(target, headers=headers, data={"case_reference": invalid})
            self.assertEqual(400, invalid_reply.status_code)
        empty = self.client.post(target, headers=headers, data={"case_reference": "RMA"})
        self.assertIn("Kein zugänglicher Prüfhinweis", empty.get_data(as_text=True))
        self.assertEqual(before, store._read())
        self._register(self.client, "viewer")
        viewer = app.test_client()
        self._login(viewer, "viewer")
        denied = viewer.post(target, headers=self._csrf_headers(viewer, "/library"),
                             data={"case_reference": "RMA-29"})
        self.assertEqual(403, denied.status_code)
        self.assertNotIn("Kiste A", denied.get_data(as_text=True))
        self.assertEqual(403, viewer.get(links[0]["href"].split("#", 1)[0]).status_code)
        self.assertEqual(before, store._read())

    def test_case_search_continues_to_older_exact_incidents_without_leaking_case_reference(self):
        from datetime import datetime, timezone

        objects = ObjectStore(app.config["DOCUMENT_ROOT"])
        store = LibraryStore(app.config["DOCUMENT_ROOT"])
        lot = objects.create({"name": "Palette mit vielen Hinweisen", "type": "item"}, "owner")["object_id"]
        self.assertEqual(303, self.confirm(self.review(
            {"operation": "receipt", "lot": lot, "ordered": "10", "delivered": "10"})).status_code)
        ledger = LotMovementLog(store)
        instant = datetime(2026, 12, 3, 10, tzinfo=timezone.utc)
        for i in range(27):
            ledger.confirm_incident(f"report-{i:02}", lot, "damage", "HIDDEN-CASE-27",
                                    actor="owner", at=instant)
        ledger.confirm_incident("report-other", lot, "damage", "HIDDEN-CASE-270", actor="owner", at=instant)
        ledger.confirm_incident_review("first-review", lot, "report-00", "confirmed",
                                      actor="private-reviewer", at=instant, expected=None)
        ledger.confirm_incident_review("revised-review", lot, "report-00", "not_confirmed",
                                      actor="private-reviewer", at=instant, expected="first-review")
        before = store._read()
        target = self.endpoint + "/incidents/find"
        headers = self._csrf_headers(self.client, self.endpoint)
        first = self.client.post(target, headers=headers, data={"case_reference": "HIDDEN-CASE-27"})
        self.assertEqual(200, first.status_code)
        self.assertNotIn(b"HIDDEN-CASE-27", first.data)
        results = BeautifulSoup(first.data, "html.parser")
        self.assertEqual(25, len(results.select('ul[aria-label="Gefundene Prüfhinweise"] a')))
        form = results.select_one('input[name="after"]').find_parent("form")
        self.assertEqual("post", form["method"])
        self.assertNotIn("?", form["action"])
        second = self.client.post(form["action"].split("#", 1)[0], headers=headers,
                                  data={"after": form.find("input", {"name": "after"})["value"]})
        self.assertEqual(200, second.status_code)
        self.assertIn("no-store", second.headers["Cache-Control"])
        self.assertEqual("no-referrer", second.headers["Referrer-Policy"])
        self.assertNotIn(b"HIDDEN-CASE-27", second.data)
        results = BeautifulSoup(second.data, "html.parser")
        links = results.select('ul[aria-label="Gefundene Prüfhinweise"] a')
        self.assertEqual(["report-01", "report-00"], [a["href"].rsplit("#lot-event-", 1)[1] for a in links])
        badges = results.select('ul[aria-label="Gefundene Prüfhinweise"] .badge')
        self.assertEqual(["Noch ungeprüft", "Abweichung nicht bestätigt"], [b.get_text(strip=True) for b in badges])
        self.assertNotIn(b"private-reviewer", second.data)
        self.assertIsNone(results.select_one('input[name="after"]'))
        self.assertEqual(200, self.client.get(links[-1]["href"].split("#", 1)[0]).status_code)
        self.assertEqual(400, self.client.post(target, headers=headers,
                                             data={"after": "not-found"}).status_code)
        self._register(self.client, "viewer")
        viewer = app.test_client()
        self._login(viewer, "viewer")
        self.assertEqual(403, viewer.post(target, headers=self._csrf_headers(viewer, "/library"),
                                          data={"after": "report-02"}).status_code)
        self.assertEqual(before, store._read())

    def test_invoice_identical_ram_lines_link_to_distinct_original_pallets_without_booking(self):
        from pathlib import Path
        from uuid import uuid4

        from app.business_document_generation import _invoice_store_path
        from app.contact_store import ContactStore
        from app.document_store import atomic_json_write
        from app.einvoice_snapshot import _snapshot_path, build_snapshot, write_snapshot

        root = Path(app.config["DOCUMENT_ROOT"])
        objects, store = ObjectStore(root), LibraryStore(root)
        branches = {}
        for name in ("Ursprung Nord", "Ursprung Süd"):
            pallet, scrap, ram = [objects.create({"name": label, "type": "item"}, "owner")["object_id"]
                                  for label in (name, f"Schrott {name}", "RAM 8 GB")]
            for operation in ({"operation": "receipt", "lot": pallet, "ordered": "10", "delivered": "10"},
                              {"operation": "split", "lot": pallet, "target_a": scrap, "weight_a": "6",
                               "target_b": ram, "weight_b": ""}):
                preview = self.review(operation)
                self.assertEqual(200, preview.status_code)
                self.assertEqual(303, self.confirm(preview).status_code)
            branches[name] = ram
        contacts = ContactStore(root)
        customer = contacts.upsert({"display_name": "Ein Käufer"}, "owner")["contact_id"]
        invoice_id = uuid4().hex
        row = {"invoice_id": invoice_id, "invoice_number": "RAM-SYNTHETISCH", "contact_id": customer,
               "status": "open", "currency": "EUR", "document_id": "test-invoice-document",
               "issue_date": "2026-11-30", "due_date": "2026-12-14", "totals": {"gross": "142.80"},
               "buyer": {"name": "Ein Käufer"},
               "lines": [{"line_id": i, "object_id": lot, "description": "RAM 8 GB", "net_total": "40.00"}
                         for i, lot in enumerate([*branches.values(), ""], 1)]}
        row["einvoice_snapshot"] = write_snapshot(root, invoice_id, build_snapshot(row))
        canonical = _invoice_store_path(root, invoice_id)
        snapshot = _snapshot_path(root, invoice_id)
        atomic_json_write(canonical, row)
        endpoint = "/documents/business/invoices/" + invoice_id

        def links(client):
            detail = client.get(endpoint)
            self.assertEqual(200, detail.status_code)
            self.assertIn("no-store", detail.headers["Cache-Control"])
            html = BeautifulSoup(detail.data, "html.parser")
            return {a["data-invoice-lot-position"]: a["href"] for a in html.select("[data-invoice-lot-position]")}

        before = (canonical.read_bytes(), snapshot.read_bytes(), store._read())
        anchors = links(self.client)
        self.assertEqual({"1", "2"}, set(anchors))
        for index, (name, ram) in enumerate(branches.items(), 1):
            href = anchors[str(index)]
            self.assertEqual(f"/library/lots?lot={ram}&timeline=1#lot-chain-timeline", href)
            page = BeautifulSoup(self.client.get(href.split("#", 1)[0]).data, "html.parser")
            timeline = page.select_one("#lot-chain-timeline").text
            self.assertIn(name, timeline)
            self.assertNotIn(next(other for other in branches if other != name), timeline)
        self.assertEqual(before, (canonical.read_bytes(), snapshot.read_bytes(), store._read()))
        self._register(self.client, "ram-viewer")
        viewer = app.test_client()
        self._login(viewer, "ram-viewer")
        contacts.share(customer, ["ram-viewer"], "owner")
        self.assertEqual({}, links(viewer))
        self.assertEqual(403, viewer.get(anchors["1"].split("#", 1)[0]).status_code)
        # A mutable row that changed its association does not replace the frozen identity.
        row["lines"][0]["object_id"] = list(branches.values())[1]
        atomic_json_write(canonical, row)
        self.assertEqual({"2": anchors["2"]}, links(self.client))
        row["lines"][0]["object_id"] = list(branches.values())[0]
        row["status"] = "draft"
        atomic_json_write(canonical, row)
        self.assertEqual({}, links(self.client))
        row["status"] = "open"
        row["einvoice_snapshot"]["sha256"] = "0" * 64
        atomic_json_write(canonical, row)
        self.assertEqual({}, links(self.client))
        row.pop("einvoice_snapshot")
        atomic_json_write(canonical, row)
        self.assertEqual({}, links(self.client))
        self.assertEqual(before[1:], (snapshot.read_bytes(), store._read()))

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

    def test_reweighing_keeps_calculation_and_rejects_stale_preview(self):
        objects = ObjectStore(app.config["DOCUMENT_ROOT"])
        pallet, scrap, box = [objects.create({"name": name, "type": "item"}, "owner")["object_id"]
                              for name in ("Palette", "Schrott", "Kiste")]
        library = LibraryStore(app.config["DOCUMENT_ROOT"])
        self.assertEqual(303, self.confirm(self.review(
            {"operation": "receipt", "lot": pallet, "ordered": "100", "delivered": "100"})).status_code)
        self.assertEqual(303, self.confirm(self.review(
            {"operation": "split", "lot": pallet, "target_a": scrap, "weight_a": "60",
             "target_b": box, "weight_b": ""})).status_code)
        log = LotMovementLog(library)
        original = log.describe(box)["mass"]
        self.assertEqual(400, self.review({"operation": "measurement", "lot": scrap, "measured": "38"}).status_code)
        self.assertEqual(400, self.review({"operation": "measurement", "lot": box, "measured": "-1"}).status_code)
        review = self.review({"operation": "measurement", "lot": box, "measured": "38,5"})
        stale = self.review({"operation": "measurement", "lot": box, "measured": "39"})
        self.assertEqual(200, review.status_code)
        self.assertIn("-1,500 kg", review.get_data(as_text=True))
        self.assertEqual(original, log.describe(box)["mass"])
        token = BeautifulSoup(review.data, "html.parser").select_one('input[name="confirmation"]')["value"]
        unprotected = self.client.post(self.endpoint + "/confirm", data={"confirmation": token})
        self.assertGreaterEqual(unprotected.status_code, 400)
        self.assertEqual(303, self.confirm(review).status_code)
        self.assertEqual(303, self.confirm(review).status_code)
        self.assertEqual(409, self.confirm(stale).status_code)
        lot = log.describe(box)
        self.assertEqual((38500, "weighed"), (lot["mass"]["grams"], lot["mass"]["provenance"]))
        self.assertEqual((pallet,), lot["upstream"])
        self.assertEqual(1, len(lot["measurements"]))
        self.assertEqual(original, lot["measurements"][0]["previous"])
        page = self.client.get(self.endpoint, query_string={"lot": box}).get_data(as_text=True)
        for label in ("38,500 kg", "40 kg", "Berechnet", "Gewogen", "-1,500 kg", lot["measurements"][0]["at"]):
            self.assertIn(label, page)
        self.assertNotIn('id="lot-measured"', page)

    def test_existing_scanner_records_location_changes_without_changing_lot_origin(self):
        objects = ObjectStore(app.config["DOCUMENT_ROOT"])
        pallet, scrap, box, other = [objects.create({"name": name, "type": "item"}, "owner")["object_id"]
                                     for name in ("Ursprung", "Schrott", "Rest", "Kein Los")]
        library = LibraryStore(app.config["DOCUMENT_ROOT"])
        shelf_a = library.create_location("Regal A", "owner")["location_id"]
        shelf_b = library.create_location("Regal B", "owner")["location_id"]
        self.assertEqual(303, self.confirm(self.review(
            {"operation": "receipt", "lot": pallet, "ordered": "100", "delivered": "100"})).status_code)
        self.assertEqual(303, self.confirm(self.review(
            {"operation": "split", "lot": pallet, "target_a": scrap, "weight_a": "60",
             "target_b": box, "weight_b": ""})).status_code)
        headers = self._csrf_headers(self.client, self.endpoint)
        for obj, mode, target in (
            (box, "einlagern", shelf_a), (box, "einlagern", shelf_a), (box, "einlagern", shelf_b),
            (other, "einlagern", shelf_a), (box, "entnehmen", ""),
        ):
            response = self.client.post("/library/scan", json={"code": obj, "mode": mode, "target": target},
                                        headers=headers)
            self.assertEqual(200, response.status_code)
        lot = LotMovementLog(LibraryStore(app.config["DOCUMENT_ROOT"])).describe(box)
        movements = lot["location_events"]
        self.assertEqual([(None, shelf_a), (shelf_a, shelf_b), (shelf_b, None)], [
            ((row["from"] or {}).get("id"), (row["to"] or {}).get("id")) for row in movements
        ])
        self.assertTrue(all(row["actor"] == "owner" and row["at"] for row in movements))
        self.assertIsNone(lot["assigned_location"])
        self.assertEqual((pallet,), lot["upstream"])
        self.assertEqual(40_000, lot["mass"]["grams"])
        self.assertEqual(5, len(library._read()["lot_provenance"]["events"]))
        page = self.client.get(self.endpoint, query_string={"lot": box})
        history = BeautifulSoup(page.data, "html.parser").select_one("#lot-location-history").text
        self.assertIn("Regal A → Regal B", history)
        self.assertIn("Regal B → Nicht zugeordnet", history)

    def test_inventory_timeline_links_child_activity_and_paginates_without_reading_other_lots(self):
        objects = ObjectStore(app.config["DOCUMENT_ROOT"])
        pallet, scrap, box, unrelated = [objects.create({"name": name, "type": "item"}, "owner")["object_id"]
                                        for name in ("Ursprung Palette", "Schrott", "Rest Kiste", "Unabhängiges Los")]
        library = LibraryStore(app.config["DOCUMENT_ROOT"])
        shelf = library.create_location("Regal Test", "owner")["location_id"]
        for lot in (pallet, unrelated):
            self.assertEqual(303, self.confirm(self.review(
                {"operation": "receipt", "lot": lot, "ordered": "100", "delivered": "100"})).status_code)
        self.assertEqual(303, self.confirm(self.review(
            {"operation": "split", "lot": pallet, "target_a": scrap, "weight_a": "60",
             "target_b": box, "weight_b": ""})).status_code)
        headers = self._csrf_headers(self.client, self.endpoint)
        for i in range(20):
            mode, target = ("einlagern", shelf) if i % 2 == 0 else ("entnehmen", "")
            self.assertEqual(200, self.client.post("/library/scan", json={
                "code": box, "mode": mode, "target": target}, headers=headers).status_code)
        self.assertEqual(200, self.client.post("/library/scan", json={
            "code": scrap, "mode": "einlagern", "target": shelf}, headers=headers).status_code)
        before = library._read()
        normal = self.client.get(self.endpoint, query_string={"lot": pallet})
        page = BeautifulSoup(normal.data, "html.parser")
        self.assertIsNone(page.select_one("#lot-chain-timeline"))
        url = page.find("a", string="Ereigniskette mit Teillosen ansehen")["href"].split("#", 1)[0]
        page = BeautifulSoup(self.client.get(url).data, "html.parser").select_one("#lot-chain-timeline")
        self.assertEqual(20, len(page.select("tbody tr")))
        self.assertIn("Rest Kiste", page.text)
        self.assertIn("Regal Test", page.text)
        self.assertIn("owner", page.text)
        self.assertNotIn("Unabhängiges Los", page.text)
        older = page.find("a", string="Ältere Ereignisse")["href"].split("#", 1)[0]
        second = BeautifulSoup(self.client.get(older).data, "html.parser").select_one("#lot-chain-timeline")
        self.assertEqual(3, len(second.select("tbody tr")))
        self.assertIn("Wareneingang", second.text)
        self.assertIn("Teilung", second.text)

        child_response = self.client.get(self.endpoint, query_string={"lot": box, "timeline": 1})
        self.assertIn("no-store", child_response.headers["Cache-Control"])
        child = BeautifulSoup(child_response.data, "html.parser").select_one("#lot-chain-timeline")
        self.assertIn("Ursprung Palette", child.text)
        self.assertIn("Schrott", child.text)
        self.assertNotIn("Unabhängiges Los", child.text)
        self.assertEqual([row["data-event"] for row in page.select("tbody tr")],
                         [row["data-event"] for row in child.select("tbody tr")])
        child_older = child.find("a", string="Ältere Ereignisse")["href"].split("#", 1)[0]
        child_previous = BeautifulSoup(self.client.get(child_older).data, "html.parser").select_one("#lot-chain-timeline")
        self.assertEqual([row["data-event"] for row in second.select("tbody tr")],
                         [row["data-event"] for row in child_previous.select("tbody tr")])
        self.assertIn("Wareneingang", child_previous.text)
        ledger = LotMovementLog(library)
        self.assertEqual(40_000, ledger.describe(box, timeline_page=1)["balance"]["on_hand"])
        self.assertEqual(before, library._read())

    def test_confirmed_incident_is_visible_on_root_and_does_not_change_stock(self):
        objects = ObjectStore(app.config["DOCUMENT_ROOT"])
        pallet, scrap, box, other = (objects.create({"name": name, "type": "item"}, "owner")["object_id"]
                                    for name in ("Prüfpalette", "Verwertung", "Auffällige Kiste", "Normales Los"))
        library = LibraryStore(app.config["DOCUMENT_ROOT"])
        for lot in (pallet, other):
            self.assertEqual(303, self.confirm(self.review(
                {"operation": "receipt", "lot": lot, "ordered": "100", "delivered": "100"})).status_code)
        self.assertEqual(303, self.confirm(self.review(
            {"operation": "split", "lot": pallet, "target_a": scrap, "weight_a": "60",
             "target_b": box, "weight_b": ""})).status_code)
        case = {"operation": "incident", "lot": box, "reason": "customer_report", "case_reference": "RMA-004"}
        before = library._read()
        self.assertEqual(400, self.review({**case, "reason": "lost_for_certain"}).status_code)
        self.assertEqual(400, self.review({**case, "case_reference": "x" * 49}).status_code)
        self.assertEqual(400, self.review({**case, "case_reference": "test@example.org"}).status_code)
        preview = self.review(case)
        self.assertEqual(200, preview.status_code)
        self.assertIn("RMA-004", preview.get_data(as_text=True))
        self.assertEqual(before, library._read())
        self._register(self.client, "viewer-incident")
        viewer = app.test_client()
        self._login(viewer, "viewer-incident")
        viewer_headers = self._csrf_headers(viewer, "/library")
        self.assertEqual(403, viewer.post(self.endpoint + "/review", data=case, headers=viewer_headers).status_code)
        token = BeautifulSoup(preview.data, "html.parser").select_one('input[name="confirmation"]')["value"]
        self.assertEqual(403, viewer.post(self.endpoint + "/confirm", data={"confirmation": token},
                                         headers=viewer_headers).status_code)
        self.assertEqual(400, self.client.post(self.endpoint + "/confirm", data={"confirmation": token + "bad"},
                         headers=self._csrf_headers(self.client, self.endpoint)).status_code)
        self.assertEqual(before, library._read())

        confirmed = self.confirm(preview)
        self.assertEqual(303, confirmed.status_code)
        self.assertIn("timeline=1", confirmed.headers["Location"])
        self.assertEqual(303, self.confirm(preview).status_code)
        after = library._read()
        for key in ("lots", "edges"):
            self.assertEqual(before["lot_provenance"][key], after["lot_provenance"][key])
        self.assertEqual({key: value for key, value in before.items() if key != "lot_provenance"},
                         {key: value for key, value in after.items() if key != "lot_provenance"})
        event_id, = after["lot_provenance"]["events"].keys() - before["lot_provenance"]["events"].keys()
        self.assertEqual("owner", after["lot_provenance"]["events"][event_id]["actor"])
        for lot in (pallet, box):
            html = self.client.get(self.endpoint, query_string={"lot": lot, "timeline": 1})
            self.assertIn("no-store", html.headers["Cache-Control"])
            row = BeautifulSoup(html.data, "html.parser").select_one(f'[data-event="{event_id}"]')
            for label in ("Auffällige Kiste", "Kundenreklamation", "gemeldet, nicht bestätigt", "RMA-004", "owner"):
                self.assertIn(label, row.text)
        unrelated = self.client.get(self.endpoint, query_string={"lot": other, "timeline": 1})
        self.assertNotIn("RMA-004", unrelated.get_data(as_text=True))

    def test_incident_review_keeps_original_and_never_changes_inventory(self):
        objects = ObjectStore(app.config["DOCUMENT_ROOT"])
        pallet, scrap, box, other = (objects.create({"name": name, "type": "item"}, "owner")["object_id"]
                                    for name in ("Prüflos", "Schrott", "Prüfkiste", "Andere Lieferung"))
        library = LibraryStore(app.config["DOCUMENT_ROOT"])
        for lot in (pallet, other):
            self.assertEqual(303, self.confirm(self.review(
                {"operation": "receipt", "lot": lot, "ordered": "100", "delivered": "100"})).status_code)
        self.assertEqual(303, self.confirm(self.review(
            {"operation": "split", "lot": pallet, "target_a": scrap, "weight_a": "60",
             "target_b": box, "weight_b": ""})).status_code)
        report = {"operation": "incident", "lot": box, "reason": "missing_item", "case_reference": "CASE-TEST"}
        self.assertEqual(303, self.confirm(self.review(report)).status_code)
        before = library._read()
        original = next(row for row in before["lot_provenance"]["events"].values() if row["kind"] == "incident")
        incident = original["event_id"]
        fields = {"operation": "incident-review", "lot": box, "incident": incident, "outcome": "confirmed"}
        self.assertEqual(400, self.review({**fields, "lot": other}).status_code)
        self.assertEqual(400, self.review({**fields, "outcome": "auto_write_off"}).status_code)
        page = BeautifulSoup(self.client.get(self.endpoint, query_string={"lot": pallet, "events": "incidents"}).data,
                             "html.parser")
        form = page.select_one(f'[data-event="{incident}"] form')
        self.assertEqual(box, form.select_one('[name="lot"]')["value"])
        self.assertEqual(incident, form.select_one('[name="incident"]')["value"])
        unreviewed_link = page.find("a", string="Noch ungeprüft")["href"].split("#", 1)[0]
        open_page = BeautifulSoup(self.client.get(unreviewed_link).data, "html.parser")
        self.assertEqual("Noch ungeprüft", open_page.select_one('#lot-chain-timeline [aria-current="true"]').text.strip())
        self.assertIsNotNone(open_page.select_one(f'[data-event="{incident}"]'))
        first = self.review(fields)
        stale = self.review({**fields, "outcome": "undetermined"})
        self.assertEqual(200, first.status_code)
        self.assertIn("Abweichung festgestellt", first.get_data(as_text=True))
        self.assertEqual(before, library._read())
        self.assertEqual(303, self.confirm(first).status_code)
        self.assertEqual(303, self.confirm(first).status_code)
        self.assertEqual(409, self.confirm(stale).status_code)
        self.assertEqual(400, self.review(fields).status_code)
        fresh = self.review({**fields, "outcome": "not_confirmed"})
        self.assertEqual(200, fresh.status_code)
        self.assertIn("bisherige Befund", fresh.get_data(as_text=True))
        self.assertEqual(303, self.confirm(fresh).status_code)

        after = library._read()
        prior, final = before["lot_provenance"], after["lot_provenance"]
        self.assertEqual(original, final["events"][incident])
        self.assertEqual((prior["lots"], prior["edges"]), (final["lots"], final["edges"]))
        self.assertEqual({key: value for key, value in before.items() if key != "lot_provenance"},
                         {key: value for key, value in after.items() if key != "lot_provenance"})
        review_id = final["incident_review_heads"][incident]
        earlier = final["events"][review_id]["supersedes"]
        self.assertEqual({"confirmed", "not_confirmed"}, {final["events"][i]["outcome"] for i in (review_id, earlier)})
        no_open = self.client.get(unreviewed_link)
        self.assertIn("keine ungeprüften Hinweise", no_open.get_data(as_text=True))
        self.assertIsNone(BeautifulSoup(no_open.data, "html.parser").select_one(f'[data-event="{incident}"]'))
        html = self.client.get(self.endpoint, query_string={"lot": pallet, "events": "incidents"}).get_data(as_text=True)
        status = BeautifulSoup(html, "html.parser").select_one(f'[data-event="{incident}"]')
        self.assertIn("Abweichung nicht bestätigt", status.text)
        self.assertIn("CASE-TEST", status.text)
        self.assertIsNone(BeautifulSoup(html, "html.parser").select_one(f'[data-event="{earlier}"]'))
        full = self.client.get(self.endpoint, query_string={"lot": pallet, "timeline": 1})
        previous = BeautifulSoup(full.data, "html.parser").select_one(f'[data-event="{earlier}"]')
        self.assertIn("Abweichung festgestellt", previous.text)
        self.assertEqual(after, library._read())

    def test_incident_filter_paginates_before_limiting_and_keeps_delivery_scope(self):
        from datetime import datetime, timedelta, timezone
        from uuid import uuid4

        objects = ObjectStore(app.config["DOCUMENT_ROOT"])
        pallet, scrap, box, other = (objects.create({"name": name, "type": "item"}, "owner")["object_id"]
                                    for name in ("Prüflos", "Schrott", "Prüfkiste", "Andere Lieferung"))
        library = LibraryStore(app.config["DOCUMENT_ROOT"])
        for lot in (pallet, other):
            self.assertEqual(303, self.confirm(self.review(
                {"operation": "receipt", "lot": lot, "ordered": "100", "delivered": "100"})).status_code)
        self.assertEqual(303, self.confirm(self.review(
            {"operation": "split", "lot": pallet, "target_a": scrap, "weight_a": "60",
             "target_b": box, "weight_b": ""})).status_code)
        now = datetime.now(timezone.utc)
        log = LotMovementLog(library)
        for i in range(21):
            log.confirm_incident(str(uuid4()), box, "missing_item", f"CASE-{i:02}", actor="owner",
                                 at=now - timedelta(days=1, minutes=21-i))
        foreign = str(uuid4())
        log.confirm_incident(foreign, other, "damage", "CASE-FREMD", actor="owner", at=now)
        before = library._read()
        overview = BeautifulSoup(self.client.get(self.endpoint, query_string={"lot": box}).data, "html.parser")
        link = overview.find("a", string="Prüfhinweise dieser Lieferung ansehen")["href"].split("#", 1)[0]
        filtered_response = self.client.get(link)
        self.assertIn("no-store", filtered_response.headers["Cache-Control"])
        filtered = BeautifulSoup(filtered_response.data, "html.parser").select_one("#lot-chain-timeline")
        self.assertEqual(20, len(filtered.select("tbody tr")))
        self.assertEqual("Nur Prüfhinweise", filtered.select_one('[aria-current="true"]').text.strip())
        self.assertIn("21 Prüfhinweise", filtered.text)
        self.assertIn("CASE-20", filtered.text)
        self.assertNotIn("CASE-00", filtered.text)
        self.assertNotIn("CASE-FREMD", filtered.text)
        self.assertNotIn("Teilung", filtered.text)
        older = filtered.find("a", string="Ältere Ereignisse")["href"].split("#", 1)[0]
        second = BeautifulSoup(self.client.get(older).data, "html.parser").select_one("#lot-chain-timeline")
        self.assertEqual(1, len(second.select("tbody tr")))
        self.assertIn("CASE-00", second.text)
        case_response = self.client.post(self.endpoint + "/incidents/find", data={"case_reference": "CASE-00"},
                                         headers=self._csrf_headers(self.client, self.endpoint))
        self.assertEqual(200, case_response.status_code)
        match = BeautifulSoup(case_response.data, "html.parser").select_one('[aria-label="Gefundene Prüfhinweise"] a')
        direct, anchor = match["href"].rsplit("#", 1)
        self.assertNotIn("CASE-00", direct)
        opened = self.client.get(direct)
        self.assertEqual(200, opened.status_code)
        self.assertIn("no-store", opened.headers["Cache-Control"])
        self.assertEqual("no-referrer", opened.headers["Referrer-Policy"])
        chosen = BeautifulSoup(opened.data, "html.parser").find(id=anchor)
        self.assertIn("Gesuchter Prüfhinweis", chosen.text)
        self.assertIn("CASE-00", chosen.text)
        self.assertEqual(404, self.client.get(self.endpoint, query_string={"lot": box, "incident": foreign}).status_code)
        self.assertEqual(302, app.test_client().get(direct).status_code)

        self.assertIn("events=incidents", filtered.find("a", string="Prüflos")["href"])
        all_link = second.find("a", string="Alle Ereignisse")["href"].split("#", 1)[0]
        all_events = BeautifulSoup(self.client.get(all_link).data, "html.parser").select_one("#lot-chain-timeline")
        self.assertIn("23 Ereignisse", all_events.text)
        self.assertIn("Teilung", all_events.text)

        empty = objects.create({"name": "Keine Hinweise", "type": "item"}, "owner")["object_id"]
        self.assertEqual(303, self.confirm(self.review(
            {"operation": "receipt", "lot": empty, "ordered": "100", "delivered": "100"})).status_code)
        empty_before = library._read()
        html = self.client.get(self.endpoint, query_string={"lot": empty, "events": "incidents"})
        self.assertIn("keine Prüfhinweise erfasst", html.get_data(as_text=True))
        self.assertEqual(empty_before, library._read())
        self.assertEqual(before["lot_provenance"]["events"], {
            key: value for key, value in empty_before["lot_provenance"]["events"].items()
            if value.get("lot_id") != empty})
        self.assertEqual(302, app.test_client().get(link).status_code)

    def test_receipt_reconciliation_separates_supplier_and_warehouse_variance(self):
        objects = ObjectStore(app.config["DOCUMENT_ROOT"])
        pallet, scrap, rest = [objects.create({"name": name, "type": "item"}, "owner")["object_id"]
                               for name in ("Prüfpalette", "Verwertung", "Rest")]
        store = LibraryStore(app.config["DOCUMENT_ROOT"])
        self.assertEqual(303, self.confirm(self.review(
            {"operation": "receipt", "lot": pallet, "ordered": "103", "delivered": "100"})).status_code)
        self.assertEqual(303, self.confirm(self.review(
            {"operation": "split", "lot": pallet, "target_a": scrap, "weight_a": "60",
             "target_b": rest, "weight_b": ""})).status_code)
        ledger = LotMovementLog(store)
        deferred = ledger.describe(pallet)["reconciliation"]
        self.assertIsNone(deferred["within_tolerance"])
        page = self.client.get(self.endpoint, query_string={"lot": pallet})
        section = BeautifulSoup(page.data, "html.parser").select_one('[aria-labelledby="mass-reconciliation"]')
        self.assertIn("Noch nicht durch unabhängige Gewichte bestätigt", section.text)

        self.assertEqual(303, self.confirm(self.review(
            {"operation": "measurement", "lot": rest, "measured": "35"})).status_code)
        before = store._read()
        result = ledger.describe(pallet)["reconciliation"]
        self.assertEqual((100_000, 95_000, 5_000, False), (
            result["expected_grams"], result["received_grams"], result["difference_grams"], result["within_tolerance"]))
        page = self.client.get(self.endpoint, query_string={"lot": pallet})
        section = BeautifulSoup(page.data, "html.parser").select_one('[aria-labelledby="mass-reconciliation"]')
        for label in ("103 kg → 100 kg", "Differenz: 3 kg", "Innerhalb der Toleranz",
                      "100 kg → 95 kg", "Differenz: 5 kg", "Abweichung prüfen"):
            self.assertIn(label, section.text)
        self.assertEqual(before, store._read())

    def test_inventory_detail_links_only_the_exact_confirmed_lot_for_admin(self):
        objects = ObjectStore(app.config["DOCUMENT_ROOT"])
        pallet, other = (objects.create({"name": "Kiste", "type": "item"}, "owner")["object_id"]
                         for _ in range(2))
        library = LibraryStore(app.config["DOCUMENT_ROOT"])
        inventory_path = "/inventory/" + pallet
        initial = self.client.get(inventory_path)
        self.assertEqual(200, initial.status_code)
        self.assertIsNone(BeautifulSoup(initial.data, "html.parser").select_one("#inventory-lot-history"))
        self.assertEqual(303, self.confirm(self.review(
            {"operation": "receipt", "lot": pallet, "ordered": "100", "delivered": "100"})).status_code)
        before = library._read()
        exact = self.client.get(inventory_path)
        self.assertEqual(200, exact.status_code)
        history = BeautifulSoup(exact.data, "html.parser").select_one("#inventory-lot-history")
        for label, expected in (("Ereigniskette öffnen", "Wareneingang"),
                                ("Prüfhinweise ansehen", "keine Prüfhinweise erfasst")):
            url = history.find("a", string=label)["href"].split("#", 1)[0]
            self.assertIn("lot=" + pallet, url)
            self.assertNotIn(other, url)
            response = self.client.get(url)
            self.assertEqual(200, response.status_code)
            parsed = BeautifulSoup(response.data, "html.parser")
            self.assertIn(expected, parsed.select_one("#lot-chain-timeline").text)
            self.assertEqual(inventory_path + "#inventory-lot-history",
                             parsed.find("a", string="Inventarobjekt öffnen")["href"])
        namesake = self.client.get("/inventory/" + other)
        self.assertIsNone(BeautifulSoup(namesake.data, "html.parser").select_one("#inventory-lot-history"))
        self._register(self.client, "viewer-stock-history")
        viewer = app.test_client()
        self._login(viewer, "viewer-stock-history")
        item_page = viewer.get(inventory_path)
        self.assertEqual(200, item_page.status_code)
        self.assertIsNone(BeautifulSoup(item_page.data, "html.parser").select_one("#inventory-lot-history"))
        self.assertEqual(403, viewer.get(url).status_code)
        self.assertEqual(before, library._read())

    def test_named_pickers_keep_distinct_titles_numbers_and_optional_lot_number(self):
        objects = ObjectStore(app.config["DOCUMENT_ROOT"])
        source = objects.create({"name": "Bücherpalette", "type": "item",
                                 "fields": {"Losnummer": "PALETTE-42"}}, "owner")
        a = objects.create({"name": "Bildung", "type": "book", "identifier": "9783161484100"}, "owner")
        b = objects.create({"name": "Bildung", "type": "book",
                            "fields": {"Chargennummer": "BUCH-7"}}, "owner")
        library = LibraryStore(app.config["DOCUMENT_ROOT"])
        before = library._read()
        response = self.client.get(self.endpoint, query_string={
            "lot": source["object_id"], "target_a": a["object_id"], "target_b": b["object_id"],
        })
        page = BeautifulSoup(response.data, "html.parser")
        for selector, item, expected in (
            ("#split-lot", source, f"Bücherpalette · #{source['sequence_id']} · Los PALETTE-42"),
            ("#split-target-a", a, f"Bildung · #{a['sequence_id']}"),
            ("#split-target-b", b, f"Bildung · #{b['sequence_id']} · Los BUCH-7"),
        ):
            option = page.select_one(selector + " option[selected]")
            self.assertEqual(expected, option.get_text(strip=True))
            self.assertEqual(item["object_id"], option["value"])
        self.assertIn("Los PALETTE-42", page.select_one("h1").get_text())
        self.assertNotIn("9783161484100", page.select_one("#split-target-a").get_text())
        for query in ("BUCH-7", f"#{b['sequence_id']}"):
            search = self.client.get(self.endpoint, query_string={"q": query})
            self.assertIn("Los BUCH-7", search.get_data(as_text=True))
        results = BeautifulSoup(self.client.get(self.endpoint, query_string={"q": "Bildung"}).data, "html.parser")
        for action in ("Herkunft anzeigen", "Für Wareneingang auswählen", "Als Ziel A auswählen", "Als Ziel B auswählen"):
            names = {link["aria-label"] for link in results.select(f'a[aria-label^="{action}:"]')}
            self.assertEqual({f"{action}: Bildung · #{a['sequence_id']}",
                              f"{action}: Bildung · #{b['sequence_id']} · Los BUCH-7"}, names)
        self.assertEqual(before, library._read())

    def test_invalid_split_keeps_selected_source_and_targets_without_booking(self):
        objects = ObjectStore(app.config["DOCUMENT_ROOT"])
        source, a, b = [objects.create({"name": name, "type": "item"}, "owner")["object_id"]
                        for name in ("Palette", "Ziel A", "Ziel B")]
        library = LibraryStore(app.config["DOCUMENT_ROOT"])
        self.assertEqual(303, self.confirm(self.review(
            {"operation": "receipt", "lot": source, "ordered": "10", "delivered": "10"})).status_code)
        before = library._read()
        response = self.review({"operation": "split", "lot": source, "target_a": a,
                                "target_b": b, "weight_a": "invalid", "weight_b": "2"})
        self.assertEqual(400, response.status_code)
        page = BeautifulSoup(response.data, "html.parser")
        for selector, expected in (("#split-lot", source), ("#split-target-a", a), ("#split-target-b", b)):
            self.assertEqual(expected, page.select_one(selector + " option[selected]")["value"])
        self.assertIsNone(page.select_one('input[name="confirmation"]'))
        self.assertEqual(before, library._read())

    def test_inventory_search_prefills_late_objects_without_booking(self):
        objects = ObjectStore(app.config["DOCUMENT_ROOT"])
        created = [objects.create({"name": f"Inventurregal {i:03}", "type": "item"}, "owner")
                   for i in range(122)]
        library = LibraryStore(app.config["DOCUMENT_ROOT"])
        page = BeautifulSoup(self.client.get(self.endpoint).data, "html.parser")
        initial = {option["value"] for option in page.select("#find-lot option[value]:not([value=''])")}
        late = [item for item in created if item["object_id"] not in initial]
        self.assertGreaterEqual(len(late), 2)
        source, target = late[:2]
        response = self.client.get(self.endpoint, query_string={"q": source["name"].upper()})
        self.assertEqual(200, response.status_code)
        self.assertIn("no-store", response.headers["Cache-Control"])
        page = BeautifulSoup(response.data, "html.parser")
        self.assertEqual([source["object_id"]], [option["value"] for option in page.select(
            "#find-lot option[value]:not([value=''])")])
        pick = page.select_one('a[aria-label^="Für Wareneingang auswählen:"]')["href"]
        selected = self.client.get(pick.split("#", 1)[0])
        self.assertEqual(source["object_id"], BeautifulSoup(selected.data, "html.parser")
                         .select_one("#receipt-lot option[selected]")["value"])

        response = self.client.get(self.endpoint, query_string={
            "q": target["display_id"], "receipt": source["object_id"]})
        page = BeautifulSoup(response.data, "html.parser")
        hit = page.select_one('a[aria-label^="Als Ziel B auswählen:"]')["href"]
        selected = BeautifulSoup(self.client.get(hit.split("#", 1)[0]).data, "html.parser")
        self.assertEqual(source["object_id"], selected.select_one("#receipt-lot option[selected]")["value"])
        self.assertEqual(target["object_id"], selected.select_one("#split-target-b option[selected]")["value"])
        self.assertNotIn("lot_provenance", library._read())
        many = self.client.get(self.endpoint, query_string={"q": "Inventurregal"}).get_data(as_text=True)
        self.assertIn("Die ersten 25 Treffer", many)
        missing = self.client.get(self.endpoint, query_string={"q": "unbekanntes Suchwort"})
        self.assertIn("Keine passenden Inventarobjekte", missing.get_data(as_text=True))

    def test_non_admin_cannot_read_or_review(self):
        self._register(self.client, "viewer-lot")
        viewer = app.test_client()
        self._login(viewer, "viewer-lot")
        self.assertEqual(403, viewer.get(self.endpoint).status_code)
        self.assertEqual(403, viewer.get(self.endpoint, query_string={"q": "Inventur"}).status_code)
        self.assertEqual(403, viewer.get(self.endpoint, query_string={"timeline": 1}).status_code)
        # Reuse an ordinary public logged-in page only to obtain a valid CSRF token.
        headers = self._csrf_headers(viewer, "/library")
        self.assertEqual(403, viewer.post(self.endpoint + "/review", data={"operation": "receipt"}, headers=headers).status_code)
        self.assertEqual(302, app.test_client().get(self.endpoint).status_code)
