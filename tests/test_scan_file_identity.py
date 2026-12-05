"""SQLite keeps full file identities from Windows and large device numbers."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.document_store import DocumentStore


class _WideStat:
    def __init__(self, base, inode):
        self.base = base
        self.st_dev = 2 ** 80 + 17
        self.st_ino = inode
        self.st_mtime_ns = 1_767_225_600_000_000_000

    def __getattr__(self, name):
        return getattr(self.base, name)


class ScanFileIdentityTests(unittest.TestCase):
    def test_wide_ids_keep_distinct_documents_and_track_moves(self):
        with tempfile.TemporaryDirectory() as root:
            a = Path(root) / "one.txt"
            b = Path(root) / "two.txt"
            renamed = Path(root) / "renamed.txt"
            a.write_bytes(b"abc")
            b.write_bytes(b"xyz")
            store = DocumentStore(root)
            store.initialize()
            real_stat = Path.stat
            first_id = 2 ** 96 + 1024
            second_id = first_id + 2 ** 64

            def wide_stat(path, *args, **kwargs):
                stat = real_stat(path, *args, **kwargs)
                if path in {a, b, renamed}:
                    return _WideStat(stat, second_id if path == b else first_id)
                return stat

            with patch.object(Path, "stat", wide_stat):
                store._scan_file(a)
                store._scan_file(b)
                id_a = store.get_document(a)["document_id"]
                id_b = store.get_document(b)["document_id"]
                self.assertNotEqual(id_a, id_b)
                self.assertEqual(store._scan_file(b), (False, False, False))
                a.rename(renamed)
                store._scan_file(renamed)
                self.assertEqual(store.get_document(renamed)["document_id"], id_a)
                self.assertEqual(store.get_document(b)["document_id"], id_b)
                with store._db() as db:
                    rows = db.execute("SELECT relative_path, typeof(device), typeof(inode) FROM scan_file ORDER BY relative_path").fetchall()
                self.assertEqual([tuple(row) for row in rows], [
                    ("renamed.txt", "text", "text"), ("two.txt", "text", "text"),
                ])
