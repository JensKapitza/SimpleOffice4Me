"""Keep import preflight and saved provenance validation consistent."""
import unittest
from types import SimpleNamespace

from app.folder_import_validation import valid_stored_source_path, validate_upload_batch


class FolderImportPathProvenanceTests(unittest.TestCase):
    def test_control_character_rejects_entire_batch_before_storage(self):
        for path in ("root/bad\x7f/a.txt", "root/bad\x7f.txt", "bad\x7f.txt", "root\\bad\x7f\\a.txt"):
            canonical = path.replace(chr(92), "/")
            name = canonical.rsplit("/", 1)[-1]
            self.assertFalse(valid_stored_source_path(canonical, name))
            for paths in (["root/safe.txt", path], [path, "root/safe.txt"]):
                with self.subTest(paths=paths):
                    files = [SimpleNamespace(filename=p.replace(chr(92), "/").rsplit("/", 1)[-1])
                             for p in paths]
                    self.assertIsNotNone(validate_upload_batch(files, paths, folder_import=True))

    def test_renderable_paths_and_normalized_separators_remain_supported(self):
        for path in ("root/caf\u00e9.txt", "root\\my folder\\a.txt", "loose.txt", "root/my\u00a0file.txt"):
            canonical = path.replace(chr(92), "/")
            name = canonical.rsplit("/", 1)[-1]
            with self.subTest(path=path):
                self.assertTrue(valid_stored_source_path(canonical, name))
                self.assertIsNone(validate_upload_batch([SimpleNamespace(filename=name)], [path], folder_import=True))

    def test_flat_upload_behavior_is_unchanged(self):
        self.assertIsNone(validate_upload_batch([SimpleNamespace(filename="file.txt\u00a0")], [], folder_import=False))


if __name__ == "__main__":
    unittest.main()
