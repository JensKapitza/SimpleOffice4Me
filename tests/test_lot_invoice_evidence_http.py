"""Private lot report using canonical invoice storage and test-only sources."""

from pathlib import Path
from uuid import uuid4

from bs4 import BeautifulSoup

from app import app
from app.business_document_generation import _invoice_store_path
from app.contact_store import ContactStore
from app.document_store import DocumentStore, atomic_json_write
from app.einvoice_snapshot import build_snapshot, write_snapshot
from app.library.lot_labor import LotLabor
from app.library.store import LibraryStore
from app.object_store import ObjectStore
from app.todo_store import TodoStore
from tests.http_api_fixture import PublicHttpTestCase


class LotInvoiceEvidenceHttpTests(PublicHttpTestCase):
    def invoice(self, root, contact_id, number, lot, *, currency="EUR", status="open", freeze=True,
                document_id="test-invoice-document", buyer="", net="120.00", issue_date="2026-11-30"):
        invoice_id = uuid4().hex
        row = {"invoice_id": invoice_id, "invoice_number": number, "contact_id": contact_id,
               "status": status, "currency": currency, "document_id": document_id,
               "issue_date": issue_date, "totals": {"gross": "142.80"}, "buyer": {"name": buyer},
               "credit_notes": [{"gross": "10.00"}],
               "lines": [{"line_id": 1, "object_id": lot, "net_total": net},
                         {"line_id": 2, "object_id": str(uuid4()), "net_total": "95.00"}]}
        if freeze:
            row["einvoice_snapshot"] = write_snapshot(root, invoice_id, build_snapshot(row))
        atomic_json_write(_invoice_store_path(root, invoice_id), row)

    def test_read_only_compare_keeps_exact_same_name_objects_and_unknown_amounts_separate(self):
        root = Path(app.config["DOCUMENT_ROOT"])
        objects = ObjectStore(root)
        lots = [objects.create({"name": "Palette", "type": "item"}, "owner")["object_id"] for _ in range(2)]
        contacts = ContactStore(root)
        visible = contacts.upsert({"display_name": "Visible fixture"}, "owner")["contact_id"]
        hidden = contacts.upsert({"display_name": "Private fixture"}, "other")["contact_id"]
        self.invoice(root, visible, "COMPARED-120", lots[0])
        self.invoice(root, hidden, "HIDDEN-120", lots[1])
        endpoint = "/library/lots/evidence/compare"
        csrf = self._csrf_headers(self.client, endpoint)
        response = self.client.post(endpoint, headers=csrf, data={"lot": lots})
        self.assertEqual(200, response.status_code)
        self.assertEqual("private, no-store", response.headers["Cache-Control"])
        page = BeautifulSoup(response.data, "html.parser")
        self.assertEqual(["120,00 €", "Offen"], [td.get_text(strip=True)
                                                for td in page.select("#compare-invoiced td")])
        self.assertEqual(["Offen", "Offen"], [td.get_text(strip=True)
                                             for td in page.select("#compare-evidence td")])
        self.assertEqual([f"/library/lots/evidence/{i}" for i in lots],
                         [a["href"] for a in page.select("table thead a")])
        self.assertNotIn("HIDDEN-120", response.get_data(as_text=True))
        self.assertEqual(400, self.client.post(endpoint, headers=csrf,
                                               data={"lot": [lots[0], lots[0]]}).status_code)
        self.assertEqual(403, self.client.post(endpoint, data={"lot": lots}).status_code)
        for invalid in ({"lot": [lots[0], str(uuid4())]}, {"lot": lots, "action": "invalid"}):
            rejected = self.client.post(endpoint, headers=csrf, data=invalid)
            self.assertEqual(400, rejected.status_code)
            self.assertIsNone(BeautifulSoup(rejected.data, "html.parser").select_one("table"))
        estimate = BeautifulSoup(self.client.get("/library/lots/estimate").data, "html.parser")
        self.assertEqual(endpoint, estimate.select_one("#open-lot-evidence-actuals")["href"])
        self._register(self.client, "limited-compare")
        limited = app.test_client()
        self._login(limited, "limited-compare")
        self.assertEqual(403, limited.get(endpoint).status_code)

    def test_compare_recipient_groups_exact_contact_and_frozen_invoice_name(self):
        root = Path(app.config["DOCUMENT_ROOT"])
        objects, contacts = ObjectStore(root), ContactStore(root)
        lots = [objects.create({"name": "Palette", "type": "item"}, "owner")["object_id"] for _ in range(2)]
        one = contacts.upsert({"display_name": "Current contact label 1"}, "owner")["contact_id"]
        other = contacts.upsert({"display_name": "Current contact label 2"}, "owner")["contact_id"]
        hidden = contacts.upsert({"display_name": "Restricted contact fixture"}, "other")["contact_id"]
        self.invoice(root, one, "SAME-BUYER-1", lots[0], buyer="Kunde <A>", net="120.00")
        self.invoice(root, one, "SAME-BUYER-2", lots[0], buyer="Kunde <A>", net="10.00")
        self.invoice(root, one, "SAME-BUYER-3", lots[1], buyer="Kunde <A>", net="45.00")
        self.invoice(root, other, "DISTINCT-SAME-NAME", lots[0], buyer="Kunde <A>", net="60.00")
        self.invoice(root, one, "HISTORICAL-NAME", lots[1], buyer="Alter Rechnungsname", net="0.00")
        self.invoice(root, hidden, "RESTRICTED", lots[1], buyer="Restricted buyer fixture", net="900.00")
        self.invoice(root, one, "NOT-VERIFIED", lots[1], buyer="Unverified buyer fixture", freeze=False)
        endpoint = "/library/lots/evidence/compare"
        response = self.client.post(endpoint, headers=self._csrf_headers(self.client, endpoint), data={"lot": lots})
        self.assertEqual((200, "private, no-store"), (response.status_code, response.headers["Cache-Control"]))
        raw = response.get_data(as_text=True)
        for invisible in ("Current contact label", hidden, "Restricted buyer fixture", "Unverified buyer fixture", "900,00"):
            self.assertNotIn(invisible, raw)
        self.assertNotIn("Kunde <A>", raw)
        page = BeautifulSoup(raw, "html.parser")
        rows = page.select("#compare-recipients tbody tr")

        def net_for(identifier, label):
            [row] = [row for row in rows if identifier == row.select_one("code").text and label in row.th.text]
            return [cell.get_text(strip=True) for cell in row.select("td")]

        self.assertEqual(3, len(rows))
        self.assertEqual(["130,00 €", "45,00 €"], net_for(one, "Kunde <A>"))
        self.assertEqual(["60,00 €", "Offen"], net_for(other, "Kunde <A>"))
        self.assertEqual(["Offen", "0,00 €"], net_for(one, "Alter Rechnungsname"))
        self.assertEqual(["190,00 €", "45,00 €"], [cell.text.strip() for cell in page.select("#compare-invoiced td")])
        self.assertEqual(["Offen", "Offen"], [cell.text.strip() for cell in page.select("#compare-evidence td")])

    def test_compare_can_combine_historical_names_by_contact_without_cross_lot_total(self):
        root = Path(app.config["DOCUMENT_ROOT"])
        lots = [ObjectStore(root).create({"name": "Palette", "type": "item"}, "owner")["object_id"]
                for _ in range(2)]
        contacts = ContactStore(root)
        first = contacts.upsert({"display_name": "Current first"}, "owner")["contact_id"]
        other = contacts.upsert({"display_name": "Current second"}, "owner")["contact_id"]
        self.invoice(root, first, "GROUP-1", lots[0], buyer="Kunde", net="120.00")
        self.invoice(root, first, "GROUP-2", lots[0], buyer="Alter Name", net="10.00")
        self.invoice(root, first, "GROUP-3", lots[1], buyer="Kunde", net="45.00")
        self.invoice(root, other, "GROUP-4", lots[0], buyer="Kunde", net="60.00")
        endpoint = "/library/lots/evidence/compare"
        response = self.client.post(endpoint, headers=self._csrf_headers(self.client, endpoint),
                                    data={"lot": lots, "group_contacts": "yes", "recipient": "alter name"})
        self.assertEqual(200, response.status_code)
        page = BeautifulSoup(response.data, "html.parser")
        self.assertIsNotNone(page.select_one("#lot-compare-group-contacts[checked]"))
        [row] = page.select("#compare-recipients tbody tr")
        self.assertEqual(first, row.select_one("code").get_text(strip=True))
        self.assertIn("Alter Name / Kunde", row.get_text(" ", strip=True))
        self.assertEqual(["130,00 €", "45,00 €"], [cell.text.strip() for cell in row.select("td")])
        self.assertEqual(["190,00 €", "45,00 €"], [cell.text.strip() for cell in page.select("#compare-invoiced td")])
        self.assertNotIn(other, response.get_data(as_text=True))

    def test_compare_filters_only_visible_verified_recipients_without_changing_totals(self):
        root = Path(app.config["DOCUMENT_ROOT"])
        lots = [ObjectStore(root).create({"name": "Palette", "type": "item"}, "owner")["object_id"]
                for _ in range(2)]
        contacts = ContactStore(root)
        first = contacts.upsert({"display_name": "Visible first"}, "owner")["contact_id"]
        second = contacts.upsert({"display_name": "Visible second"}, "owner")["contact_id"]
        hidden = contacts.upsert({"display_name": "Private recipient"}, "other")["contact_id"]
        self.invoice(root, first, "FILTER-A", lots[0], buyer="Käufer <A>", net="60.00")
        self.invoice(root, second, "FILTER-B", lots[0], buyer="Käufer <A>", net="25.00")
        self.invoice(root, hidden, "FILTER-C", lots[1], buyer="Private recipient", net="90.00")
        endpoint = "/library/lots/evidence/compare"
        csrf = self._csrf_headers(self.client, endpoint)
        for query, ids in (("KÄUFER <A>", {first, second}), (first, {first}),
                           (hidden, set()), ("Private recipient", set()), ("", {first, second})):
            with self.subTest(query=query):
                response = self.client.post(endpoint, headers=csrf, data={"lot": lots, "recipient": query})
                self.assertEqual(200, response.status_code)
                self.assertEqual("private, no-store", response.headers["Cache-Control"])
                page = BeautifulSoup(response.data, "html.parser")
                self.assertEqual(ids, {e.get_text(strip=True) for e in page.select("#compare-recipients code")})
                self.assertEqual(not ids, bool(page.select_one("#compare-recipient-empty")))
                self.assertEqual(["85,00 €", "Offen"],
                                 [e.get_text(strip=True) for e in page.select("#compare-invoiced td")])
                self.assertEqual("Private recipient" == query, "Private recipient" in response.get_data(as_text=True))
                self.assertNotIn("90,00", response.get_data(as_text=True))
                self.assertEqual(query, page.select_one("#lot-compare-recipient")["value"])

    def test_compare_filters_frozen_invoice_dates_without_changing_lot_totals(self):
        root = Path(app.config["DOCUMENT_ROOT"])
        objects, contacts = ObjectStore(root), ContactStore(root)
        lots = [objects.create({"name": "Palette", "type": "item"}, "owner")["object_id"] for _ in range(2)]
        buyer = contacts.upsert({"display_name": "Visible fixture"}, "owner")["contact_id"]
        hidden = contacts.upsert({"display_name": "Private fixture"}, "other")["contact_id"]
        for lot, name, net, day in ((lots[0], "FIRST", "60.00", "2026-11-01"),
                                    (lots[1], "LAST", "25.00", "2026-11-30"),
                                    (lots[0], "OUTSIDE", "120.00", "2026-10-31")):
            self.invoice(root, buyer, name, lot, buyer="Werkstatt", net=net, issue_date=day)
        self.invoice(root, hidden, "HIDDEN", lots[1], buyer="Fremder Empfänger", issue_date="2026-11-10")
        endpoint = "/library/lots/evidence/compare"
        csrf = self._csrf_headers(self.client, endpoint)
        response = self.client.post(endpoint, headers=csrf, data={
            "lot": lots, "invoice_from": "2026-11-01", "invoice_until": "2026-11-30"})
        self.assertEqual((200, "private, no-store"), (response.status_code, response.headers["Cache-Control"]))
        result = BeautifulSoup(response.data, "html.parser")
        self.assertEqual(["60,00 €", "25,00 €"],
                         [x.get_text(strip=True) for x in result.select("#compare-recipients td")])
        self.assertEqual(["180,00 €", "25,00 €"],
                         [x.get_text(strip=True) for x in result.select("#compare-invoiced td")])
        self.assertNotIn("Fremder Empfänger", result.get_text())
        self.assertEqual("2026-11-01", result.select_one("#lot-compare-invoice-from")["value"])
        for bounds in ({"invoice_from": "2026-12-01", "invoice_until": "2026-11-30"},
                       {"invoice_from": "2026-11-31"},
                       {"invoice_from": ["2026-11-01", "2026-11-30"]}):
            with self.subTest(bounds=bounds):
                error = self.client.post(endpoint, headers=csrf, data={"lot": lots, **bounds})
                self.assertEqual(400, error.status_code)
                self.assertIsNone(BeautifulSoup(error.data, "html.parser").select_one("#compare-recipients"))

    def test_compare_search_keeps_prefilled_object_while_finding_another_outside_the_list(self):
        root = Path(app.config["DOCUMENT_ROOT"])
        objects = ObjectStore(root)
        first = objects.create({"name": "First exact lot", "type": "item"}, "owner")["object_id"]
        candidates = [
            objects.create({"name": f"Search fixture {n:02d}", "type": "item"}, "owner")["object_id"]
            for n in range(64)
        ]
        source = self.client.get(f"/library/lots/evidence/{first}")
        link = BeautifulSoup(source.data, "html.parser").select_one("#open-lot-evidence-compare")["href"]
        initial = BeautifulSoup(self.client.get(link).data, "html.parser")
        self.assertEqual(first, initial.select_one("#lot-compare-0 option[selected]")["value"])
        # Directory iteration order differs between local and hosted filesystems.
        # Pick an exact fixture the bounded page actually left out.
        shown = {option["value"] for option in initial.select("#lot-compare-1 option")}
        omitted = [object_id for object_id in candidates if object_id not in shown]
        self.assertTrue(omitted, "The initial list should cap the fixture choices")
        other = omitted[0]
        endpoint = "/library/lots/evidence/compare"
        csrf = self._csrf_headers(self.client, endpoint)
        response = self.client.post(endpoint, headers=csrf, data={
            "action": "search", "q": other, "lot": [first, ""],
        })
        page = BeautifulSoup(response.data, "html.parser")
        self.assertEqual(200, response.status_code)
        self.assertEqual(first, page.select_one("#lot-compare-0 option[selected]")["value"])
        self.assertIsNotNone(page.select_one(f'#lot-compare-1 option[value="{other}"]'))
        self.assertIsNone(page.select_one("table"))
        result = self.client.post(endpoint, headers=csrf, data={"action": "compare", "lot": [first, other]})
        self.assertEqual(200, result.status_code)
        page = BeautifulSoup(result.data, "html.parser")
        self.assertEqual([f"/library/lots/evidence/{i}" for i in (first, other)],
                         [a["href"] for a in page.select("table thead a")])

    def test_report_links_exact_object_and_returns_after_document_attachment(self):
        root = Path(app.config["DOCUMENT_ROOT"])
        objects = ObjectStore(root)
        lot = objects.create({"name": "Palette A", "type": "item"}, "owner")["object_id"]
        other_lot = objects.create({"name": "Palette A", "type": "item"}, "owner")["object_id"]
        doc = DocumentStore(root).create_document_at("Synthetic recycler receipt.txt", b"fixture", "owner")["document_id"]
        report = f"/library/lots/evidence/{lot}"
        report_html = BeautifulSoup(self.client.get(report).data, "html.parser")
        link = report_html.select_one("#link-object-evidence")["href"]
        self.assertEqual(f"/documents/objects/{lot}?lot_evidence=1#object-documents", link)
        page = BeautifulSoup(self.client.get(link.split("#")[0]).data, "html.parser")
        self.assertEqual(report + "#lot-costs", page.select_one("#return-lot-evidence")["href"])
        self.assertEqual("1", page.select_one('#object-documents input[name="lot_evidence"]')["value"])
        search = f"/documents/objects/{lot}?lot_evidence=1&document_query=Synthetic%20recycler"
        hit = BeautifulSoup(self.client.get(search).data, "html.parser")
        form = hit.select_one(f'#object-documents input[name="document_id"][value="{doc}"]').find_parent("form")
        self.assertEqual(f"/documents/objects/{lot}/documents?lot_evidence=1", form["action"])
        csrf = self._csrf_headers(self.client, search)
        linked = self.client.post(form["action"], headers=csrf, data={"document_id": doc})
        self.assertEqual(302, linked.status_code)
        self.assertEqual(link, linked.headers["Location"])
        self.assertEqual([doc], objects.object(lot)["document_ids"])
        self.assertFalse(objects.object(other_lot)["document_ids"])
        post = BeautifulSoup(self.client.get(report).data, "html.parser")
        self.assertIsNotNone(post.select_one(f'#lot-cost-document option[value="{doc}"]'))
        self.assertIsNone(post.select_one("#lot-costs-total"))
        self.assertIsNone(post.select_one("#lot-recycler-proceeds"))
        self.assertIn("Offen", post.select_one("#lot-margin").text)
        self._register(self.client, "other")
        limited = app.test_client()
        self._login(limited, "other")
        self.assertEqual(403, limited.get(report).status_code)
        self.assertIsNone(BeautifulSoup(limited.get(link.split("#")[0]).data,
                                        "html.parser").select_one("#return-lot-evidence"))

    def test_exact_frozen_line_and_labor_never_become_final_margin(self):
        root = Path(app.config["DOCUMENT_ROOT"])
        contacts, objects = ContactStore(root), ObjectStore(root)
        lot = objects.create({"name": "Palette", "type": "item"}, "owner")["object_id"]
        other_lot = objects.create({"name": "Leere Kiste", "type": "item"}, "owner")["object_id"]
        visible = contacts.upsert({"display_name": "Sichtbarer Kunde"}, "owner")["contact_id"]
        hidden = contacts.upsert({"display_name": "Privater Kunde"}, "other")["contact_id"]
        self.invoice(root, visible, "SICHTBAR-120", lot)
        self.invoice(root, hidden, "NICHT-FREIGEGEBEN", lot)
        self.invoice(root, visible, "ENTWURF-NICHT-ZAEHLEN", lot, status="draft")
        self.invoice(root, visible, "USD-NICHT-ZAEHLEN", lot, currency="USD")
        self.invoice(root, visible, "NICHT-EINGEFROREN", lot, freeze=False)
        project = str(uuid4())
        todo = TodoStore(root)
        task = todo.add("Sortieren", "owner", {"project_id": project})["id"]
        entry = todo.book_time(task, 60, "", "owner", "2026-11-30")["entry_id"]
        labor = LotLabor(LibraryStore(root), todo, objects)
        labor.confirm(lot, project, task, entry, actor="owner",
                      reviewed=labor.review(project, task, entry, actor="owner"), hourly_cents=3000)
        prefix = "/library/lots/evidence/"
        response = self.client.get(prefix + lot)
        self.assertEqual(200, response.status_code)
        self.assertIn("no-store", response.headers["Cache-Control"])
        html = BeautifulSoup(response.data, "html.parser")
        self.assertIn("120,00", html.select_one("#lot-invoiced").text)
        self.assertIn("30,00", html.select_one("#lot-labor").text)
        self.assertIn("Offen", html.select_one("#lot-margin").text)
        self.assertIn("90,00", html.select_one("#lot-known-subtotal").text)
        self.assertIn("Nicht verfügbar", html.select_one("#lot-covered-balance").text)
        body = response.get_data(as_text=True)
        for label in ("SICHTBAR-120", "anderer Währung", "nicht geprüft", "nicht auf Position verteilt"):
            self.assertIn(label, body)
        for label in ("95,00", "NICHT-FREIGEGEBEN", "ENTWURF-NICHT-ZAEHLEN"):
            self.assertNotIn(label, body)
        # A known revenue with no labor evidence must never imply zero labor.
        self.invoice(root, visible, "OHNE-ZEITNACHWEIS", other_lot)
        missing = BeautifulSoup(self.client.get(prefix + other_lot).data, "html.parser")
        self.assertIn("120,00", missing.select_one("#lot-invoiced").text)
        self.assertIn("Kein Nachweis", missing.select_one("#lot-labor").text)
        self.assertIn("Nicht verfügbar", missing.select_one("#lot-known-subtotal").text)
        self.assertIn("Zeitnachweis fehlt", missing.select_one("#lot-recycler-balance").get_text(strip=True))
        self.assertIn("Offen", missing.select_one("#lot-margin").text)
        catalog = DocumentStore(root)
        headers = self._csrf_headers(self.client, prefix + lot)
        for label, amount, category in (("Einkauf", "34,50", "procurement"), ("Verwertung", "15,50", "processing")):
            document = catalog.create_document_at(f"{label}.txt", label.encode(), "owner")["document_id"]
            objects.attach_document(lot, document, "owner")
            preview = self.client.post(prefix + lot + "/cost/review", headers=headers, data={
                "category": category, "document": document, "amount": amount, "whole": "yes"})
            self.assertEqual(200, preview.status_code)
            token = BeautifulSoup(preview.data, "html.parser").select_one('input[name="confirmation"]')["value"]
            self.assertEqual(303, self.client.post(prefix + lot + "/cost/confirm", headers=headers,
                                                   data={"confirmation": token}).status_code)
        saldo = BeautifulSoup(self.client.get(prefix + lot).data, "html.parser")
        for selector, value in (("#lot-invoiced", "120,00"), ("#lot-labor", "30,00"),
                                ("#lot-procurement", "34,50"), ("#lot-processing", "15,50"),
                                ("#lot-covered-balance", "40,00"), ("#lot-margin", "Offen")):
            self.assertIn(value, saldo.select_one(selector).text)
        report_path = prefix + lot
        recycler = catalog.create_document_at("Verwerterabrechnung.txt", b"Generated recycler fixture", "owner")["document_id"]
        objects.attach_document(lot, recycler, "owner")
        fields = {"category": "recycler_proceeds", "document": recycler, "amount": "85,00", "whole": "yes"}
        review_path = report_path + "/cost/review"
        confirm_path = report_path + "/cost/confirm"

        def approve(form):
            preview = self.client.post(review_path, headers=headers, data=form)
            self.assertEqual(200, preview.status_code)
            self.assertIn("Erlös laut Verwerterabrechnung", preview.get_data(as_text=True))
            token = BeautifulSoup(preview.data, "html.parser").select_one('input[name="confirmation"]')["value"]
            response = self.client.post(confirm_path, headers=headers, data={"confirmation": token})
            self.assertEqual(303, response.status_code)

        approve(fields)
        approve(fields)
        changed = BeautifulSoup(self.client.get(report_path).data, "html.parser")
        self.assertIn("85,00", changed.select_one("#lot-recycler-proceeds").text)
        self.assertIn("5,00 €", changed.select_one("#lot-recycler-balance").get_text(strip=True))
        comparison = "/library/lots/evidence/compare"
        compared = BeautifulSoup(self.client.post(comparison, headers=self._csrf_headers(self.client, comparison),
                                                 data={"lot": [lot, other_lot]}).data, "html.parser")
        self.assertEqual(["5,00 €", "Offen"], [cell.text.strip() for cell in compared.select("#compare-recycler-balance td > span")])
        self.assertIn("Erlösnachweis fehlt", compared.select_one("#compare-recycler-balance small").text)
        self.assertIn("50,00", changed.select_one("#lot-costs-total").text)
        self.assertIn("40,00", changed.select_one("#lot-covered-balance").text)
        self.assertIn("120,00", changed.select_one("#lot-invoiced").text)
        self.assertIn("Offen", changed.select_one("#lot-margin").text)
        forbidden = self.client.post(review_path, headers=headers,
                                     data={**fields, "operation": "correction", "category": "processing"})
        self.assertEqual(400, forbidden.status_code)
        cost_preview = self.client.post(review_path, headers=headers, data={**fields, "category": "processing"})
        self.assertEqual(200, cost_preview.status_code)
        token = BeautifulSoup(cost_preview.data, "html.parser").select_one('input[name="confirmation"]')["value"]
        self.assertEqual(409, self.client.post(confirm_path, headers=headers, data={"confirmation": token}).status_code)
        approve({**fields, "operation": "correction", "amount": "80,00"})
        corrected = BeautifulSoup(self.client.get(report_path).data, "html.parser")
        self.assertIn("80,00", corrected.select_one("#lot-recycler-proceeds").text)
        self.assertIn("0,00 €", corrected.select_one("#lot-recycler-balance").get_text(strip=True))
        self.assertIn("85,00", corrected.select_one("#lot-costs details li").text)
        objects.detach_document(lot, recycler, "owner")
        detached = BeautifulSoup(self.client.get(report_path).data, "html.parser")
        self.assertIsNone(detached.select_one("#lot-recycler-proceeds"))
        self.assertIn("Erlösnachweis prüfen", detached.select_one("#lot-recycler-balance").get_text(strip=True))
        self.assertNotIn("Erlösnachweis fehlt", detached.select_one("#lot-recycler-balance").get_text(strip=True))
        self.assertIsNone(detached.select_one("#lot-costs-incomplete"))
        missing_proceeds = detached.select_one("#lot-recycler-evidence").text
        self.assertIn("nicht verfügbar", missing_proceeds)
        self.assertNotIn("Noch keine Erlösbelege", missing_proceeds)
        self.assertNotIn("Verwerterabrechnung.txt", detached.text)
        self.assertNotIn("80,00", missing_proceeds)
        self.assertIn("40,00", detached.select_one("#lot-covered-balance").text)
        objects.attach_document(lot, recycler, "owner")
        restored = BeautifulSoup(self.client.get(report_path).data, "html.parser")
        self.assertIn("80,00", restored.select_one("#lot-recycler-proceeds").text)
        self.assertNotIn("nicht verfügbar", restored.select_one("#lot-recycler-evidence").text)
        self._register(self.client, "viewer-lot-report")
        viewer = app.test_client()
        self._login(viewer, "viewer-lot-report")
        self.assertEqual(403, viewer.get(prefix + lot).status_code)


    def test_only_exact_verified_visible_invoice_positions_overlap_recycler_evidence(self):
        root = Path(app.config["DOCUMENT_ROOT"])
        contacts, objects, catalog = ContactStore(root), ObjectStore(root), DocumentStore(root)
        lot = objects.create({"type": "item", "name": "Kiste"}, "owner")["object_id"]
        other = objects.create({"type": "item", "name": "Andere Kiste"}, "owner")["object_id"]
        visible = contacts.upsert({"display_name": "Berechtigter Kontakt"}, "owner")["contact_id"]
        hidden = contacts.upsert({"display_name": "Privater Kontakt"}, "other")["contact_id"]
        matching = catalog.create_document_at("Kontrollbeleg.txt", b"fixture", "owner")["document_id"]
        independent = catalog.create_document_at("Anderer Beleg.txt", b"other fixture", "owner")["document_id"]
        self.invoice(root, visible, "SICHTBARE-POSITION", lot, document_id=matching)
        self.invoice(root, visible, "ANDERE-KISTE", other, document_id=matching)
        self.invoice(root, visible, "NICHT-FINAL", lot, status="draft", document_id=matching)
        self.invoice(root, visible, "NICHT-GEPRUEFT", lot, freeze=False, document_id=matching)
        self.invoice(root, hidden, "NICHT-BERECHTIGT", lot, document_id=matching)
        path = "/library/lots/evidence/" + lot
        for document, amount in ((matching, "85,00"), (independent, "120,00")):
            objects.attach_document(lot, document, "owner")
            headers = self._csrf_headers(self.client, path)
            preview = self.client.post(path + "/cost/review", headers=headers, data={
                "category": "recycler_proceeds", "document": document, "amount": amount, "whole": "yes"})
            self.assertEqual(200, preview.status_code)
            token = BeautifulSoup(preview.data, "html.parser").select_one('input[name="confirmation"]')["value"]
            self.assertEqual(303, self.client.post(path + "/cost/confirm", headers=headers,
                                                   data={"confirmation": token}).status_code)
        page = BeautifulSoup(self.client.get(path).data, "html.parser")
        overlaps = page.select("[data-proceeds-invoice-overlap]")
        self.assertEqual(1, len(overlaps))
        overlap = overlaps[0]
        self.assertIn("Kontrollbeleg.txt", overlap.parent.text)
        self.assertNotIn("Anderer Beleg.txt", overlap.parent.text)
        self.assertIn("SICHTBARE-POSITION · Position 1 · 120,00", overlap.text)
        self.assertIn("Gleicher Beleg bedeutet nicht gleicher Betrag", overlap.text)
        for label in ("ANDERE-KISTE", "NICHT-FINAL", "NICHT-GEPRUEFT", "NICHT-BERECHTIGT", "95,00"):
            self.assertNotIn(label, overlap.text)
        self.assertIn("205,00", page.select_one("#lot-recycler-proceeds").text)
        self.assertIn("120,00", page.select_one("#lot-invoiced").text)
        self.assertIn("Nicht verfügbar", page.select_one("#lot-covered-balance").text)
        self.assertIn("Offen", page.select_one("#lot-margin").text)
        objects.detach_document(lot, matching, "owner")
        lost = BeautifulSoup(self.client.get(path).data, "html.parser")
        self.assertFalse(lost.select("[data-proceeds-invoice-overlap]"))
        self.assertIn("120,00", lost.select_one("#lot-recycler-proceeds").text)
        self.assertIn("nicht verfügbar", lost.select_one("#lot-recycler-evidence").text)
        self.assertIsNone(lost.select_one("#lot-costs-incomplete"))
        self.assertNotIn("Kontrollbeleg.txt", lost.text)

    def test_existing_document_cost_is_reviewed_once_and_excluded_after_detach(self):
        root = Path(app.config["DOCUMENT_ROOT"])
        objects, catalog = ObjectStore(root), DocumentStore(root)
        lot = objects.create({"type": "item", "name": "Palette A"}, "owner")["object_id"]
        other = objects.create({"type": "item", "name": "Palette B"}, "owner")["object_id"]
        doc = catalog.create_document_at("Einkauf-Test.txt", b"Generated receipt fixture", "owner")["document_id"]
        private = catalog.create_document_at("Nicht-verknuepft.txt", b"Not linked fixture", "owner")["document_id"]
        for item in (lot, other):
            objects.attach_document(item, doc, "owner")
        prefix = "/library/lots/evidence/"
        path = prefix + lot
        fields = {"category": "procurement", "document": doc, "amount": "34,50", "whole": "yes"}
        headers = self._csrf_headers(self.client, path)
        self.assertNotIn(b"Nicht-verknuepft.txt", self.client.get(path).data)
        self.assertEqual(400, self.client.post(path + "/cost/review", headers=headers,
                                               data={**fields, "document": private}).status_code)
        self.assertEqual(400, self.client.post(path + "/cost/review", headers=headers,
                                               data={**fields, "whole": ""}).status_code)

        def review(for_path):
            response = self.client.post(for_path + "/cost/review", headers=headers, data=fields)
            self.assertEqual(200, response.status_code)
            return BeautifulSoup(response.data, "html.parser").select_one('input[name="confirmation"]')["value"]

        token = review(path)
        self.assertIsNone(BeautifulSoup(self.client.get(path).data, "html.parser").select_one("#lot-costs-total"))
        other_path = prefix + other
        self.assertEqual(403, self.client.post(other_path + "/cost/confirm", headers=headers,
                                               data={"confirmation": token}).status_code)
        objects.detach_document(lot, doc, "owner")
        self.assertEqual(409, self.client.post(path + "/cost/confirm", headers=headers,
                                               data={"confirmation": token}).status_code)
        objects.attach_document(lot, doc, "owner")
        token = review(path)
        for _ in range(2):
            self.assertEqual(303, self.client.post(path + "/cost/confirm", headers=headers,
                                                   data={"confirmation": token}).status_code)
        report = BeautifulSoup(self.client.get(path).data, "html.parser")
        self.assertIn("34,50", report.select_one("#lot-costs-total").text)
        self.assertIn("Offen", report.select_one("#lot-margin").text)
        self.assertEqual(409, self.client.post(other_path + "/cost/confirm", headers=headers,
                                               data={"confirmation": review(other_path)}).status_code)
        correction = {**fields, "amount": "30,00", "category": "processing", "operation": "correction"}
        desired = self.client.post(path + "/cost/review", headers=headers, data=correction)
        stale = self.client.post(path + "/cost/review", headers=headers, data={**correction, "amount": "31,00"})
        self.assertIn(b"34,50", desired.data)

        def revision_token(response):
            self.assertEqual(200, response.status_code)
            return BeautifulSoup(response.data, "html.parser").select_one('input[name="confirmation"]')["value"]

        for _ in range(2):
            self.assertEqual(303, self.client.post(path + "/cost/confirm", headers=headers,
                                                   data={"confirmation": revision_token(desired)}).status_code)
        self.assertEqual(409, self.client.post(path + "/cost/confirm", headers=headers,
                                               data={"confirmation": revision_token(stale)}).status_code)
        latest = BeautifulSoup(self.client.get(path).data, "html.parser")
        self.assertIn("30,00", latest.select_one("#lot-costs-total").text)
        history = latest.select_one("#lot-costs details li")
        self.assertIn("34,50", history.text)
        self.assertEqual(2, len(latest.select("#lot-costs details li")))
        objects.detach_document(lot, doc, "owner")
        removed = BeautifulSoup(self.client.get(path).data, "html.parser")
        self.assertIsNone(removed.select_one("#lot-costs-total"))
        self.assertIn("nicht verfügbar", removed.select_one("#lot-costs").text)
        self.assertIsNotNone(removed.select_one("#lot-costs-incomplete"))
        self.assertIn("Noch keine Erlösbelege", removed.select_one("#lot-recycler-evidence").text)
        self.assertNotIn("Einkauf-Test.txt", removed.select_one("#lot-costs").text)
