"""Read-only duplicate lookup regression tests using real SQLite indexes."""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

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
