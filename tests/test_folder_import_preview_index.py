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
            db.execute("CREATE TABLE document_listing (document_id TEXT PRIMARY KEY)")
            for metadata in documents:
                document_id = metadata["document_id"]
                db.execute("INSERT INTO document_listing VALUES (?)", (document_id,))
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
        self.assertEqual(({"ab" * 32}, False), preview_content_hashes(self.store, 3))
        self.assertEqual(before, {path: path.read_bytes() for path in self.store.root.rglob("*") if path.is_file()})

    def test_cap_and_unreadable_metadata_are_unknown(self):
        self.create_index({"document_id": "a", "sha256": "ab" * 32},
                          {"document_id": "b", "sha256": "cd" * 32})
        self.assertEqual((set(), True), preview_content_hashes(self.store, 1))
        self.assertEqual(({"ab" * 32, "cd" * 32}, False), preview_content_hashes(self.store, 2))
        (self.store.documents / "b.json").unlink()
        self.assertEqual((set(), True), preview_content_hashes(self.store, 2))

    def test_invalid_index_is_unknown(self):
        self.store.index_path.parent.mkdir(parents=True)
        self.store.index_path.write_bytes(b"not a database")
        self.assertEqual((set(), True), preview_content_hashes(self.store, 10))
        self.assertEqual(b"not a database", self.store.index_path.read_bytes())
