"""The document preview is neither a public boot asset nor a publish operation."""
import hashlib
from pathlib import Path
import unittest
from unittest.mock import patch

from tests.test_iso_boot_preview import fixture


class IsoBootPreviewHttpTests(unittest.TestCase):
    def setUp(self):
        from app import app
        from tests.test_simpleoffice_file import SimpleOfficeFileRouteTests
        self.fixture = SimpleOfficeFileRouteTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.client = self.fixture.client
        self.app = app
        self.source = fixture(boot_config=b"# Clonezilla\nlinux toram unsafe-setting=DO-NOT-OUTPUT")
        self.base = self.fixture.address("test.iso", self.source).removesuffix("/simpleoffice-file")
        self.endpoint = self.base + "/iso-boot/preview"
        with self.client.session_transaction() as state:
            self.token = state["_csrf_token"]
        self.fields = {"expected_sha256": hashlib.sha256(self.source).hexdigest(),
                       "_csrf_token": self.token}

    def test_only_admin_with_existing_document_access_can_preview(self):
        self.assertNotEqual(200, self.app.test_client().post(self.endpoint, data=self.fields).status_code)
        with patch("app.documents_routes_iso_boot.is_admin", return_value=False):
            self.assertEqual(403, self.client.post(self.endpoint, data=self.fields).status_code)
        with patch("app.documents_routes_iso_boot.is_admin", return_value=True), patch(
            "app.documents_routes_transfer.VirtualFileSystem.allows", return_value=False,
        ):
            self.assertEqual(404, self.client.post(self.endpoint, data=self.fields).status_code)

    def test_csrf_version_and_private_result_without_publication(self):
        with patch("app.documents_routes_iso_boot.is_admin", return_value=True), patch.dict(
            self.app.config, {"TEST_CSRF_PROTECTION": True},
        ), patch("app.documents_routes_iso_boot.shutil.disk_usage") as disk:
            disk.return_value.free = 1024 ** 3
            source = Path(self.fixture.root) / "test.iso"
            before = self.fixture.store.get_document(source)
            self.assertNotEqual(200, self.client.get(self.endpoint).status_code)
            self.assertEqual(403, self.client.post(
                self.endpoint, data={"expected_sha256": self.fields["expected_sha256"]},
            ).status_code)
            self.assertEqual(409, self.client.post(
                self.endpoint, data={**self.fields, "expected_sha256": "0" * 64},
            ).status_code)
            result = self.client.post(self.endpoint, data=self.fields)
            self.assertEqual(200, result.status_code)
            self.assertIn(b"/live/filesystem.squashfs", result.data)
            self.assertNotIn(b"DO-NOT-OUTPUT", result.data)
            self.assertEqual("private, no-store", result.headers["Cache-Control"])
            self.assertEqual(self.source, source.read_bytes())
            self.assertEqual(before, self.fixture.store.get_document(source))

    def test_non_iso_or_replaced_source_cannot_return_an_old_preview(self):
        with patch("app.documents_routes_iso_boot.is_admin", return_value=True), patch(
            "app.documents_routes_iso_boot.shutil.disk_usage",
        ) as disk:
            disk.return_value.free = 1024 ** 3
            other = self.fixture.address("not-an-iso.txt", self.source).removesuffix("/simpleoffice-file")
            self.assertEqual(404, self.client.post(other + "/iso-boot/preview", data=self.fields).status_code)
            source = Path(self.fixture.root) / "test.iso"
            source.write_bytes(fixture(label=b"REPLACED"))
            with patch("app.documents_routes_iso_boot.inspect_iso") as inspect:
                self.assertEqual(409, self.client.post(self.endpoint, data=self.fields).status_code)
                inspect.assert_not_called()
