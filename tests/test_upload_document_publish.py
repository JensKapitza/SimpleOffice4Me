import errno
import hashlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from app import upload_document_publish as publication
from app.safe_paths import PRIVATE_STAGE_SEGMENT
from app.upload_staging import ChunkStaging
from app.v2.adapters.document_store import DocumentStoreStorageAdapter
from app.v2.contracts import ErrorCode, StorageLocation


class VerifiedDocumentPublicationTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.root = self.base / "docs"
        self.root.mkdir()
        self.private = self.base / "private"
        self.private.mkdir()
        self.stage = ChunkStaging(self.root, self.private, create=True)
        self.adapter = DocumentStoreStorageAdapter(self.root, "test-actor")
        self.target = self.root / "inbox" / "test.bin"
        self.location = StorageLocation("inbox/test.bin")
        self.payload = b"a" * (1024 * 1024) + b"tail"
        self.digest = hashlib.sha256(self.payload).hexdigest()
        self.upload_id = "a" * 32
        self.partial = self.stage.root / (".publish-" + self.upload_id + ".tmp")
        self.git = patch("app.revision_history.shutil.which", return_value=None)
        self.git.start()
        self.addCleanup(self.git.stop)

    def publish(self, stream=None, **kw):
        opts = dict(max_bytes=len(self.payload), private_staging_directory=self.stage.root,
                    private_staging_id=self.upload_id, expected_sha256=self.digest)
        opts.update(kw)
        return self.adapter.import_stream_at(self.location, stream or io.BytesIO(self.payload), **opts)

    def test_scanner_never_sees_unverified_bytes(self):
        owner = self
        class Observed(io.BytesIO):
            def read(self, size=-1):
                if self.tell():
                    owner.assertFalse(owner.target.exists())
                    report = owner.adapter.store.scan()
                    owner.assertEqual(0, report.files)
                    owner.assertTrue(owner.partial.is_file())
                    if os.name == "posix":
                        owner.assertEqual(0o600, owner.partial.stat().st_mode & 0o777)
                return super().read(size)
        result = self.publish(Observed(self.payload))
        self.assertTrue(result.ok, result.error)
        self.assertEqual(self.payload, self.target.read_bytes())
        self.assertFalse(self.partial.exists())
        self.assertEqual(self.digest, result.value.version)
        self.assertEqual(self.payload, self.adapter.read_bytes(result.value.object_id).value)
        self.assertEqual(1, self.adapter.store.scan().files)

    def test_bad_hash_and_short_stream_never_publish(self):
        for result in (self.publish(expected_sha256="b" * 64),
                       self.publish(io.BytesIO(b"short"))):
            self.assertFalse(result.ok)
            self.assertFalse(self.target.exists())
            self.assertFalse(self.partial.exists())

    def test_no_clobber_external_writer(self):
        owner = self
        class Racing(io.BytesIO):
            def read(self, size=-1):
                if self.tell() == len(owner.payload):
                    owner.target.write_bytes(b"external")
                return super().read(size)
        result = self.publish(Racing(self.payload))
        self.assertFalse(result.ok)
        self.assertEqual(ErrorCode.CONFLICT, result.error.code)
        self.assertEqual(b"external", self.target.read_bytes())
        self.assertFalse(self.partial.exists())

    def test_existing_private_temp_not_removed(self):
        self.partial.write_bytes(b"existing")
        self.assertFalse(self.publish().ok)
        self.assertEqual(b"existing", self.partial.read_bytes())
        self.assertFalse(self.target.exists())

    def test_unsafe_staging_paths_and_partial_parameters_rejected(self):
        nested = self.root / PRIVATE_STAGE_SEGMENT
        nested.mkdir(mode=0o700)
        alias = self.private / "alias"
        alias.symlink_to(self.stage.root, target_is_directory=True)
        for directory in (nested, alias, self.private):
            with self.subTest(directory=directory):
                self.assertFalse(self.publish(private_staging_directory=directory).ok)
        self.assertFalse(self.publish(private_staging_id="").ok)
        self.assertFalse(self.target.exists())

    @unittest.skipUnless(os.name == "posix", "POSIX private directory mode")
    def test_public_stage_permissions_rejected(self):
        self.stage.root.chmod(0o755)
        self.assertFalse(self.publish().ok)
        self.assertFalse(self.target.exists())

    def test_changed_destination_directory_rejected(self):
        owner = self
        class Racing(io.BytesIO):
            def read(self, size=-1):
                if self.tell() == len(owner.payload):
                    owner.target.parent.rename(owner.root / "old-inbox")
                    owner.target.parent.mkdir()
                return super().read(size)
        self.assertFalse(self.publish(Racing(self.payload)).ok)
        self.assertFalse(self.target.exists())
        self.assertFalse(self.partial.exists())

    def test_no_fallback_after_link_failure(self):
        with patch("app.upload_document_publish.os.link", side_effect=OSError("not supported")):
            self.assertFalse(self.publish().ok)
        self.assertFalse(self.target.exists())
        self.assertFalse(self.partial.exists())

    def test_document_authority_rechecked_immediately_before_publish(self):
        def revoked():
            self.assertTrue(self.partial.is_file())
            self.assertEqual(len(self.payload), self.partial.stat().st_size)
            self.assertFalse(self.target.exists())
            raise PermissionError("test authorization revoked at publication")
        result = self.publish(private_publish_check=revoked)
        self.assertFalse(result.ok)
        self.assertEqual(ErrorCode.FORBIDDEN, result.error.code)
        self.assertFalse(self.target.exists())
        self.assertFalse(self.partial.exists())

    def test_regular_stream_remains_supported(self):
        result = self.adapter.import_stream_at(self.location, io.BytesIO(b"ordinary"), max_bytes=8)
        self.assertTrue(result.ok, result.error)
        self.assertEqual(b"ordinary", self.target.read_bytes())

    def test_android_api_selection_is_platform_owned(self):
        if not hasattr(sys, "getandroidapilevel"):
            self.assertFalse(publication._android_rename_available())
        for level, expected in ((0, False), (24, False), (29, False), (30, True), (36, True), ("36", False), (True, False)):
            with self.subTest(level=level), patch.object(sys, "getandroidapilevel", create=True, return_value=24), \
                    patch.object(publication.platform, "android_ver", create=True, return_value=Mock(api_level=level)):
                self.assertEqual(expected, publication._android_rename_available())
        with patch.object(sys, "getandroidapilevel", create=True, return_value=24), \
                patch.object(publication.platform, "android_ver", create=True, side_effect=OSError("unavailable")):
            self.assertFalse(publication._android_rename_available())

    @unittest.skipUnless(sys.platform == "linux", "real Linux renameat2 primitive")
    def test_android_rename_publishes_verified_inode_without_link(self):
        observed = []
        def check():
            observed.append(self.partial.stat().st_ino)
            self.assertFalse(self.target.exists())
        with patch.object(publication, "_android_rename_available", return_value=True), \
                patch.object(publication.os, "link", side_effect=AssertionError("hardlink not selected")):
            result = self.publish(private_publish_check=check)
        self.assertTrue(result.ok, result.error)
        self.assertEqual(self.payload, self.target.read_bytes())
        self.assertEqual(self.digest, result.value.version)
        self.assertEqual(observed, [self.target.stat().st_ino])
        self.assertFalse(self.partial.exists())

    @unittest.skipUnless(sys.platform == "linux", "real Linux renameat2 primitive")
    def test_android_rename_refuses_racing_file_or_dangling_symlink(self):
        original = publication._rename_noreplace
        for kind in ("file", "symlink"):
            def race(*args):
                if kind == "file":
                    self.target.write_bytes(b"other writer")
                else:
                    self.target.symlink_to(self.root / "missing")
                return original(*args)
            with self.subTest(kind=kind), patch.object(publication, "_android_rename_available", return_value=True), \
                    patch.object(publication, "_rename_noreplace", side_effect=race):
                result = self.publish()
                self.assertFalse(result.ok)
                self.assertEqual(ErrorCode.CONFLICT, result.error.code)
                if kind == "file":
                    self.assertEqual(b"other writer", self.target.read_bytes())
                else:
                    self.assertTrue(self.target.is_symlink())
                    self.assertFalse((self.root / "missing").exists())
                self.assertFalse(self.partial.exists())
                self.target.unlink()

    def test_android_rename_failure_never_falls_back_to_link_or_replace(self):
        for number in (errno.ENOSYS, errno.EOPNOTSUPP, errno.EPERM, errno.EXDEV):
            with self.subTest(number=number), patch.object(publication, "_android_rename_available", return_value=True), \
                    patch.object(publication, "_rename_noreplace", side_effect=OSError(number, "private fixture")), \
                    patch.object(publication.os, "link") as hardlink, self.assertLogs(publication._LOG, "ERROR") as log:
                result = self.publish()
                self.assertFalse(result.ok)
                hardlink.assert_not_called()
                self.assertFalse(self.target.exists())
                self.assertFalse(self.partial.exists())
                self.assertIn("stage=rename_noreplace detail=", log.output[0])
                self.assertNotIn("private fixture", log.output[0])

    @unittest.skipUnless(sys.platform == "linux", "real Linux descriptor binding")
    def test_android_rename_rechecks_target_directory_identity(self):
        original = publication._rename_noreplace
        def race(*args):
            self.target.parent.rename(self.root / "old-inbox")
            self.target.parent.mkdir()
            return original(*args)
        with patch.object(publication, "_android_rename_available", return_value=True), \
                patch.object(publication, "_rename_noreplace", side_effect=race):
            self.assertFalse(self.publish().ok)
        self.assertFalse(self.target.exists())
        self.assertFalse((self.root / "old-inbox" / self.target.name).exists())
        self.assertFalse(self.partial.exists())
