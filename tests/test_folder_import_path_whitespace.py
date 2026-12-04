"""Prevent a storage-normalized name from differing from the import manifest."""
from __future__ import annotations

import unittest
from types import SimpleNamespace

from app.folder_import_validation import validate_upload_batch


class FolderImportPathWhitespaceTests(unittest.TestCase):
    def test_trailing_whitespace_cannot_be_silently_removed(self):
        for suffix in (" ", "\u00a0", "\u2003", "\u202f", "\u3000"):
            for path in (f"root/file.txt{suffix}", f"root/folder{suffix}/file.txt"):
                with self.subTest(path=path):
                    files = [SimpleNamespace(filename="safe.txt"),
                             SimpleNamespace(filename=path.rsplit("/", 1)[-1])]
                    self.assertIsNotNone(validate_upload_batch(
                        files, ["root/safe.txt", path], folder_import=True,
                    ))

    def test_legacy_flat_upload_validation_is_unchanged(self):
        files = [SimpleNamespace(filename="file.txt\u00a0")]
        self.assertIsNone(validate_upload_batch(files, [], folder_import=False))

    def test_inner_whitespace_and_unicode_are_not_normalized(self):
        paths = ["root/my\u00a0file.txt", "root/my\u2003folder/a.txt", "root/caf\u00e9.txt"]
        files = [SimpleNamespace(filename=path.rsplit("/", 1)[-1]) for path in paths]
        self.assertIsNone(validate_upload_batch(files, paths, folder_import=True))


if __name__ == "__main__":
    unittest.main()
