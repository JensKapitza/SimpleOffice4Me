from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app.crm_commercial import (
    COMMERCIAL_FIELDS, CRM_FILE, commercial_fields, commercial_form_values,
    guard_commercial_merge, without_commercial_values,
)


class CommercialMetadataTests(unittest.TestCase):
    def test_explicit_blank_and_omission_are_distinct(self):
        old = {"gln": "000123", "price_basis": "net", "register_number": "R-001"}
        self.assertEqual(old, commercial_fields({}, old))
        self.assertEqual({"gln": "", "price_basis": "net", "register_number": "R-001"},
                         commercial_fields({"gln": ""}, old))
        self.assertEqual("000098", commercial_fields({"gln": " 000098 "}, {})["gln"])
        self.assertEqual({}, commercial_fields({}, {}))

    def test_validate_only_explicit_allowed_bounded_strings(self):
        self.assertEqual({"gln": "001"}, commercial_form_values({"gln": "001", "secret": "not allowed"}))
        for values in (
            {"price_basis": "taxable"}, {"price_basis": 0}, {"gln": None},
            {"salutation": "A\nB"}, {"webshop_username": "x" * 121},
        ):
            with self.subTest(values=values), self.assertRaises(ValueError):
                commercial_fields(values, {})
        self.assertEqual("gross", commercial_fields({"price_basis": "gross"}, {})["price_basis"])

    def test_general_revision_event_drops_new_private_values(self):
        record = {key: "synthetic-private" for key in COMMERCIAL_FIELDS}
        record["customer_number"] = "CUSTOMER1"
        self.assertEqual({"customer_number": "CUSTOMER1"}, without_commercial_values(record))


class CommercialMergePolicyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.control = Path(temp.name)
        self.target = {"contact_id": "t", "managers": ["Owner"]}
        self.source = {"contact_id": "s", "managers": ["Owner"]}

    def write(self, records):
        (self.control / CRM_FILE).write_text(json.dumps({"records": records}))

    def test_legacy_empty_records_and_unchanged_access_are_allowed(self):
        guard_commercial_merge(self.control, self.target, [self.source])
        self.write({"t": {"gln": "001"}, "s": {"customer_number": "legacy"}})
        guard_commercial_merge(self.control, self.target, [self.source])

    def test_source_data_and_target_permission_expansion_block(self):
        self.write({"s": {"creditworthiness": "private"}})
        with self.assertRaisesRegex(ValueError, "Quellkontakts"):
            guard_commercial_merge(self.control, self.target, [self.source])
        self.write({"t": {"webshop_username": "private"}})
        for manager in ("extra", "owner"):
            with self.assertRaisesRegex(ValueError, "Zugriff"):
                guard_commercial_merge(self.control, self.target,
                                       [self.source, {"contact_id": "u", "managers": [manager]}])

    def test_corrupt_storage_fails_closed(self):
        (self.control / CRM_FILE).write_text("{broken")
        with self.assertRaisesRegex(ValueError, "readable"):
            guard_commercial_merge(self.control, self.target, [self.source])

    def test_duplicate_json_keys_cannot_hide_source_data(self):
        path = self.control / CRM_FILE
        for raw in (
            '{"records":{"s":{"gln":"001"}},"records":{}}',
            '{"records":{"s":{"gln":"001"},"s":{}}}',
            '{"records":{"s":{"gln":"001","gln":""}}}',
        ):
            with self.subTest(raw=raw):
                path.write_text(raw, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "readable"):
                    guard_commercial_merge(self.control, self.target, [self.source])
                self.assertEqual(raw, path.read_text(encoding="utf-8"))
