"""Literal metadata query and deterministic case display ordering."""
import unittest
from app.quick_search_metadata import case_member_sort_key, folded_name, name_query


class QuickSearchMetadataTests(unittest.TestCase):
    def test_explicit_name_is_case_insensitive_and_literal(self):
        self.assertEqual((True, "Test"), name_query("Name:Test"))
        self.assertEqual((True, "Test OR x"), name_query('name: "Test OR x"'))
        self.assertEqual((True, ""), name_query("NAME:  "))
        self.assertEqual((False, "tag:Test"), name_query("tag:Test"))
        self.assertEqual((False, "Test"), name_query("Test"))

    def test_unicode_names_and_stable_filename_order(self):
        self.assertEqual(folded_name("Café"), folded_name("CAFE\u0301"))
        rows = [
            {"document_id": "z", "last_path": "a/Z.pdf"},
            {"document_id": "b", "last_path": "z/a.pdf"},
            {"document_id": "a", "last_path": "z/A.pdf"},
        ]
        self.assertEqual(["a", "b", "z"], [row["document_id"] for row in sorted(rows, key=case_member_sort_key)])
        self.assertEqual(["z", "b", "a"], [row["document_id"] for row in rows])
