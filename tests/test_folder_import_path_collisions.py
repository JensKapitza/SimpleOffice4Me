"""Reject contradictory file and directory paths before importing a batch."""
from __future__ import annotations

import unittest
from types import SimpleNamespace

from app.folder_import_validation import validate_upload_batch


class FolderImportPathCollisionTests(unittest.TestCase):
    def validate(self, paths):
        files = [SimpleNamespace(filename=path.replace(chr(92), "/").rsplit("/", 1)[-1])
                 for path in paths]
        return validate_upload_batch(files, paths, folder_import=True)

    def test_file_cannot_also_be_an_ancestor_directory(self):
        cases = (
            ["root/a", "root/a/b.txt"],
            ["root/a/b.txt", "root/a"],
            ["root/A", "ROOT/a/b/c.txt"],
            ["root/a", "root/a-other", "root/a/b.txt"],
            ["root", "root/child.txt"],
            ["root/a", "root\\a\\child.txt"],
        )
        for paths in cases:
            with self.subTest(paths=paths):
                self.assertIsNotNone(self.validate(paths))

    def test_shared_directories_and_prefix_like_siblings_are_valid(self):
        self.assertIsNone(self.validate([
            "root/a", "root/ab/b.txt", "root/ab/c.txt", "root/a-other/d.txt",
            "other/a/b.txt", "loose.txt",
        ]))
        self.assertIsNotNone(self.validate(["root/a.txt", "ROOT/A.txt"]))


if __name__ == "__main__":
    unittest.main()
