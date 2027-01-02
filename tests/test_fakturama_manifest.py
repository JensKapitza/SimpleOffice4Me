from __future__ import annotations

import json
import unittest
from decimal import Decimal
from pathlib import Path

from app.fakturama_manifest import MAX_RECORDS, SCHEMAS, example_manifest, preview_manifest
from app.fakturama_preview import MAX_FILE_BYTES, PreviewError, preview_invoice_csv

FIXTURE = Path(__file__).parent / "fixtures" / "fakturama" / "inventory-v1.json"


def payload(data):
    return json.dumps(data, ensure_ascii=False).encode("utf-8")


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(FIXTURE.read_text(encoding="utf-8"))

    def preview(self):
        return preview_manifest(payload(self.data))

    def test_inventory_all_sections_and_no_implicit_recalculation(self):
        result = self.preview()
        self.assertFalse(result.blocked)
        self.assertEqual(set(SCHEMAS), set(result.sections))
        self.assertEqual({"recognized": sum(self.data["source_counts"].values())}, result.counts)
        self.assertEqual(0, result.excluded_documents)
        self.assertEqual(Decimal("119.2500"), result.totals[0]["total_value"])
        self.assertEqual(Decimal("0"), result.totals[1]["paid_value"])
        self.assertEqual(0, result.totals[1]["paid_count"])
        self.assertEqual("0001", result.sections["contacts"][0].values["source_id"])
        self.assertEqual("Mehrzeilig\nMüller", result.sections["positions"][0].values["description"])
        self.assertIsNone(result.sections["contacts"][0].values["website"])
        self.assertEqual("", result.sections["contacts"][0].values["alias"])
        self.assertNotIn("note", result.sections["contacts"][0].values)
        self.assertEqual("declared_present", result.sections["files"][0].values["availability"])

    def test_explicitly_empty_vs_missing(self):
        good = json.loads(example_manifest())
        self.assertFalse(preview_manifest(payload(good)).blocked)
        del good["sections"]["contacts"]
        result = preview_manifest(payload(good))
        self.assertTrue(result.blocked)
        self.assertEqual(["contacts"], result.missing_sections)
        self.assertIn("count:contacts", result.controls)

    def test_duplicate_ids_both_rejected_and_links_block(self):
        self.data["sections"]["contacts"].append({"source_id": "0001"})
        result = self.preview()
        self.assertTrue(all("duplicate_source_id" in row.conflicts for row in result.sections["contacts"]))
        self.assertIn("contact_id", result.sections["addresses"][0].conflicts)
        self.assertIn("count:contacts", result.controls)

    def test_conflict_unknown_fields_missing_receiver_and_totals(self):
        doc = self.data["sections"]["documents"][0]
        doc["secret_password"] = "unknown-secret-value"
        doc["source_document_id"] = "missing"
        self.data["sections"]["receivers"].clear()
        result = self.preview()
        self.assertTrue(result.blocked)
        row = result.sections["documents"][0]
        self.assertIn("secret_password", row.unknown)
        self.assertNotIn("secret_password", row.values)
        self.assertIn("billing_receiver", row.conflicts)
        self.assertIn("source_document_id", row.conflicts)
        self.assertIn("totals:EUR", result.controls)
        self.assertEqual(2, result.excluded_documents)

    def test_unsafe_file_metadata_and_unknown_setting(self):
        f = self.data["sections"]["files"][0]
        f.update(relative_name="../../not-opened", sha256="bad", availability="missing")
        self.data["sections"]["settings"][0].update(key="smtp_password", value="never-display")
        result = self.preview()
        self.assertTrue(result.blocked)
        self.assertIn("relative_name", result.sections["files"][0].invalid)
        self.assertIn("sha256", result.sections["files"][0].invalid)
        self.assertIn("file_not_declared_present", result.sections["files"][0].conflicts)
        self.assertNotIn("value", result.sections["settings"][0].values)
        self.assertIn("pdf_file_id", result.sections["documents"][0].conflicts)
        self.assertEqual(2, result.excluded_documents)

    def test_multiple_billing_snapshots_and_duplicate_positions_block(self):
        self.data["sections"]["receivers"].append({"source_id": "extra", "document_id": "d1",
                                                   "role": "billing", "name": "Duplicate"})
        self.data["sections"]["positions"].append({"source_id": "extra", "document_id": "d1", "position_number": "1"})
        result = self.preview()
        self.assertIn("billing_receiver", result.sections["documents"][0].conflicts)
        self.assertTrue(all("duplicate_position_number" in row.conflicts for row in result.sections["positions"]))
        self.assertTrue(result.blocked)

    def test_unknown_type_and_invalid_money(self):
        self.data["sections"]["documents"][0].update(kind="unknown", total_value="1e3", document_date="2026-02-31")
        result = self.preview()
        self.assertTrue(result.blocked)
        self.assertTrue({"kind", "total_value", "document_date"} <= set(result.sections["documents"][0].invalid))

    def test_wrong_version_duplicate_keys_number_depth_and_size_reject(self):
        for raw, code in (
            (b'{"profile":"x","profile":"y"}', "manifest_duplicate_key"),
            (b'{"x": NaN}', "manifest_number"), (b'{"x": 1.2}', "manifest_number"),
            (b'{"x":' + b'[' * 30 + b'0' + b']' * 30 + b'}', "manifest_structure"),
            (b"\xff", "encoding"), (b"x" * (MAX_FILE_BYTES + 1), "file_size"),
            (example_manifest().replace('"2.2.0"', '"3.0"').encode(), "manifest_profile"),
        ):
            with self.subTest(code=code), self.assertRaisesRegex(PreviewError, f"^{code}$"):
                preview_manifest(raw)
        self.data["sections"]["contacts"] = [{}] * (MAX_RECORDS + 1)
        with self.assertRaisesRegex(PreviewError, "^manifest_limit$"):
            self.preview()

    def test_unknown_section_and_control_mismatch(self):
        self.data["sections"]["future_data"] = []
        self.data["source_totals"][0]["total_value"] = "119.26"
        result = self.preview()
        self.assertTrue(result.blocked)
        self.assertEqual(["future_data"], result.unknown_sections)
        self.assertIn("totals:EUR", result.controls)

    def test_default_settings_require_unambiguous_recognized_target(self):
        for key, target in (("default_vat_id", "taxes"), ("default_payment_id", "payments"),
                            ("default_shipping_id", "shipping")):
            for variant in ("valid", "missing", "wrong_section", "duplicate", "invalid_target", "malformed"):
                with self.subTest(key=key, variant=variant):
                    data = json.loads(example_manifest())
                    value = " 001 " if variant == "malformed" else "001"
                    data["sections"]["settings"] = [{"source_id": "s1", "key": key, "value": value}]
                    candidate = {"source_id": "001"}
                    if variant == "wrong_section":
                        data["sections"]["contacts"] = [candidate]
                    elif variant not in ("missing", "malformed"):
                        data["sections"][target] = [candidate]
                    if variant == "duplicate":
                        data["sections"][target].append({"source_id": "001"})
                    if variant == "invalid_target":
                        candidate["unknown_field"] = "unmapped"
                    data["source_counts"] = {name: len(rows) for name, rows in data["sections"].items()}
                    result = preview_manifest(payload(data))
                    row = result.sections["settings"][0]
                    self.assertEqual(value, row.values["value"])
                    self.assertEqual(variant != "valid", result.blocked)
                    self.assertEqual("recognized" if variant == "valid" else "rejected", row.status)
                    self.assertEqual([] if variant == "valid" else ["value"], row.conflicts)

    def test_optional_defaults_and_unrelated_settings_stay_distinct(self):
        data = json.loads(example_manifest())
        data["sections"]["settings"] = [
            {"source_id": "s1", "key": "default_vat_id"},
            {"source_id": "s2", "key": "default_payment_id", "value": None},
            {"source_id": "s3", "key": "default_shipping_id", "value": ""},
            {"source_id": "s4", "key": "currency", "value": "EUR"},
        ]
        data["source_counts"]["settings"] = 4
        result = preview_manifest(payload(data))
        self.assertFalse(result.blocked)
        rows = result.sections["settings"]
        self.assertNotIn("value", rows[0].values)
        self.assertIsNone(rows[1].values["value"])
        self.assertEqual("", rows[2].values["value"])
        self.assertEqual("EUR", rows[3].values["value"])

    def test_existing_csv_fixture_still_supported(self):
        csv = FIXTURE.with_name("invoices-v1.csv").read_bytes()
        self.assertEqual({"recognized": 1, "unmapped": 1, "rejected": 1}, preview_invoice_csv(csv).counts)
