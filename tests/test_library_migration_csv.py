"""Synthetic, non-destructive CSV fixtures for library migration."""
import unittest

from app.library.migration_csv import (
    MAX_CSV_BYTES, MAX_DATA_ROWS, CsvMigrationError, book_rows, copy_identity, csv_headers,
    import_plan, preview_identity,
)

BOOKS = """copy_key,printed_title,handwritten_title,isbn,place,shelf_code
fixture-01,Der Testatlas,Unser Atlas,9783161484100,Kinderzimmer,R-01
fixture-02,Der Testatlas,Atlas für unterwegs,9783161484100,Wohnzimmer,R-07
fixture-03,Die Wolkenmappe,Unser Wolkenheft,,Arbeitszimmer,R-12
""".encode()
MAPPING = {
    "copy_key": "copy_key", "title": "printed_title", "handwritten_title": "handwritten_title",
    "isbn": "isbn", "location": "place", "shelf_code": "shelf_code",
}


class LibraryMigrationCsvTests(unittest.TestCase):
    def test_physical_copies_and_no_isbn_remain_distinct(self):
        rows = list(book_rows(BOOKS, MAPPING))
        self.assertEqual([2, 3, 4], [row.first_line for row in rows])
        self.assertFalse(any(row.problem for row in rows))
        self.assertEqual(rows[0].fields["isbn"], rows[1].fields["isbn"])
        self.assertNotIn("isbn", rows[2].fields)
        self.assertEqual(["Kinderzimmer", "Wohnzimmer", "Arbeitszimmer"],
                         [row.fields["location"] for row in rows])
        self.assertEqual(["Unser Atlas", "Atlas für unterwegs", "Unser Wolkenheft"],
                         [row.fields["handwritten_title"] for row in rows])
        ids = [copy_identity("owner-a", "old-shelf", row) for row in rows]
        self.assertEqual(3, len(set(ids)))
        self.assertEqual(ids, [copy_identity("owner-a", "old-shelf", row) for row in book_rows(BOOKS, MAPPING)])
        self.assertNotEqual(ids[0], copy_identity("owner-b", "old-shelf", rows[0]))
        self.assertNotEqual(ids[0], copy_identity("owner-a", "other-shelf", rows[0]))

    def test_source_key_matches_modified_row_but_fingerprint_changes(self):
        before = next(book_rows(BOOKS, MAPPING))
        after = next(book_rows(BOOKS.replace(b"Kinderzimmer", b"Flur"), MAPPING))
        self.assertEqual(copy_identity("a", "old-shelf", before), copy_identity("a", "old-shelf", after))
        self.assertNotEqual(before.fingerprint(), after.fingerprint())

    def test_identical_rows_without_ids_can_be_replayed_as_distinct_occurrences(self):
        rows = list(book_rows(b"Title\nAtlas\nAtlas\n", {"title": "Title"}))
        self.assertEqual(rows[0].fingerprint(), rows[1].fingerprint())
        self.assertNotEqual(copy_identity("a", "import", rows[0]), copy_identity("a", "import", rows[1], occurrence=2))
        self.assertEqual(copy_identity("a", "import", rows[0], occurrence=2),
                         copy_identity("a", "import", rows[1], occurrence=2))

    def test_planner_preview_replay_and_owner_separation(self):
        saved = {}
        preview = list(import_plan(BOOKS, MAPPING, "owner", "source", saved.get))
        self.assertEqual({}, saved)
        self.assertEqual(["new"] * 3, [item.state for item in preview])
        for item in preview:
            saved[item.identity] = item.row.fingerprint()
        replay = list(import_plan(BOOKS, MAPPING, "owner", "source", saved.get))
        self.assertEqual(["already_imported"] * 3, [item.state for item in replay])
        self.assertEqual(["new"] * 3, [item.state for item in import_plan(BOOKS, MAPPING, "other", "source", saved.get)])
        changed = BOOKS.replace(b"Kinderzimmer", b"Flur")
        self.assertEqual("changed_source_record", next(import_plan(changed, MAPPING, "owner", "source", saved.get)).state)

    def test_conflicting_source_key_blocks_both_variants_in_the_input(self):
        shape = {"copy_key": "ID", "title": "Title"}
        data = b"ID,Title\ncopyA,Atlas\ncopyA,New title\ncopyB,Same\ncopyB,Same\n"
        entries = list(import_plan(data, shape, "owner", "source", {}.get))
        self.assertEqual(["conflicting_source_key", "conflicting_source_key", "new", "duplicate_source_key"],
                         [item.state for item in entries])

    def test_malformed_csv_fails_before_any_plan_entry_can_be_used(self):
        malformed = BOOKS + b'"opened quote only'
        with self.assertRaisesRegex(CsvMigrationError, "malformed_csv"):
            next(import_plan(malformed, MAPPING, "owner", "source", lambda _copy: self.fail("lookup too early")))

    def test_bom_semicolon_quoted_cells_unicode_and_isbn10(self):
        content = '\ufeffTitel;ISBN;Text;Ort\r\n"Eine Wolke; ein Atlas";3-161-48410-X;"erste\nzweite";Büro\r\n'.encode()
        self.assertEqual(("Titel", "ISBN", "Text", "Ort"), csv_headers(content, ";"))
        row, = book_rows(content, {"title": "Titel", "isbn": "ISBN", "description": "Text", "location": "Ort"}, ";")
        self.assertEqual("Eine Wolke; ein Atlas", row.fields["title"])
        self.assertEqual("erste\nzweite", row.fields["description"])
        self.assertEqual("9783161484100", row.fields["isbn"])
        self.assertEqual("Büro", row.fields["location"])

    def test_invalid_rows_are_reported_without_hiding_valid_rows(self):
        data = b"Title,ISBN\n,9783161484100\nBroken,9783161484101\nRagged\nAtlas,\n"
        rows = list(book_rows(data, {"title": "Title", "isbn": "ISBN"}))
        self.assertEqual([(2, "missing_title"), (3, "invalid_isbn"), (4, "column_count"), (5, "")],
                         [(row.first_line, row.problem) for row in rows])
        self.assertEqual({"title": "Atlas"}, rows[-1].fields)

    def test_invalid_configuration_and_malformed_source_are_rejected(self):
        for data, mapping, sep, error in (
            (b"Title,title\nAtlas,Atlas\n", {"title": "Title"}, ",", "invalid_header"),
            (b"Title\nAtlas\n", {"title": "Missing"}, ",", "invalid_mapping"),
            (b"Title\nAtlas\n", {"title": "Title", "location": "Title"}, ",", "invalid_mapping"),
            (b"Title\nAtlas\n", {"title": "Title", "owner": "Title"}, ",", "invalid_mapping"),
            (b"Title\nAtlas\n", {"title": "Title"}, "|", "invalid_delimiter"),
            (b"Title\n\xff\n", {"title": "Title"}, ",", "invalid_encoding"),
            (b"Title\n\"unfinished", {"title": "Title"}, ",", "malformed_csv"),
            (b"x" * (MAX_CSV_BYTES + 1), {"title": "Title"}, ",", "invalid_file_size"),
        ):
            with self.subTest(error=error), self.assertRaisesRegex(CsvMigrationError, error):
                list(book_rows(data, mapping, sep))

    def test_preview_hash_covers_input_and_mapping(self):
        identity = preview_identity(BOOKS, ",", MAPPING, "source")
        self.assertEqual(identity, preview_identity(BOOKS, ",", dict(reversed(tuple(MAPPING.items()))), "source"))
        self.assertNotEqual(identity, preview_identity(BOOKS + b"\n", ",", MAPPING, "source"))
        self.assertNotEqual(identity, preview_identity(BOOKS, ";", MAPPING, "source"))
        self.assertNotEqual(identity, preview_identity(BOOKS, ",", {**MAPPING, "title": "other"}, "source"))
        self.assertNotEqual(identity, preview_identity(BOOKS, ",", MAPPING, "other-source"))

    def test_more_than_the_legacy_five_hundred_row_limit_is_parsed(self):
        data = b"Title\n" + b"Atlas\n" * 1203
        self.assertEqual(1203, sum(not row.problem for row in book_rows(data, {"title": "Title"})))

    def test_import_rejects_data_rows_over_the_explicit_cap(self):
        # Unique short rows represent the worst case for identity/fingerprint state.
        records = (f"Title {index}\n" for index in range(MAX_DATA_ROWS + 1))
        data = ("Title\n" + "".join(records)).encode()
        with self.assertRaisesRegex(CsvMigrationError, "too_many_rows"):
            list(book_rows(data, {"title": "Title"}))

    def test_blank_records_also_count_toward_the_row_cap(self):
        data = b"Title\n" + b"\n" * (MAX_DATA_ROWS + 1)
        with self.assertRaisesRegex(CsvMigrationError, "too_many_rows"):
            list(book_rows(data, {"title": "Title"}))


if __name__ == "__main__":
    unittest.main()
