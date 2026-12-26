import unittest

from app.vcard_utils import matched_raw_property_keys


class VcardAmbiguousRawMatchingTests(unittest.TestCase):
    def test_multiple_old_candidates_are_not_arbitrarily_replaced(self):
        for existing in ({"a": "X-CUSTOM:first", "b": "X-CUSTOM:second"},
                         {"b": "X-CUSTOM:second", "a": "X-CUSTOM:first"}):
            with self.subTest(existing=existing):
                self.assertEqual(set(), matched_raw_property_keys(existing, ["X-CUSTOM:new"]))

    def test_multiple_new_candidates_are_not_arbitrarily_paired(self):
        existing = {"a": "X-CUSTOM:old"}
        self.assertEqual(set(), matched_raw_property_keys(existing, ["X-CUSTOM:new1", "X-CUSTOM:new2"]))

    def test_exact_occurrences_and_unique_remaining_replacement(self):
        existing = {"a": "X-CUSTOM:first", "b": "X-CUSTOM:second", "c": "X-OTHER:old"}
        self.assertEqual({"a", "b", "c"}, matched_raw_property_keys(
            existing, ["X-CUSTOM:new", "X-CUSTOM:second", "X-OTHER:new"]))

    def test_duplicate_occurrences_are_not_discarded_by_ambiguous_replacement(self):
        existing = {"a": "X-CUSTOM:same", "b": "X-CUSTOM:same", "c": "X-CUSTOM:same"}
        self.assertEqual({"a"}, matched_raw_property_keys(existing, ["X-CUSTOM:same", "X-CUSTOM:new"]))

    def test_replay_of_retained_values_does_not_add_duplicates(self):
        existing = {"a": "X-CUSTOM:first", "b": "X-CUSTOM:second", "c": "X-CUSTOM:new"}
        self.assertEqual({"c"}, matched_raw_property_keys(existing, ["X-CUSTOM:new"]))
