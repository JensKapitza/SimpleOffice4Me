"""Read-only duplicate lookup regression tests using real SQLite indexes."""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.folder_import_preview_index import preview_content_hashes


class FolderImportPreviewIndexTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve() / "store"
        control = root / ".simpleoffice-meta"
        self.store = SimpleNamespace(root=root, index_path=control / "index.sqlite3",
                                     documents=control / "documents")

    def create_index(self, *documents):
        self.store.documents.mkdir(parents=True)
        with closing(sqlite3.connect(self.store.index_path)) as db:
            db.execute("CREATE TABLE document_listing (document_id TEXT PRIMARY KEY, path TEXT NOT NULL)")
            db.execute("""CREATE TABLE scan_file (relative_path TEXT PRIMARY KEY,
                       document_id TEXT NOT NULL, sha256 TEXT NOT NULL, size INTEGER NOT NULL)""")
            for metadata in documents:
                document_id = metadata["document_id"]
                metadata = {"last_path": f"{document_id}.txt", **metadata}
                path = metadata["last_path"]
                db.execute("INSERT INTO document_listing VALUES (?, ?)", (document_id, path))
                db.execute("INSERT INTO scan_file VALUES (?, ?, ?, ?)",
                           (path, document_id, metadata["sha256"], 5))
                (self.store.documents / f"{document_id}.json").write_text(
                    json.dumps(metadata), encoding="utf-8"
                )
            db.commit()

    def test_missing_index_does_not_initialize_store(self):
        self.assertEqual((set(), True), preview_content_hashes(self.store, 10))
        self.assertFalse(self.store.root.exists())

    def test_shared_hashes_only_and_no_recovery_writes(self):
        self.create_index(
            {"document_id": "ordinary", "sha256": "ab" * 32},
            {"document_id": "chat", "sha256": "cd" * 32,
             "attributes": {"chat_attachment": {"visibility": "chat"}}},
            {"document_id": "mail", "sha256": "ef" * 32,
             "last_path": "email/" + "a" * 32 + "/message.eml"},
        )
        manifest = self.store.index_path.parent / "webdav-collection-trash" / "pending" / "manifest.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text('{"state":"pending"}', encoding="utf-8")
        before = {path: path.read_bytes() for path in self.store.root.rglob("*") if path.is_file()}
        self.assertEqual(({("ab" * 32, 5)}, False), preview_content_hashes(self.store, 3))
        self.assertEqual(before, {path: path.read_bytes() for path in self.store.root.rglob("*") if path.is_file()})

    def test_cap_and_unreadable_metadata_are_unknown(self):
        self.create_index({"document_id": "a", "sha256": "ab" * 32},
                          {"document_id": "b", "sha256": "cd" * 32})
        self.assertEqual((set(), True), preview_content_hashes(self.store, 1))
        self.assertEqual(({("ab" * 32, 5), ("cd" * 32, 5)}, False), preview_content_hashes(self.store, 2))
        (self.store.documents / "b.json").unlink()
        self.assertEqual((set(), True), preview_content_hashes(self.store, 2))

    def test_shared_match_requires_hash_and_size(self):
        self.create_index({"document_id": "doc", "sha256": "ab" * 32})
        known, unknown = preview_content_hashes(self.store, 10)
        self.assertFalse(unknown)
        self.assertIn(("ab" * 32, 5), known)
        self.assertNotIn(("ab" * 32, 6), known)

    def test_inconsistent_scan_rows_are_unknown(self):
        self.create_index({"document_id": "doc", "sha256": "ab" * 32})
        for statement in (
            "UPDATE scan_file SET size=-1",
            "UPDATE scan_file SET size=1.5",
            "UPDATE scan_file SET sha256='wrong'",
            "UPDATE scan_file SET document_id='other'",
            "UPDATE scan_file SET relative_path='other.txt'",
            "DELETE FROM scan_file",
        ):
            with self.subTest(statement=statement):
                with closing(sqlite3.connect(self.store.index_path)) as db:
                    db.execute(statement)
                    db.commit()
                self.assertEqual((set(), True), preview_content_hashes(self.store, 10))
                with closing(sqlite3.connect(self.store.index_path)) as db:
                    db.execute("DELETE FROM scan_file")
                    db.execute("INSERT INTO scan_file VALUES (?, ?, ?, ?)",
                               ("doc.txt", "doc", "ab" * 32, 5))
                    db.commit()

    def test_private_document_without_scan_entry_is_excluded(self):
        self.create_index(
            {"document_id": "ordinary", "sha256": "ab" * 32},
            {"document_id": "mail", "sha256": "cd" * 32,
             "last_path": "email/" + "a" * 32 + "/message.eml"},
        )
        with closing(sqlite3.connect(self.store.index_path)) as db:
            db.execute("DELETE FROM scan_file WHERE document_id = 'mail'")
            db.commit()
        self.assertEqual(({("ab" * 32, 5)}, False), preview_content_hashes(self.store, 10))

    def test_conflicting_catalog_size_is_unknown(self):
        self.create_index({"document_id": "doc", "sha256": "ab" * 32, "size": 6})
        self.assertEqual((set(), True), preview_content_hashes(self.store, 10))

    def test_invalid_index_is_unknown(self):
        self.store.index_path.parent.mkdir(parents=True)
        self.store.index_path.write_bytes(b"not a database")
        self.assertEqual((set(), True), preview_content_hashes(self.store, 10))
        self.assertEqual(b"not a database", self.store.index_path.read_bytes())

    def test_invalid_visibility_metadata_is_unknown_without_writes(self):
        self.create_index({"document_id": "ordinary", "sha256": "ab" * 32},
                          {"document_id": "suspect", "sha256": "cd" * 32})
        path = self.store.documents / "suspect.json"
        original = json.loads(path.read_text(encoding="utf-8"))
        for attributes in (None, [], "chat", {"chat_attachment": None},
                           {"chat_attachment": {}}, {"chat_attachment": {"visibility": "unknown"}},
                           {"chat_attachment": {"visibility": []}}, {"mail_case_attachment": {}},
                           {"mail_case_attachment": None}):
            with self.subTest(attributes=attributes):
                path.write_text(json.dumps({**original, "attributes": attributes}), encoding="utf-8")
                before = {p: p.read_bytes() for p in self.store.root.rglob("*") if p.is_file()}
                self.assertEqual((set(), True), preview_content_hashes(self.store, 10))
                self.assertEqual(before, {p: p.read_bytes() for p in self.store.root.rglob("*") if p.is_file()})

    def test_explicit_shared_chat_and_legacy_ordinary_documents_match(self):
        self.create_index(
            {"document_id": "legacy", "sha256": "ab" * 32},
            {"document_id": "shared", "sha256": "cd" * 32,
             "attributes": {"chat_attachment": {"visibility": "documents"}}},
            {"document_id": "private", "sha256": "ef" * 32,
             "attributes": {"chat_attachment": {"visibility": "chat"}}},
            {"document_id": "mail", "sha256": "12" * 32,
             "attributes": {"mail_case_attachment": {"case_id": "a" * 32}}},
        )
        self.assertEqual(({("ab" * 32, 5), ("cd" * 32, 5)}, False),
                         preview_content_hashes(self.store, 10))

    def test_duplicate_json_keys_cannot_expose_private_hashes(self):
        self.create_index(
            {"document_id": "ordinary", "sha256": "ab" * 32},
            {"document_id": "suspect", "sha256": "cd" * 32},
        )
        path = self.store.documents / "suspect.json"
        prefix = path.read_text(encoding="utf-8").rstrip()[:-1]
        for suffix in (
            ',"attributes":{"chat_attachment":{"visibility":"chat"}},"attributes":{}',
            ',"attributes":{"mail_case_attachment":{"case_id":"private"}},"attributes":{}',
            ',"attributes":{"chat_attachment":{"visibility":"chat","visibility":"documents"}}',
        ):
            with self.subTest(suffix=suffix):
                path.write_text(prefix + suffix + "}", encoding="utf-8")
                before = {p: p.read_bytes() for p in self.store.root.rglob("*") if p.is_file()}
                self.assertEqual((set(), True), preview_content_hashes(self.store, 10))
                self.assertEqual(before, {p: p.read_bytes() for p in self.store.root.rglob("*") if p.is_file()})
        path.write_text(
            prefix + ',"attributes":{"chat_attachment":{"visibility":"documents"}}}',
            encoding="utf-8",
        )
        self.assertEqual(({("ab" * 32, 5), ("cd" * 32, 5)}, False),
                         preview_content_hashes(self.store, 10))

    def test_oversized_metadata_discards_partial_matches_without_writes(self):
        self.create_index({"document_id": "a", "sha256": "ab" * 32},
                          {"document_id": "b", "sha256": "cd" * 32, "notes": "x" * 4096})
        before = {p: p.read_bytes() for p in self.store.root.rglob("*") if p.is_file()}
        with patch("app.folder_import_preview_index.MAX_PREVIEW_METADATA_BYTES", 1024, create=True):
            self.assertEqual((set(), True), preview_content_hashes(self.store, 10))
        self.assertEqual(before, {p: p.read_bytes() for p in self.store.root.rglob("*") if p.is_file()})

    def test_total_metadata_budget_counts_private_documents_and_exact_bound(self):
        self.create_index({"document_id": "a", "sha256": "ab" * 32},
                          {"document_id": "b", "sha256": "cd" * 32,
                           "attributes": {"chat_attachment": {"visibility": "chat"}}})
        total = sum(p.stat().st_size for p in self.store.documents.glob("*.json"))
        with patch("app.folder_import_preview_index.MAX_PREVIEW_TOTAL_METADATA_BYTES", total - 1, create=True):
            self.assertEqual((set(), True), preview_content_hashes(self.store, 10))
        with patch("app.folder_import_preview_index.MAX_PREVIEW_TOTAL_METADATA_BYTES", total, create=True):
            self.assertEqual(({("ab" * 32, 5)}, False), preview_content_hashes(self.store, 10))

    def test_per_record_exact_byte_limit_is_allowed(self):
        self.create_index({"document_id": "a", "sha256": "ab" * 32})
        size = (self.store.documents / "a.json").stat().st_size
        with patch("app.folder_import_preview_index.MAX_PREVIEW_METADATA_BYTES", size, create=True):
            self.assertEqual(({("ab" * 32, 5)}, False), preview_content_hashes(self.store, 10))

    def test_deadline_discards_partial_matches_without_writes(self):
        self.create_index({"document_id": "a", "sha256": "ab" * 32},
                          {"document_id": "b", "sha256": "cd" * 32})
        before = {p: p.read_bytes() for p in self.store.root.rglob("*") if p.is_file()}
        with patch("app.folder_import_preview_index.monotonic", side_effect=[0, 0, 4], create=True):
            self.assertEqual((set(), True), preview_content_hashes(self.store, 10))
        self.assertEqual(before, {p: p.read_bytes() for p in self.store.root.rglob("*") if p.is_file()})

    def test_deadline_after_final_row_including_private_metadata(self):
        self.create_index({"document_id": "a", "sha256": "ab" * 32,
                           "attributes": {"chat_attachment": {"visibility": "chat"}}})
        with patch("app.folder_import_preview_index.monotonic", side_effect=[0, 0, 3], create=True):
            self.assertEqual((set(), True), preview_content_hashes(self.store, 10))
        with patch("app.folder_import_preview_index.monotonic", return_value=0, create=True):
            self.assertEqual((set(), False), preview_content_hashes(self.store, 10))

    def test_sqlite_progress_handler_interrupts_expired_query(self):
        self.create_index({"document_id": "a", "sha256": "ab" * 32})
        with patch("app.folder_import_preview_index.PREVIEW_SQLITE_PROGRESS_STEPS", 1, create=True), \
             patch("app.folder_import_preview_index.monotonic", side_effect=[0, 4], create=True), \
             patch("app.folder_import_preview_index.open_file_under") as open_metadata:
            self.assertEqual((set(), True), preview_content_hashes(self.store, 10))
        open_metadata.assert_not_called()
