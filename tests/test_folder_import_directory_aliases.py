"""Folder import must not merge or split case-equivalent source directories."""
from __future__ import annotations

import unittest
from types import SimpleNamespace

from app.folder_import_validation import validate_upload_batch


class FolderImportDirectoryAliasesTest(unittest.TestCase):
    def validate(self, paths):
        files = [SimpleNamespace(filename=path.replace(chr(92), "/").rsplit("/", 1)[-1])
                 for path in paths]
        return validate_upload_batch(files, paths, folder_import=True)

    def test_conflicting_directory_spelling(self):
        for paths in (
            ["Root/a.txt", "root/b.txt"],
            ["root/Reports/a.txt", "root/reports/b.txt"],
            ["root/Straße/a.txt", "root/STRASSE/b.txt"],
            ["root/Reports/a.txt", "root\\reports\\nested\\b.txt"],
        ):
            for ordered in (paths, list(reversed(paths))):
                with self.subTest(paths=ordered):
                    self.assertIsNotNone(self.validate(ordered))

    def test_consistent_directories_and_distinct_parent_paths(self):
        self.assertIsNone(self.validate([
            "Root/Reports/a.txt", "Root\\Reports\\b.txt", "Root/Reports/sub/c.txt",
            "Root/Other/reports/d.txt", "Other/Reports/e.txt", "loose.txt",
        ]))
        self.assertIsNotNone(self.validate(["Root/Reports/a.txt", "Root/Reports/A.txt"]))
        self.assertIsNotNone(self.validate(["Root/Reports", "Root/Reports/a.txt"]))


if __name__ == "__main__":
    unittest.main()
