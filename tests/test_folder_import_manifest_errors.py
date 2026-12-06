"""Bounded folder import manifests reject malformed JSON without server errors."""
from __future__ import annotations

import json
import sys
import unittest

from app import folder_import_validation as validation


class FolderImportManifestErrorsTest(unittest.TestCase):
    def test_string_manifests_reject_parser_failures(self):
        nested = "[" * (sys.getrecursionlimit() + 100) + "]" * (sys.getrecursionlimit() + 100)
        oversized_integer = "[" + "9" * 5000 + "]"
        for decode in (validation.decode_relative_path_manifest, validation.decode_source_identity_manifest):
            for payload in (nested, oversized_integer, "[", "\ud800", "[true]", "[[]]"):
                with self.subTest(decoder=decode.__name__, payload=repr(payload[:20])):
                    decoded, error = decode(payload, 1)
                    self.assertIsNone(decoded)
                    self.assertTrue(error)

    def test_valid_string_manifests_and_optional_identity_remain_supported(self):
        paths = ["root/a.txt", "root/b.txt"]
        identities = ["a" * 64, ""]
        self.assertEqual((paths, None), validation.decode_relative_path_manifest(json.dumps(paths), 2))
        self.assertEqual((identities, None), validation.decode_source_identity_manifest(json.dumps(identities), 2))
        self.assertEqual((["", ""], None), validation.decode_source_identity_manifest(None, 2))


if __name__ == "__main__":
    unittest.main()
