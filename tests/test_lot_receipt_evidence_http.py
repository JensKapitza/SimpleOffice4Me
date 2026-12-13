import os
import unittest
from unittest.mock import patch
from pathlib import Path
from uuid import uuid4
from bs4 import BeautifulSoup
from app import app
from app.business_document_generation import _invoice_store_path
from app.contact_store import ContactStore
from app.document_store import DocumentStore, atomic_json_write
from app.einvoice_snapshot import build_snapshot, write_snapshot
from app.library.lot_movements import LotMovementLog, ReceiptFamilyLimit
from app.library.store import LibraryStore
from app.object_store import ObjectStore
from tests import test_lot_movements_http as movements

def exercise(self, *, check_browser=None):
    root = Path(app.config["DOCUMENT_ROOT"])
    objects, inventory, docs = ObjectStore(root), LibraryStore(root), DocumentStore(root)
    origin, sold, recovered, other = [
        objects.create({"name": name, "type": "item"}, "owner")["object_id"]
        for name in ("Testpalette", "RAM-Kiste", "Verwerterkiste", "Testpalette")
    ]
    for data in (
        {"operation": "receipt", "lot": origin, "ordered": "100", "delivered": "100"},
        {"operation": "receipt", "lot": other, "ordered": "10", "delivered": "10"},
        {"operation": "split", "lot": origin, "target_a": recovered, "weight_a": "60",
         "target_b": sold, "weight_b": ""},
    ):
        preview = self.review(data)
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(self.confirm(preview).status_code, 303)
    self.assertEqual(LotMovementLog(inventory).describe(sold)["mass"]["provenance"], "calculated")
    contacts = ContactStore(root)
    def record(number, lot, line, net, *, owner="owner", label="Testkunde", credit=False):
        customer = contacts.upsert({"display_name": label}, owner)["contact_id"]
        uid = uuid4().hex
        invoice = {"invoice_id": uid, "invoice_number": number, "contact_id": customer,
                   "status": "open", "currency": "EUR", "document_id": "test-invoice-" + uid,
                   "issue_date": "2026-11-30", "due_date": "2026-12-14", "buyer": {"name": label},
                   "totals": {"gross": net}, "credit_notes": [{"gross": "10.00"}] if credit else [],
                   "lines": [{"line_id": line, "object_id": lot, "description": "RAM 8 GB", "net_total": net}]}
        invoice["einvoice_snapshot"] = write_snapshot(root, uid, build_snapshot(invoice))
        atomic_json_write(_invoice_store_path(root, uid), invoice)
        return uid, customer

    uid, first_customer = record("TEST-RAM-080", sold, 1, "80.00", credit=True)
    second, second_customer = record("TEST-RAM-040", recovered, 2, "40.00")
    self.assertNotEqual(first_customer, second_customer)
    unrelated, _ = record("OUTSIDE-PALLET", other, 3, "15.00")
    private, _ = record("PRIVATE-RAM", sold, 4, "55.00", owner="external-owner", label="Fremdkunde")
    invoice_paths = [_invoice_store_path(root, item) for item in (uid, second, unrelated, private)]
    first_invoice = "/documents/business/invoices/" + uid
    second_position = "/documents/business/invoices/" + second + "#invoice-position-2"
    prefix = "/library/lots/evidence/"
    for lot,category,value in ((origin,"procurement","70,00"),(recovered,"recycler_proceeds","30,00")):
        document = docs.create_document_at(f"test-{category}.txt",b"Synthetic fixture","owner")["document_id"]
        objects.attach_document(lot,document,"owner")
        headers = self._csrf_headers(self.client,prefix+lot)
        review = self.client.post(prefix+lot+"/cost/review",headers=headers,
            data={"category":category,"document":document,"amount":value,"whole":"yes"})
        self.assertEqual(review.status_code,200)
        token = BeautifulSoup(review.data,"html.parser").select_one('input[name="confirmation"]')["value"]
        self.assertEqual(self.client.post(prefix+lot+"/cost/confirm",headers=headers,
            data={"confirmation":token}).status_code,303)
    before = [p.read_bytes() for p in invoice_paths], inventory._read()
    invoice_page = self.client.get(first_invoice)
    self.assertEqual(invoice_page.status_code,200)
    anchor = BeautifulSoup(invoice_page.data,"html.parser").select_one('[data-invoice-lot-position="1"]')
    self.assertEqual(anchor["href"],f"/library/lots?lot={sold}&timeline=1#lot-chain-timeline")
    timeline = self.client.get(anchor["href"].split("#")[0])
    self.assertIn("Testpalette", BeautifulSoup(timeline.data,"html.parser").select_one("#lot-chain-timeline").text)
    self.assertEqual((origin,),LotMovementLog(inventory).describe(sold)["upstream"])
    self.assertEqual((origin,),LotMovementLog(inventory).describe(recovered)["upstream"])
    def page(lot):
        r=self.client.get(prefix+lot)
        self.assertEqual(r.status_code,200)
        self.assertIn("no-store",r.headers["Cache-Control"])
        return BeautifulSoup(r.data,"html.parser")
    self.assertIn("80,00",page(sold).select_one("#lot-invoiced").text)
    self.assertIn("30,00",page(recovered).select_one("#lot-recycler-proceeds").text)
    origin_page=page(origin)
    self.assertIn("70,00",origin_page.select_one("#lot-procurement").text)
    self.assertIn("Offen",origin_page.select_one("#lot-margin").text)
    self.assertNotIn("TEST-RAM-080",origin_page.text)
    self.assertIsNone(origin_page.select_one("#lot-recycler-proceeds"))
    self.assertNotIn("TEST-RAM-080",page(other).text)
    link = BeautifulSoup(timeline.data, "html.parser").select_one("#open-receipt-financial-evidence")
    self.assertEqual(f"{prefix}{origin}/receipt", link["href"])
    response = self.client.get(link["href"])
    self.assertEqual(200, response.status_code)
    self.assertIn("no-store", response.headers["Cache-Control"])
    summary = BeautifulSoup(response.data, "html.parser")
    for field, amount in (("sales", "120,00"), ("recovery", "30,00"), ("procurement", "70,00")):
        self.assertIn(amount, summary.select_one(f"#receipt-{field}").get_text())
    self.assertIn("Offen", summary.select_one("#receipt-margin").get_text())
    self.assertIn("Gutschriften", summary.select_one("#receipt-open-evidence").get_text())
    self.assertEqual({prefix + member for member in (origin, sold, recovered)},
                     {anchor["href"] for anchor in summary.select("#receipt-members a")})
    positions = summary.select_one("#receipt-invoiced-positions")
    self.assertIsNotNone(positions)
    self.assertFalse(positions.has_attr("open"))
    by_link = {link["href"]: link for link in positions.select("a[data-receipt-invoice-position]")}
    self.assertEqual({first_invoice + "#invoice-position-1", second_position}, set(by_link))
    self.assertIn("Testkunde", by_link[second_position].find_parent("li").get_text())
    self.assertIn("Verwerterkiste", by_link[second_position].find_parent("li").get_text())
    for excluded in ("OUTSIDE-PALLET", "PRIVATE-RAM", "Fremdkunde", private, unrelated):
        self.assertNotIn(excluded, positions.decode())
    second_detail = self.client.get(second_position.split("#")[0])
    self.assertEqual(200, second_detail.status_code)
    self.assertIn("RAM 8 GB", BeautifulSoup(second_detail.data, "html.parser")
                  .select_one("#invoice-position-2").get_text())
    self.assertEqual(404, self.client.get(f"{prefix}{sold}/receipt").status_code)
    with patch.object(LotMovementLog, "receipt_family", side_effect=ReceiptFamilyLimit):
        oversized = self.client.get(link["href"])
    self.assertEqual(422, oversized.status_code)
    self.assertIn("no-store", oversized.headers["Cache-Control"])
    self.assertNotIn(b"receipt-known-totals", oversized.data)
    self.assertIn(b"mehr als 64 Lose", oversized.data)
    self._register(self.client, "receipt-viewer")
    viewer = app.test_client()
    self._login(viewer, "receipt-viewer")
    denied = viewer.get(link["href"])
    self.assertEqual(403, denied.status_code)
    self.assertNotIn(b"120,00", denied.data)
    self.assertEqual(405, self.client.post(link["href"], headers=self._csrf_headers(self.client, prefix + origin)).status_code)
    if check_browser is not None:
        check_browser(first_invoice, anchor["href"].split("#")[0], link["href"], second_position)
    self.assertEqual(before, ([p.read_bytes() for p in invoice_paths], inventory._read()))

class LotReceiptEvidenceHttpTests(movements.LotMovementsHttpTests):
    test_receipt_aggregates_visible_child_evidence_without_claiming_margin = exercise

class ReceiptTotalsTests(unittest.TestCase):
    def test_one_document_cannot_count_as_invoice_and_full_payout_across_lots(self):
        from app.library.lot_invoice_evidence_routes import _receipt_totals
        from app.lot_economics import Eur

        line = {"status": "verified", "document_id": "shared", "invoice_id": "frozen",
                "line": "1", "net": Eur(12000), "unassigned_adjustments": False}
        payout = {"status": "confirmed", "document_id": "shared", "amount": Eur(3000)}
        invoice_report = {"evidence": [line], "costs": [], "proceeds": [], "labor": []}
        payout_report = {"evidence": [], "costs": [], "proceeds": [payout], "labor": []}
        totals, gaps = _receipt_totals([payout_report, invoice_report])
        self.assertEqual(Eur(12000), totals["sales"])
        self.assertIsNone(totals["recovery"])
        self.assertEqual({"overlap"}, gaps)
        with self.assertRaises(ValueError):
            _receipt_totals([invoice_report, invoice_report])


@unittest.skipUnless(os.getenv("SIMPLEOFFICE_WORK_INVENTORY_BROWSER") == "1", "Chromium receipt gate")
class ReceiptEvidenceBrowserTests(movements.PublicHttpTestCase):
    endpoint = movements.LotMovementsHttpTests.endpoint
    review = movements.LotMovementsHttpTests.review
    confirm = movements.LotMovementsHttpTests.confirm

    def test_mobile_navigation_from_the_inventory_timeline(self):
        exercise(self, check_browser=self._check_navigation)

    def _check_navigation(self, first_invoice, timeline, report, second_position):
        from playwright.sync_api import expect, sync_playwright
        from tests.test_inventory_work_hub_browser import app_origin

        with app_origin() as origin, sync_playwright() as playwright:
            executable = os.getenv("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH")
            browser = playwright.chromium.launch(**({"executable_path": executable} if executable else {}))
            try:
                page = browser.new_page(viewport={"width": 390, "height": 900}, service_workers="block")
                page.goto(origin + "/auth/login")
                user = page.locator('input[name="username"]')
                user.fill("owner")
                page.locator('input[name="password"]').fill("test-only-api-password")
                with page.expect_navigation(wait_until="domcontentloaded"):
                    page.locator("form").filter(has=user).locator('button[type="submit"]').click()
                # Bounded, synthetic-only event data helps diagnose intermittent navigation.
                page.add_init_script(r"""
(() => {
    const trace = [];
    const role = element => {
        if (element?.id === "open-receipt-financial-evidence") return "receipt-link";
        if (element?.id === "lot-chain-timeline") return "timeline";
        if (element === document.body) return "body";
        return element ? "other" : "none";
    };
    const record = (event, target, prevented = false) => {
        if (!document.getElementById("lot-chain-timeline")) return;
        if (trace.length >= 24) trace.shift();
        trace.push([event, role(target), role(document.activeElement), prevented,
                    document.readyState]);
    };
    window.__receiptKeyboardTrace = () => ({
        ready: document.readyState, focused: role(document.activeElement), trace: trace.slice()
    });
    for (const kind of ["focusin", "keydown", "keyup", "click", "DOMContentLoaded", "hashchange"]) {
        window.addEventListener(kind, event => {
            if ((kind === "keydown" || kind === "keyup") && event.key !== "Enter") return;
            record(kind, event.target);
            if (kind === "keydown" || kind === "click")
                queueMicrotask(() => record(kind + ":after", event.target, event.defaultPrevented));
        }, {capture: true});
    }
})();
""")
                page.goto(origin + first_invoice)
                page.locator('[data-invoice-lot-position="1"]').press("Enter")
                expect(page).to_have_url(origin + timeline + "#lot-chain-timeline")
                try:
                    # Fragment navigation can still clear an early focus while
                    # the new document finishes loading. Press the real key
                    # only after the link has focus in the loaded document.
                    page.wait_for_load_state("load")
                    receipt_link = page.locator("#open-receipt-financial-evidence")
                    receipt_link.focus()
                    expect(receipt_link).to_be_focused()
                    page.keyboard.press("Enter")
                    expect(page).to_have_url(origin + report)
                except AssertionError as error:
                    trace = page.evaluate("window.__receiptKeyboardTrace?.() || null")
                    error.add_note(f"Receipt keyboard trace: {trace!r}")
                    raise
                expect(page.locator("#receipt-sales")).to_have_text("120,00 €")
                expect(page.locator("#receipt-recovery")).to_have_text("30,00 €")
                expect(page.locator("#receipt-procurement")).to_have_text("70,00 €")
                expect(page.locator("#receipt-margin")).to_contain_text("Offen")
                expect(page.locator("#receipt-members li")).to_have_count(3)
                positions = page.locator("#receipt-invoiced-positions")
                positions.locator("summary").press("Enter")
                expect(positions.locator("li")).to_have_count(2)
                for width in (320, 390):
                    page.set_viewport_size({"width": width, "height": 900})
                    self.assertLessEqual(page.locator("#main-content").evaluate("el => el.scrollWidth"), width)
                positions.locator('[data-receipt-invoice-position="2"]').press("Enter")
                expect(page).to_have_url(origin + second_position)
                expect(page.locator("#invoice-position-2")).to_contain_text("RAM 8 GB")
                page.go_back()
                page.get_by_role("link", name="Zur Ereigniskette").press("Enter")
                expect(page.locator("#lot-chain-timeline")).to_be_visible()
            finally:
                browser.close()
