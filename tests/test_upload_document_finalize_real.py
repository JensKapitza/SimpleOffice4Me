import errno
import hashlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.document_store import DocumentStore
from app.settings_store import SettingsStore
from app.upload_document_finalize import (
    DocumentReceipt, PURPOSE, StagingError, document_stage_status,
    document_target, finalize_document, source_key,
)
from app.upload_staging import ChunkStaging, MIB
from app.v3_inbox import InboxStore
from app.v2.adapters.document_store import DocumentStoreStorageAdapter
from app.v2.contracts import ErrorCode, OperationResult


class RealOrdinaryDocumentFinalizerTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.root = base / "documents"
        self.root.mkdir()
        private = base / "private"
        private.mkdir()
        self.store = DocumentStore(self.root)
        self.store.initialize()
        self.stage = ChunkStaging(self.root, private, create=True)
        DocumentReceipt(self.stage).initialize()
        self.account, self.owner, self.binding = "a" * 64, "b" * 64, "c" * 64
        self.payload = b"ordinary file\n" * 80000
        self.digest = hashlib.sha256(self.payload).hexdigest()
        self.filename = "Beispiel.txt"
        self.config = {"DOCUMENT_ROOT": str(self.root), "UPLOAD_LIMIT_MIB": 0}
        self.actor = "synthetic-user"
        self.git = patch("app.revision_history.shutil.which", return_value=None)
        self.git.start()
        self.addCleanup(self.git.stop)

    def upload(self):
        upload_id = self.stage.start(self.account, self.owner, PURPOSE, self.binding,
                                     len(self.payload), self.digest, chunk_bytes=MIB)["upload_id"]
        for offset in range(0, len(self.payload), MIB):
            piece = self.payload[offset:offset + MIB]
            self.stage.put(upload_id, self.account, self.owner, PURPOSE, self.binding,
                           offset, len(piece), hashlib.sha256(piece).hexdigest(), io.BytesIO(piece))
        return upload_id

    def complete(self, upload_id, **kwargs):
        params = dict(upload_id=upload_id, account=self.account, owner=self.owner, binding=self.binding,
                      filename=self.filename, actor=self.actor, config=self.config,
                      defaults={"tags": [], "state": "new"}, authorize=lambda right, path: None)
        params.update(kwargs)
        return finalize_document(self.stage, **params)

    def test_actual_store_receipt_and_source(self):
        upload_id = self.upload()
        result = self.complete(upload_id)
        self.assertFalse(result["replayed"])
        target = document_target(self.account, upload_id, self.filename)
        self.assertEqual(self.payload, (self.root / target).read_bytes())
        meta = self.store.get_document(result["document_id"])
        self.assertEqual(self.digest, meta["sha256"])
        self.assertEqual(self.filename, meta["attributes"]["chunk_upload_origin"]["original_name"])
        self.assertEqual(source_key(self.account, upload_id), meta["attributes"]["chunk_upload_origin"]["source_key"])
        result2 = self.complete(upload_id)
        self.assertEqual(result["document_id"], result2["document_id"])
        self.assertTrue(result2["replayed"])
        self.assertFalse(self.stage._path(upload_id).exists())
        self.assertEqual("committed", document_stage_status(self.stage, upload_id, self.account,
                                                           self.owner, self.binding)["state"])

    def test_real_inbox_enabled(self):
        settings = SettingsStore(self.root)
        data = settings.settings()
        data["v3"]["v3.inbox"] = True
        settings.save(data, self.actor)
        upload_id = self.upload()
        result = self.complete(upload_id)
        item = InboxStore(self.root).begin("web", source_key(self.account, upload_id),
                                           self.filename, self.actor)
        self.assertEqual("accepted", item.status)
        self.assertEqual(result["document_id"], item.document_id)
        self.assertEqual(self.digest, item.sha256)
        self.assertTrue(self.complete(upload_id)["replayed"])

    def test_lowered_limit_denies_before_intent_even_after_transfer(self):
        upload_id = self.upload()
        self.config.update(UPLOAD_LIMIT_MIB=1, MAX_CONTENT_LENGTH=MIB)
        with self.assertRaises(StagingError) as error:
            self.complete(upload_id)
        self.assertEqual("limit", error.exception.code)
        self.assertFalse((self.root / document_target(self.account, upload_id, self.filename)).exists())
        self.config["UPLOAD_LIMIT_MIB"] = 0
        self.assertFalse(self.complete(upload_id)["replayed"])

    def test_lost_receipt_commit_recovers_same_real_document(self):
        upload_id = self.upload()
        with patch.object(DocumentReceipt, "finish", side_effect=OSError("lost simulated commit")):
            with self.assertRaises(OSError):
                self.complete(upload_id)
        target = document_target(self.account, upload_id, self.filename)
        old_id = self.store.get_document(target)["document_id"]
        recovered = self.complete(upload_id)
        self.assertTrue(recovered["replayed"])
        self.assertEqual(old_id, recovered["document_id"])
        self.assertEqual(1, len(list((self.root / "inbox").glob("*.txt"))))

    def test_configured_scan_not_silently_disabled(self):
        upload_id = self.upload()
        self.config["WEBDAV_UPLOAD_SCAN"] = True
        with self.assertRaises(StagingError) as error:
            self.complete(upload_id)
        self.assertEqual("scan_policy", error.exception.code)
        self.assertFalse((self.root / document_target(self.account, upload_id, self.filename)).exists())

    def test_revocation_after_intent_denies_atomic_publication(self):
        upload_id = self.upload()
        partial = self.stage.root / (".publish-" + upload_id + ".tmp")
        target = document_target(self.account, upload_id, self.filename)
        revoked = []
        def check(right, path):
            if right == "write" and partial.is_file() and partial.stat().st_size == len(self.payload):
                revoked.append(path)
                raise PermissionError("revoked at publication")
        with self.assertRaises(StagingError) as error:
            self.complete(upload_id, authorize=check)
        self.assertEqual("ambiguous", error.exception.code)
        self.assertEqual([target], revoked)
        self.assertFalse((self.root / target).exists())
        self.assertFalse(partial.exists())
        self.assertEqual("confirmation_required", document_stage_status(self.stage, upload_id, self.account,
                                                                       self.owner, self.binding)["state"])

    def test_hardlink_failure_reports_only_fixed_categories_and_keeps_intent(self):
        upload_id = self.upload()
        target = document_target(self.account, upload_id, self.filename)
        private = "DO-NOT-LOG synthetic path or token"
        with patch("app.upload_document_publish.os.link", side_effect=PermissionError(errno.EACCES, private)):
            with self.assertLogs("app", level="ERROR") as logs, self.assertRaises(StagingError) as error:
                self.complete(upload_id)
        self.assertEqual("ambiguous", error.exception.code)
        self.assertEqual([
            "ERROR:app.upload_document_publish:document_staging_ambiguous stage=hardlink detail=permission",
            "ERROR:app.upload_document_finalize:document_staging_ambiguous stage=import_stream detail=forbidden",
        ], logs.output)
        self.assertNotIn(private, str(logs.output))
        self.assertNotIn(upload_id, str(logs.output))
        self.assertFalse((self.root / target).exists())
        self.assertTrue(self.stage._path(upload_id).is_file())
        self.assertEqual("confirmation_required", document_stage_status(
            self.stage, upload_id, self.account, self.owner, self.binding)["state"])

    def test_readback_failure_reports_storage_enum_without_duplicate(self):
        upload_id = self.upload()
        target = document_target(self.account, upload_id, self.filename)
        result = OperationResult.failure(ErrorCode.INTEGRITY_ERROR, "DO-NOT-LOG payload or path")
        with patch.object(DocumentStoreStorageAdapter, "copy_verified_to", return_value=result):
            with self.assertLogs("app.upload_document_finalize", level="ERROR") as logs, self.assertRaises(StagingError) as error:
                self.complete(upload_id)
        self.assertEqual("ambiguous", error.exception.code)
        self.assertEqual(["ERROR:app.upload_document_finalize:document_staging_ambiguous stage=readback_copy detail=integrity_error"], logs.output)
        self.assertEqual(self.payload, (self.root / target).read_bytes())
        self.assertEqual("confirmation_required", document_stage_status(
            self.stage, upload_id, self.account, self.owner, self.binding)["state"])

    def test_origin_and_inbox_ambiguities_have_distinct_fixed_categories(self):
        upload_id = self.upload()
        first = self.complete(upload_id)
        metadata = self.store.get_document(first["document_id"])
        self.assertEqual(source_key(self.account, upload_id), metadata["attributes"]["chunk_upload_origin"]["source_key"])
        self.store.update_metadata(first["document_id"], attributes={"chunk_upload_origin": {"synthetic": "DO-NOT-LOG"}}, author=self.actor)
        with self.assertLogs("app.upload_document_finalize", level="ERROR") as logs, self.assertRaises(StagingError) as error:
            self.complete(upload_id)
        self.assertEqual("ambiguous", error.exception.code)
        self.assertEqual(["ERROR:app.upload_document_finalize:document_staging_ambiguous stage=replay_origin detail=none"], logs.output)
        settings = SettingsStore(self.root)
        data = settings.settings()
        data["v3"]["v3.inbox"] = True
        settings.save(data, self.actor)
        second = self.upload()
        with patch("app.v3_inbox_web.complete_web_inbox_upload", return_value=None):
            with self.assertLogs("app.upload_document_finalize", level="ERROR") as logs, self.assertRaises(StagingError) as error:
                self.complete(second)
        self.assertEqual("ambiguous", error.exception.code)
        self.assertEqual(["ERROR:app.upload_document_finalize:document_staging_ambiguous stage=inbox_confirmation detail=none"], logs.output)
        self.assertEqual("confirmation_required", document_stage_status(
            self.stage, second, self.account, self.owner, self.binding)["state"])

    def test_replay_revocation_denied(self):
        upload_id = self.upload()
        self.complete(upload_id)
        def denied(right, path):
            raise PermissionError("revoked test")
        with self.assertRaises(PermissionError):
            self.complete(upload_id, authorize=denied)

    @unittest.skipUnless(sys.platform == "linux", "real Linux renameat2 primitive")
    def test_android_rename_lost_receipt_recovers_exact_document(self):
        upload_id = self.upload()
        target = document_target(self.account, upload_id, self.filename)
        with patch("app.upload_document_publish._android_rename_available", return_value=True), \
                patch("app.upload_document_publish.os.link", side_effect=AssertionError("hardlink not selected")):
            with patch.object(DocumentReceipt, "finish", side_effect=OSError("lost simulated commit")):
                with self.assertRaises(OSError):
                    self.complete(upload_id)
            old_id = self.store.get_document(target)["document_id"]
            self.assertEqual(self.payload, (self.root / target).read_bytes())
            result = self.complete(upload_id)
        self.assertTrue(result["replayed"])
        self.assertEqual(old_id, result["document_id"])
        self.assertEqual(self.digest, self.store.get_document(old_id)["sha256"])
        self.assertFalse(self.stage._path(upload_id).exists())
        self.assertEqual("committed", document_stage_status(
            self.stage, upload_id, self.account, self.owner, self.binding)["state"])
