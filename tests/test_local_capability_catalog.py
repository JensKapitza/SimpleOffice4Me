from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import local_system_status


class LocalCapabilityCatalogTests(unittest.TestCase):
    def catalog(self, root, allowed=True):
        return local_system_status.local_capability_catalog(
            root, documents_allowed=allowed, document_browser_url="/documents/",
        )

    def test_available_catalog_has_named_values_and_no_paths(self):
        with tempfile.TemporaryDirectory() as root:
            entries = self.catalog(root)
            encoded = json.dumps(entries)
        self.assertEqual({"clock", "storage", "smart", "documents"}, set(entries))
        self.assertEqual("status", entries["clock"]["kind"])
        self.assertEqual("available", entries["clock"]["status"])
        self.assertEqual("available", entries["storage"]["status"])
        self.assertEqual({"total", "used", "free"}, set(entries["storage"]["value"]))
        self.assertGreater(entries["storage"]["value"]["total"], 0)
        self.assertEqual({"kind": "status", "status": "unavailable"}, entries["smart"])
        self.assertEqual({"kind": "web", "status": "available", "href": "/documents/"}, entries["documents"])
        self.assertNotIn(root, encoded)

    def test_denial_omits_values_and_link_without_probe(self):
        with patch("app.local_system_status.document_storage_usage", side_effect=AssertionError("denied probe")):
            entries = self.catalog("unused", allowed=False)
        self.assertEqual({"kind": "status", "status": "denied"}, entries["storage"])
        self.assertEqual({"kind": "web", "status": "denied"}, entries["documents"])
        self.assertEqual("available", entries["clock"]["status"])

    def test_missing_storage_does_not_remove_authorized_browser(self):
        with tempfile.TemporaryDirectory() as root:
            missing = Path(root) / "absent"
            entries = self.catalog(missing)
            self.assertFalse(missing.exists())
        self.assertEqual({"kind": "status", "status": "unavailable"}, entries["storage"])
        self.assertEqual("available", entries["documents"]["status"])
        self.assertEqual("/documents/", entries["documents"]["href"])
