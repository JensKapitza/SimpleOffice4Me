"""Portable page counts and backwards-compatible source fingerprints."""
import json
import unittest
from unittest.mock import patch

from app.library.catalog_export import owned_book_catalog
from app.library.catalog_json_preview import FORMAT, _MAPPING, _catalog_csv, _source_scope
from app.library.migration_csv import CsvMigrationError, OWNED_JSON_KEYSPACE, book_rows, import_plan


class CatalogPageCountTests(unittest.TestCase):
    @staticmethod
    def content(version, metadata):
        return json.dumps({"format": FORMAT, "version": version, "books": [
            {"source_id": "copy-a", "title": "Atlas", "metadata": metadata, "identities": {}}
        ]}).encode()

    def plan(self, version, metadata, saved=None):
        content = _catalog_csv(self.content(version, metadata))
        return next(import_plan(content, _MAPPING, "owner", _source_scope("books"),
                                (saved or {}).get, keyspace=OWNED_JSON_KEYSPACE))

    def test_export_uses_inventory_page_count_not_legacy_page_range(self):
        item = {"object_id": "copy-a", "name": "Atlas", "type": "book",
                "fields": {"page_count": "245", "pages": "22-40", "internal_note": "private"}}
        with patch("app.library.catalog_export.ObjectStore") as objects, \
             patch("app.library.catalog_export.LibraryStore") as shelves:
            objects.return_value.iter_owned_inventory.return_value = [item]
            shelves.return_value.owned_assignment_paths.return_value = {}
            catalog = owned_book_catalog(None, "owner")
        self.assertEqual(catalog["version"], 3)
        self.assertEqual(catalog["books"][0]["metadata"], {"page_count": "245"})

    def test_version_three_retains_page_count_and_legacy_replay(self):
        old = self.plan(2, {})
        saved = {old.identity: old.row.fingerprint()}
        self.assertEqual(self.plan(3, {}, saved).state, "already_imported")
        self.assertEqual(self.plan(1, {}, saved).state, "already_imported")
        changed = self.plan(3, {"page_count": "xii + 245"}, saved)
        self.assertEqual(changed.row.fields["page_count"], "xii + 245")
        self.assertEqual(changed.identity, old.identity)
        self.assertEqual(changed.state, "changed_source_record")
        self.assertEqual(self.plan(3, {"page_count": "xii + 245"},
                                  {changed.identity: changed.row.fingerprint()}).state, "already_imported")

    def test_version_and_text_boundaries(self):
        for version in (1, 2):
            with self.subTest(version=version), self.assertRaisesRegex(CsvMigrationError, "invalid_catalog_metadata"):
                self.plan(version, {"page_count": "245"})
        for value in (245, None, "x" * 21):
            with self.subTest(value=value), self.assertRaisesRegex(CsvMigrationError, "invalid_catalog_field"):
                self.plan(3, {"page_count": value})
        self.assertEqual(self.plan(3, {"page_count": "x" * 20}).row.fields["page_count"], "x" * 20)
        self.assertEqual(self.plan(3, {"page_count": "2\n45"}).row.problem, "invalid_character")

    def test_csv_mapping_retains_count_and_checks_length(self):
        mapping = {"title": "Title", "page_count": "Count"}
        rows = list(book_rows(b"Title,Count\nAtlas,245\nOther,123456789012345678901\n", mapping))
        self.assertEqual(rows[0].fields, {"title": "Atlas", "page_count": "245"})
        self.assertEqual(rows[1].problem, "field_too_long")
