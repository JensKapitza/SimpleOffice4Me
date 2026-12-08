"""Reject nonportable folder destinations before any batch write."""
import unittest
from types import SimpleNamespace

from app.folder_import_validation import valid_stored_source_path, validate_upload_batch


class FolderImportPortablePathTests(unittest.TestCase):
    def test_windows_reserved_destinations_reject_entire_batch(self):
        for name in ('COM\u00b9.txt', 'lpt\u00b2', 'COM\u00b3.log', 'CON .txt', 'CONIN$', 'conout$.log',
                     'a<b', 'a>b', 'a"b', 'a|b', 'a?b', 'a*b'):
            for path in (f'root/{name}', f'root/{name}/file.txt'):
                with self.subTest(path=path):
                    files = [SimpleNamespace(filename='safe.txt'),
                             SimpleNamespace(filename=path.rsplit('/', 1)[-1])]
                    self.assertIsNotNone(validate_upload_batch(
                        files, ['root/safe.txt', path], folder_import=True,
                    ))

    def test_portable_names_and_legacy_display_remain_supported(self):
        names = ['COM10.txt', 'COM0.txt', 'CONSOLE.txt', 'a[b].txt', 'caf\u00e9 & notes.txt']
        self.assertIsNone(validate_upload_batch(
            [SimpleNamespace(filename=name) for name in names],
            [f'root/{name}' for name in names], folder_import=True,
        ))
        # Previously imported POSIX names must remain visible as metadata.
        self.assertTrue(valid_stored_source_path('root/a?b', 'a?b'))
        self.assertIsNone(validate_upload_batch(
            [SimpleNamespace(filename='a?b')], [], folder_import=False,
        ))


if __name__ == '__main__':
    unittest.main()
