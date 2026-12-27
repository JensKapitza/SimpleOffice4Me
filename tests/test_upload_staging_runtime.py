"""The staging feature is available only under a running cleanup lifecycle."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from types import SimpleNamespace

from app import upload_staging_runtime as runtime
from app.safe_paths import PRIVATE_STAGE_SEGMENT


class UploadStagingRuntimeTests(TestCase):
    def test_valid_location_activates_and_deactivates_without_creation(self):
        with TemporaryDirectory() as folder:
            private = Path(folder)
            document_root = private / 'documents'
            document_root.mkdir()
            app = SimpleNamespace(config={'DOCUMENT_ROOT': str(document_root)}, instance_path=str(private))
            with patch.object(runtime, 'start_staging_maintenance') as maintenance:
                with runtime.upload_staging_runtime(app):
                    self.assertTrue(app.config['UPLOAD_STAGING_AVAILABLE'])
                    self.assertFalse((private / PRIVATE_STAGE_SEGMENT).exists())
                    maintenance.assert_called_once_with(str(document_root), str(private))
                self.assertFalse(app.config['UPLOAD_STAGING_AVAILABLE'])
                maintenance.return_value.set.assert_called_once()

    def test_invalid_location_keeps_fallback_without_starting_cleanup(self):
        from logging import getLogger
        with TemporaryDirectory() as folder:
            document_root = Path(folder)
            private = document_root / 'instance'
            private.mkdir()
            app = SimpleNamespace(config={'DOCUMENT_ROOT': str(document_root)}, instance_path=str(private),
                                  logger=getLogger('test-upload-staging'))
            with patch.object(runtime, 'start_staging_maintenance') as maintenance:
                with self.assertLogs('test-upload-staging', level='WARNING'):
                    with runtime.upload_staging_runtime(app):
                        self.assertFalse(app.config['UPLOAD_STAGING_AVAILABLE'])
                maintenance.assert_not_called()
                self.assertFalse((private / PRIVATE_STAGE_SEGMENT).exists())

    def test_backend_exception_still_disables_and_stops_cleanup(self):
        with TemporaryDirectory() as folder:
            private = Path(folder)
            document_root = private / 'documents'
            document_root.mkdir()
            app = SimpleNamespace(config={'DOCUMENT_ROOT': str(document_root)}, instance_path=str(private))
            with patch.object(runtime, 'start_staging_maintenance') as maintenance:
                with self.assertRaises(RuntimeError):
                    with runtime.upload_staging_runtime(app):
                        raise RuntimeError('synthetic backend failure')
                self.assertFalse(app.config['UPLOAD_STAGING_AVAILABLE'])
                maintenance.return_value.set.assert_called_once()
