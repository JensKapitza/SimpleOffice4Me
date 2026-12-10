import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from app.library.catalog_json_preview import FORMAT, preview_catalog_json
from app.library.catalog_export import owned_book_catalog
from app.library.migration_csv import CsvMigrationError
from app.object_store import ObjectStore


class CatalogJsonPreviewTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.book = {"source_id": "book-1", "title": "Bücher im Regal",
                     "metadata": {"isbn": "9783161484100"}, "identities": {},
                     "location": "Ort / Fach 1"}

    def preview(self, books, *, actor="reader", principal="reader", version=1):
        content = json.dumps({"format": FORMAT, "version": version, "books": books}).encode()
        return preview_catalog_json(self.root, content, actor, principal, "catalog-export")

    def test_roundtrip_preview_keeps_equal_isbn_copies_distinct(self):
        repository = ObjectStore(self.root)
        for label in ("Fach 1", "Fach 2"):
            repository.create({"name": "Bücher im Regal", "type": "book", "location": label,
                               "fields": {"isbn": "9783161484100"}}, "source-owner")
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        exported = owned_book_catalog(self.root, "source-owner")
        counts, rows = self.preview(exported["books"])
        self.assertEqual(counts, {"new": 2})
        self.assertEqual({row.row.fields["location"] for row in rows}, {"Fach 1", "Fach 2"})
        self.assertEqual(len({row.identity for row in rows}), 2)
        same_counts, same_rows = self.preview(exported["books"], actor="source-owner", principal="source-owner")
        self.assertEqual(same_counts, {"already_in_own_catalog": 2})
        self.assertEqual({row.row.fields["location"] for row in same_rows}, {"Fach 1", "Fach 2"})
        _, other = self.preview(exported["books"], actor="other", principal="other")
        self.assertTrue({row.identity for row in rows}.isdisjoint({row.identity for row in other}))
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})

    def test_duplicate_and_changed_source_key_are_distinct(self):
        counts, _ = self.preview([self.book, self.book])
        self.assertEqual(counts, {"new": 1, "duplicate_source_key": 1})
        counts, _ = self.preview([self.book, dict(self.book, title="Another title")])
        self.assertEqual(counts, {"conflicting_source_key": 2})
        self.assertFalse(list(self.root.iterdir()))

    def test_bad_version_or_unknown_field_never_partially_previewed(self):
        for version in (True, 1.0, 3):
            with self.subTest(version=version), self.assertRaisesRegex(CsvMigrationError, "unsupported_catalog_format"):
                self.preview([self.book], version=version)
        with self.assertRaisesRegex(CsvMigrationError, "invalid_catalog_record"):
            self.preview([self.book, dict(self.book, owner="other-user")])
        self.assertFalse(list(self.root.iterdir()))

    def test_versioned_description_is_bounded_and_not_a_v1_field(self):
        book = dict(self.book, description="Text\nmit Umbruch")
        counts, rows = self.preview([book], version=2)
        self.assertEqual(counts, {"new": 1})
        self.assertEqual(rows[0].row.fields["description"], book["description"])
        with self.assertRaisesRegex(CsvMigrationError, "invalid_catalog_record"):
            self.preview([book], version=1)
        for value in (None, "x" * 4001):
            with self.subTest(value=type(value)), self.assertRaisesRegex(CsvMigrationError, "invalid_catalog_field"):
                self.preview([dict(book, description=value)], version=2)
        for value in ("\ud800", "A\x00B"):
            with self.subTest(value=repr(value)), self.assertRaisesRegex(CsvMigrationError, "invalid_encoding"):
                self.preview([dict(book, description=value)], version=2)
        self.assertFalse(list(self.root.iterdir()))

    def test_repeated_key_and_invalid_text_are_rejected(self):
        with self.assertRaisesRegex(CsvMigrationError, "duplicate_json_key"):
            preview_catalog_json(self.root, b'{"books":[],"books":[]}', "reader", "reader", "catalog-export")
        for value in ("\ud800", "A\x00B"):
            with self.subTest(value=repr(value)), self.assertRaisesRegex(CsvMigrationError, "invalid_encoding"):
                self.preview([dict(self.book, title=value)])

    def test_uuid_from_file_never_becomes_local_identity(self):
        external = "00000000-0000-4000-8000-000000000001"
        _, rows = self.preview([dict(self.book, identities={"library_copy_id": external})])
        self.assertNotEqual(rows[0].identity, external)
        self.assertNotIn("library_copy_id", rows[0].row.fields)


if __name__ == "__main__":
    unittest.main()
