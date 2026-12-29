"""Actual multi-original statement review and one-row nonmonetary commit."""
from io import BytesIO
import shutil
import unittest
from unittest.mock import patch

from reportlab.pdfgen import canvas

from app import app, db
from app.finance_scan_evidence_links import ScanEvidenceLinks
from app.finance_store import FinanceStore
from app.v2.storage_runtime import replace_document
from app.virtual_filesystem import VirtualFileSystem
from tests import test_finance_scan_review_http as review_fixture


def folio_pdf(number, *, opening=None, closing=None, extra_page=False, label=None):
    target = BytesIO()
    writer = canvas.Canvas(target, pagesize=(400, 600))
    writer.drawString(280, 550, f"Seite {number} / 3")
    if opening is not None:
        writer.drawString(35, 505, f"Alter Saldo {opening} EUR")
    if closing is not None:
        writer.drawString(35, 75, f"Endsaldo {closing} EUR")
    writer.drawString(35, 380, "01.11.2026")
    writer.drawString(115, 380, label or f"Synthetic page {number}")
    writer.drawString(275, 380, "-5,00")
    writer.showPage()
    if extra_page:
        writer.drawString(35, 380, "Unsupported extra physical page")
        writer.showPage()
    writer.save()
    return target.getvalue()


@unittest.skipUnless(shutil.which("pdftotext"), "local Poppler required")
class ScanMultiReviewHTTPTests(unittest.TestCase):
    def setUp(self):
        self.review = review_fixture.ScanReviewHTTPTests()
        self.review.setUp()
        self.addCleanup(self.review.doCleanups)
        self.base, self.client, self.url = self.review.base, self.review.client, self.review.url
        self.registry = self.review.registry
        self.tx1, self.tx2 = self.base.booking("one"), self.base.booking("two")
        self.sources = [self.original(n, f"separate-{n}.pdf") for n in (1, 2, 3)]
        self.fields = self.review.fields.copy()
        self.select((self.sources[2], self.sources[0], self.sources[1]))

    def original(self, number, name, **options):
        doc = self.base.documents.import_upload(BytesIO(folio_pdf(number, **options)), name, "owner")
        folder = self.base.folder + "/" + name.removesuffix(".pdf")
        doc = self.base.documents.move_document(doc["document_id"], folder, "owner")
        with app.app_context():
            VirtualFileSystem(self.base.root, administrators=("owner",)).set_grants(
                folder, {"owner": "manage", self.base.actor: "read"}, "owner", inherit=False)
        return doc

    def select(self, sources):
        for i in range(4):
            self.fields.pop(f"source_{i}", None)
            self.fields.pop(f"page_{i}", None)
        for i, doc in enumerate(sources):
            self.fields[f"source_{i}"] = f"{doc['document_id']}:{doc['sha256']}"
            self.fields[f"page_{i}"] = "1"

    def preview(self):
        return self.client.post(self.url, data=self.fields)

    def form(self, result, selector):
        form = self.review.parse(result).select_one(selector)
        self.assertIsNotNone(form)
        return {el["name"]: el.get("value", "") for el in form.select("input[type=hidden][name]")}

    def compare(self, preview=None, selector="1:0", **changes):
        preview = preview or self.preview()
        self.assertEqual(200, preview.status_code)
        fields = self.form(preview, "#scan-row-review")
        return self.client.post(self.url, data={**fields, "review_row": selector, **changes})

    def review_booking(self, compared, tx=None, **changes):
        fields = self.form(compared, "form:has(input[name=review_digest])")
        return self.client.post(self.url, data={**fields, "review_transaction": tx or self.tx1, **changes})

    def receipt(self, selector="1:0", tx=None):
        compared = self.compare(selector=selector)
        self.assertEqual(200, compared.status_code)
        result = self.review_booking(compared, tx)
        self.assertEqual(200, result.status_code)
        doc = self.review.parse(result)
        self.assertFalse(doc.select_one("#scan-confirm-link").has_attr("checked"))
        return doc.select_one("#scan-review-receipt")["value"]

    def confirm(self, token):
        return self.client.post(self.url, data={"source_action": "confirm_link",
            "_csrf_token": self.fields["_csrf_token"], "review_token": token, "confirm_link": "1"})

    def links(self):
        with self.base.finance._db() as conn:
            table = conn.execute("SELECT 1 FROM sqlite_master WHERE name='finance_scan_evidence_link'").fetchone()
            rows = conn.execute("SELECT * FROM finance_scan_evidence_link ORDER BY evidence_id").fetchall() if table else ()
            return tuple(dict(row) for row in rows)

    def original_state(self):
        result = []
        for doc in self.sources:
            path = self.base.root / doc["last_path"]
            stat = path.stat()
            result.append((path.read_bytes(), stat.st_ino, stat.st_mtime_ns))
        return result

    def test_complete_reversed_three_originals_explicit_one_row_and_same_amount_choices(self):
        before, originals = self.base.money_snapshot(), self.original_state()
        with self.client.session_transaction() as state:
            state["simpleoffice_language"] = "en"
        preview = self.preview()
        self.assertEqual(200, preview.status_code)
        dom = self.review.parse(preview)
        self.assertEqual(["0:0", "1:0", "2:0"], [el["value"] for el in dom.select("button[name=review_row]")])
        compared = self.compare(preview)
        self.assertEqual(200, compared.status_code)
        self.assertIn("separate-2.pdf", compared.get_data(as_text=True))
        self.assertIn("Complete selected statement", compared.get_data(as_text=True))
        options = self.review.parse(compared).select("input[name=review_transaction]")
        self.assertEqual({self.tx1, self.tx2}, {el["value"] for el in options})
        self.assertFalse(any(el.has_attr("checked") for el in options))
        result = self.review_booking(compared)
        self.assertEqual(200, result.status_code)
        token = self.review.parse(result).select_one("#scan-review-receipt")["value"]
        pending, = self.registry._pending.values()
        self.assertEqual(tuple(doc["document_id"] for doc in (self.sources[2], self.sources[0], self.sources[1])),
                         tuple(source.document_id for source in pending.target.batch.sources))
        self.assertRegex(pending.target.batch.snapshot_digest, r"^[0-9a-f]{64}$")
        self.assertRegex(pending.target.batch.candidates_digest, r"^[0-9a-f]{64}$")
        self.assertEqual((), self.links())
        saved = self.confirm(token)
        self.assertEqual(200, saved.status_code)
        self.assertIn(b"Evidence link saved; booking unchanged", saved.data)
        self.assertEqual(403, self.confirm(token).status_code)
        row, = self.links()
        self.assertEqual((self.tx1, self.sources[1]["document_id"], self.sources[1]["sha256"], 1),
                         (row["transaction_id"], row["document_id"], row["revision_sha256"], row["physical_page"]))
        url = self.url.removesuffix("/statements/scan-batch") + f"/transactions/{self.tx1}/sources/{row['evidence_id']}/original"
        with self.client.get(url, buffered=False) as original:
            self.assertEqual(200, original.status_code)
            self.assertEqual(originals[1][0], original.get_data())
        # Another row in the same statement may not reuse that booking.
        self.assertEqual(409, self.confirm(self.receipt("0:0", self.tx1)).status_code)
        with self.client.session_transaction() as state:
            state["simpleoffice_language"] = "de"
        self.assertEqual(200, self.confirm(self.receipt("0:0", self.tx2)).status_code)
        self.assertEqual(2, len(self.links()))
        self.assertEqual(before, self.base.money_snapshot())
        self.assertEqual(originals, self.original_state())

    def test_incomplete_duplicate_conflicted_or_multi_physical_source_has_no_review(self):
        duplicate = self.original(2, "duplicate-2.pdf", label="Another page")
        multi = self.original(3, "multi.pdf", extra_page=True)
        layout = {**self.base.profile.layout, "statement": {**self.base.profile.layout["statement"],
                   "opening": [.04, .13, .65, .22], "closing": [.04, .83, .65, .95]}}
        profile = self.base.profiles.save(self.base.owner, self.base.target.folder_id,
                    self.base.target.folder_id, layout, expected_version=self.base.profile.version)
        self.fields["profile"] = f"{self.base.target.folder_id}:{profile.version}:{profile.digest}"
        balance1 = self.original(1, "balance-1.pdf", opening="100,00", closing="95,00")
        balance2 = self.original(2, "balance-2.pdf", opening="96,00", closing="91,00")
        balance3 = self.original(3, "balance-3.pdf", opening="91,00", closing="86,00")
        before = self.base.money_snapshot()
        for sources in ((self.sources[0], self.sources[2]), (self.sources[0], self.sources[1], duplicate),
                        (self.sources[0], self.sources[1], multi), (balance1, balance2, balance3)):
            self.select(sources)
            preview = self.preview()
            self.assertEqual(200, preview.status_code)
            self.assertFalse(self.review.parse(preview).select("button[name=review_row]"))
            forged = self.client.post(self.url, data={**self.fields, "source_action": "compare",
                         "review_row": "0:0", "review_batch_digest": "0"*64})
            self.assertNotEqual(200, forged.status_code)
            self.assertIsNone(self.review.parse(forged).select_one("#scan-review-receipt"))
        self.assertEqual({}, self.registry._pending)
        self.assertEqual((), self.links())
        self.assertEqual(before, self.base.money_snapshot())

    def test_candidate_set_drift_between_comparison_revision_and_confirmation(self):
        compared = self.compare()
        self.assertEqual(200, compared.status_code)
        self.base.booking("new-candidate")
        denied = self.review_booking(compared)
        self.assertEqual(409, denied.status_code)
        self.assertIsNone(self.review.parse(denied).select_one("#scan-review-receipt"))
        token = self.receipt()
        self.base.booking("later-candidate")
        self.assertEqual(403, self.confirm(token).status_code)
        self.assertEqual({}, self.registry._pending)
        self.assertEqual((), self.links())

        token = self.receipt()
        original_confirm = ScanEvidenceLinks.confirm
        def intervening_candidate(store, *args, **kwargs):
            with self.base.finance._db() as conn:
                conn.execute("UPDATE finance_bank_transaction SET purpose='Changed other candidate' WHERE transaction_id=?", (self.tx2,))
            return original_confirm(store, *args, **kwargs)
        with patch.object(ScanEvidenceLinks, "confirm", intervening_candidate):
            self.assertEqual(403, self.confirm(token).status_code)
        self.assertEqual((), self.links())

    def test_nonselected_source_revision_profile_and_session_change_denied(self):
        token = self.receipt()
        with app.app_context():
            replace_document(self.base.root, "owner", self.sources[0]["document_id"],
                             folio_pdf(1, label="Changed nonselected"),
                             expected_version=self.sources[0]["sha256"])
        self.assertEqual(403, self.confirm(token).status_code)
        self.sources[0] = self.base.documents.get_document(self.sources[0]["document_id"])
        self.select((self.sources[2], self.sources[0], self.sources[1]))
        token = self.receipt()
        layout = self.base.profile.layout
        profile = self.base.profiles.save(self.base.owner, self.base.target.folder_id, self.base.target.folder_id,
                              {**layout, "statement": {**layout["statement"], "booking_band": [.29,.60]}},
                              expected_version=self.base.profile.version)
        self.assertEqual(403, self.confirm(token).status_code)
        self.fields["profile"] = f"{self.base.target.folder_id}:{profile.version}:{profile.digest}"
        token = self.receipt()
        with app.app_context():
            conn = db.get_db()
            conn.execute("UPDATE user SET auth_version=auth_version+1 WHERE username=?", (self.base.actor,))
            conn.commit()
        self.assertNotEqual(200, self.confirm(token).status_code)
        self.assertEqual((), self.links())

    def test_nonselected_acl_revocation_and_post_insert_raw_change_roll_back(self):
        from pathlib import Path
        token = self.receipt()
        folder = str(Path(self.sources[0]["last_path"]).parent)
        with app.app_context():
            VirtualFileSystem(self.base.root, administrators=("owner",)).set_grants(
                folder, {"owner": "manage"}, "owner", inherit=False)
        self.assertEqual(403, self.confirm(token).status_code)
        self.assertEqual((), self.links())
        with app.app_context():
            VirtualFileSystem(self.base.root, administrators=("owner",)).set_grants(
                folder, {"owner": "manage", self.base.actor: "read"}, "owner", inherit=False)
        token = self.receipt()
        before = self.base.money_snapshot()
        original_audit = FinanceStore._audit
        path = self.base.root / self.sources[0]["last_path"]
        original = path.read_bytes()
        def raw_change(store, connection, actor, event, entity_type, entity_id, data=None):
            original_audit(store, connection, actor, event, entity_type, entity_id, data)
            if event == "scan_evidence_confirmed":
                path.write_bytes(folio_pdf(1, label="External synthetic change"))
        try:
            with patch.object(FinanceStore, "_audit", raw_change):
                self.assertEqual(403, self.confirm(token).status_code)
            self.assertEqual((), self.links())
            self.assertEqual(before, self.base.money_snapshot())
        finally:
            path.write_bytes(original)


    def test_nonselected_acl_revoked_during_saved_response_no_leak_or_compensation(self):
        from pathlib import Path
        from app.finance_scan_review_web import render_template
        token = self.receipt()
        before = self.base.money_snapshot()
        folder = str(Path(self.sources[0]["last_path"]).parent)

        def render_then_revoke(*args, **kwargs):
            result = render_template(*args, **kwargs)
            if kwargs.get("link") is not None:
                with app.app_context():
                    VirtualFileSystem(self.base.root, administrators=("owner",)).set_grants(
                        folder, {"owner": "manage"}, "owner", inherit=False)
            return result
        with patch("app.finance_scan_review_web.render_template", side_effect=render_then_revoke):
            result = self.confirm(token)
        self.assertEqual(409, result.status_code)
        self.assertEqual("no-store", result.headers["Cache-Control"])
        for doc in self.sources:
            self.assertNotIn(doc["document_id"], result.get_data(as_text=True))
            self.assertNotIn(doc["sha256"], result.get_data(as_text=True))
        self.assertNotIn(self.tx1, result.get_data(as_text=True))
        saved, = self.links()
        self.assertEqual(self.sources[1]["document_id"], saved["document_id"])
        self.assertEqual(before, self.base.money_snapshot())
        self.assertEqual(403, self.confirm(token).status_code)
        # Later canonical evidence reads retain their existing contract:
        # only the still-authorized selected original is a stored link.
        url = self.url.removesuffix("/statements/scan-batch") + f"/transactions/{self.tx1}/sources/{saved['evidence_id']}/original"
        with self.client.get(url, buffered=False) as original:
            self.assertEqual(200, original.status_code)
            self.assertEqual((self.base.root / self.sources[1]["last_path"]).read_bytes(), original.get_data())

    def test_identical_recognized_row_on_two_sources_cannot_swap_after_compare(self):
        same = [self.original(n, f"same-row-{n}.pdf", label="Exactly same visible row") for n in (1, 2, 3)]
        self.select((same[2], same[0], same[1]))
        preview = self.preview()
        first = self.compare(preview, selector="0:0")
        second = self.compare(preview, selector="1:0")
        self.assertEqual((200, 200), (first.status_code, second.status_code))
        before = self.base.money_snapshot()
        tampered = self.review_booking(first, review_row="1:0")
        self.assertEqual(409, tampered.status_code)
        self.assertIsNone(self.review.parse(tampered).select_one("#scan-review-receipt"))
        self.assertNotEqual(self.form(first, "form:has(input[name=review_digest])")["review_digest"],
                            self.form(second, "form:has(input[name=review_digest])")["review_digest"])
        self.assertEqual({}, self.registry._pending)
        self.assertEqual((), self.links())
        self.assertEqual(before, self.base.money_snapshot())

    def test_complete_multi_preview_late_nonselected_acl_revocation_never_releases(self):
        from pathlib import Path
        from app.finance_scan_batch_web import render_template
        folder = str(Path(self.sources[0]["last_path"]).parent)

        def render_then_revoke(*args, **kwargs):
            result = render_template(*args, **kwargs)
            if kwargs.get("review_batch"):
                with app.app_context():
                    VirtualFileSystem(self.base.root, administrators=("owner",)).set_grants(
                        folder, {"owner": "manage"}, "owner", inherit=False)
            return result
        with patch("app.finance_scan_batch_web.render_template", side_effect=render_then_revoke):
            result = self.preview()
        self.assertIn(result.status_code, (403, 409))
        self.assertEqual("no-store", result.headers["Cache-Control"])
        for doc in self.sources:
            self.assertNotIn(doc["document_id"], result.get_data(as_text=True))
            self.assertNotIn(doc["sha256"], result.get_data(as_text=True))
        self.assertFalse(self.review.parse(result).select("button[name=review_row]"))
        self.assertEqual({}, self.registry._pending)
        self.assertEqual((), self.links())
