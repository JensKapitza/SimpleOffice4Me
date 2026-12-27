"""Transient upload members must never become managed originals or exports."""
import hashlib
import io
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from app.document_store import DocumentStore, POLICY_FILE
from app.federation_blocks import FederationBlockStore
from app.resource_local import LocalResourceProvider
from app.resource_provider import ProviderError
from app.safe_paths import PRIVATE_STAGE_SEGMENT, resolve_under, resolve_for_write_under
from app import upload_staging
from app.upload_staging import ChunkStaging, StagingError, RESERVE, TTL
from app.virtual_filesystem import VirtualFileSystem
from app.v2.migration import _source_inventory, _tree_sha256
from tools.backup import create_backup, verify_backup


class UploadStagingBoundariesTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.docs = self.root / 'docs'
        self.instance = self.root / 'instance'
        self.docs.mkdir()
        self.instance.mkdir()
        self.store = DocumentStore(self.docs)
        self.store.initialize()
        self.stage = ChunkStaging(self.docs, self.instance, create=True)
        payload = b'synthetic temporary export member'
        self.args = ('a' * 64, 'b' * 64, 'amazon-zip', 'c' * 64)
        digest = hashlib.sha256(payload).hexdigest()
        with patch.object(ChunkStaging, '_free_space', return_value=RESERVE + 1024 * 1024):
            info = self.stage.start(*self.args, len(payload), digest)
            self.upload_id = info['upload_id']
            self.stage.put(self.upload_id, *self.args, 0, len(payload), digest, io.BytesIO(payload))
        self.path = self.stage._path(self.upload_id)
        (self.docs / 'ordinary.txt').write_text('synthetic ordinary document')

    def test_existing_status_is_read_only_and_process_lock_is_exclusive(self):
        def snapshot():
            return {p.name: (p.stat().st_mtime_ns, p.stat().st_size) for p in self.stage.root.iterdir()}
        if os.name == 'posix':
            self.assertEqual(0o700, stat.S_IMODE(self.stage.root.stat().st_mode))
            self.assertEqual(0o600, stat.S_IMODE(self.stage.db_path.stat().st_mode))
            self.assertEqual(0o600, stat.S_IMODE(self.path.stat().st_mode))
        before = snapshot()
        with self.stage._read_tx() as connection:
            ledger = tuple(connection.execute('SELECT * FROM staging').fetchone())
        self.assertEqual('ready', ChunkStaging(self.docs, self.instance).status(self.upload_id, *self.args)['state'])
        self.assertEqual(before, snapshot())
        with self.stage._read_tx() as connection:
            self.assertEqual(ledger, tuple(connection.execute('SELECT * FROM staging').fetchone()))
        lockpath = self.stage.root / f'.stripe-{int(self.upload_id[:2], 16) % upload_staging.MAX_ACTIVE:02d}.lock'
        file_lock = Path(upload_staging.__file__).with_name('file_lock.py')
        code = ("from pathlib import Path\nimport sys\nns={}\n"
                "exec(compile(Path(sys.argv[1]).read_text(),sys.argv[1],'exec'),ns)\n"
                "with ns['exclusive_file_lock'](Path(sys.argv[2]),blocking=False) as acquired: print(int(acquired))\n")
        command = [sys.executable, '-c', code, str(file_lock), str(lockpath)]
        with self.stage._stripe(self.upload_id):
            self.assertEqual('0', subprocess.check_output(command, text=True, timeout=10).strip())
            with self.assertRaisesRegex(StagingError, 'busy'):
                self.stage.cancel(self.upload_id, *self.args)
        self.assertEqual('1', subprocess.check_output(command, text=True, timeout=10).strip())

    def test_periodic_cleanup_skips_active_lease_and_removes_only_expired_staging(self):
        with self.stage._tx() as connection:
            connection.execute('UPDATE staging SET updated=? WHERE id=?', (self.stage._now() - TTL - 1, self.upload_id))
        # Cleanup intentionally skips every file on an occupied stripe, even
        # an orphan with a different upload ID. Choose stripes deterministically.
        stripe = int(self.upload_id[:2], 16) % upload_staging.MAX_ACTIVE
        old_id = f'{(stripe + 1) % upload_staging.MAX_ACTIVE:02x}' + 'd' * 30
        colliding_id = self.upload_id[:2] + 'f' * 30
        if colliding_id == self.upload_id:
            colliding_id = self.upload_id[:2] + 'd' * 30
        old = self.stage._path(old_id)
        colliding = self.stage._path(colliding_id)
        for orphan in (old, colliding):
            orphan.write_bytes(b'old synthetic orphan')
            os.utime(orphan, (time.time() - TTL - 1,) * 2)
        new_id = f'{(stripe + 2) % upload_staging.MAX_ACTIVE:02x}' + 'e' * 30
        new = self.stage._path(new_id)
        new.write_bytes(b'new synthetic orphan')
        other = self.stage.root / 'not-a-stage-file'
        other.write_bytes(b'ordinary synthetic control file')
        stop = None
        try:
            with patch.object(upload_staging, 'PRUNE_INTERVAL', .05):
                with self.stage._stripe(self.upload_id):
                    stop = upload_staging.start_staging_maintenance(self.docs, self.instance)
                    deadline = time.monotonic() + 4
                    while old.exists() and time.monotonic() < deadline:
                        time.sleep(.02)
                    self.assertFalse(old.exists())
                    # Serialize with the orphan sweep before inspecting it.
                    with self.stage._tx() as connection:
                        self.assertTrue(self.path.exists())
                        self.assertTrue(colliding.exists())
                        self.assertEqual(1, connection.execute('SELECT count(*) FROM staging').fetchone()[0])
                deadline = time.monotonic() + 4
                while (self.path.exists() or colliding.exists()) and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertFalse(self.path.exists())
                self.assertFalse(colliding.exists())
                self.assertTrue(new.exists())
                self.assertTrue(other.exists())
                with self.stage._read_tx() as connection:
                    self.assertEqual(0, connection.execute('SELECT count(*) FROM staging').fetchone()[0])
                stop.set()
        finally:
            if stop is not None:
                stop.set()

    def test_external_alias_cannot_be_scanned_imported_or_exported(self):
        alias = self.docs / 'stage-link'
        try:
            alias.symlink_to(self.stage.root, target_is_directory=True)
        except OSError:
            self.skipTest('filesystem does not permit synthetic symlinks')
        policy_path = self.docs / POLICY_FILE
        policy = json.loads(policy_path.read_text())
        policy['scan'] = {'follow_symlinks': True, 'allow_other_filesystems': True}
        policy_path.write_text(json.dumps(policy))
        report = self.store.scan()
        self.assertEqual(1, report.files)
        self.assertEqual(['ordinary.txt'], [row['last_path'] for row in self.store.list_documents()])
        self.assertEqual(0, self.store.scan_changed_paths([self.path, alias / self.path.name]).files)
        self.assertEqual([], self.store._restore_scan_directories(['stage-link']))
        for path in (self.path, alias / self.path.name):
            with self.subTest(path=path.name), self.assertRaisesRegex(ValueError, 'staging'):
                self.store.import_file(path, 'owner')
        with self.assertRaisesRegex(ValueError, 'staging'):
            self.store.import_directory(alias, 'private', 'owner')
        vfs = VirtualFileSystem(self.docs, administrators=['owner'])
        provider = LocalResourceProvider(self.docs)
        for name in (f'stage-link/{self.path.name}', f'{PRIVATE_STAGE_SEGMENT}/{self.path.name}',
                     f'{PRIVATE_STAGE_SEGMENT.upper()} ./{self.path.name}'):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    vfs.resolve(name, allow_missing=False)
                with self.assertRaises(ValueError):
                    resolve_for_write_under(self.docs, name)
                with self.assertRaises(ProviderError):
                    provider.read_range(name, 0, 4)
                with self.assertRaises(ProviderError):
                    provider.open(name)
        self.assertNotIn('stage-link', [entry.name for entry in provider.list()])
        federation = FederationBlockStore(self.docs)
        with self.assertRaises(ValueError):
            federation.manifest_for_file(alias / self.path.name)
        # Full document-root backup must not include staged data or ledger.
        backup_path = self.root / 'ordinary-backup.tar.gz'
        create_backup(self.docs, backup_path)
        verify_backup(backup_path)
        with tarfile.open(backup_path) as archive:
            self.assertTrue(any(name.endswith('ordinary.txt') for name in archive.getnames()))
            self.assertFalse(any(self.upload_id in name or 'staging.sqlite3' in name for name in archive.getnames()))

    def test_private_stage_marker_remains_reserved_after_document_root_change(self):
        # A newly selected parent archive could contain older private staging.
        # Its reserved marker still cannot be resolved, imported or archived.
        with self.assertRaises(StagingError):
            ChunkStaging(self.instance, self.instance, create=False)
        with self.assertRaises(ValueError):
            resolve_under(self.instance, f'{PRIVATE_STAGE_SEGMENT}/{self.path.name}', strict=True)
        backup_path = self.root / 'changed-root-backup.tar.gz'
        manifest = create_backup(self.instance, backup_path)
        self.assertEqual(1, manifest['skipped_private_upload_staging'])
        with tarfile.open(backup_path) as archive:
            self.assertFalse(any(PRIVATE_STAGE_SEGMENT in name for name in archive.getnames()))
        verify_backup(backup_path)
        with self.assertRaisesRegex(ValueError, 'staging'):
            _source_inventory(self.instance)
        with self.assertRaisesRegex(ValueError, 'staging'):
            _tree_sha256(self.instance)
        # Directory import of a containing sibling processes only ordinary files.
        (self.instance / 'allowed.txt').write_text('synthetic allowed content')
        result = self.store.import_directory(self.instance, 'demo', 'owner')
        self.assertEqual(1, result['copied'])
        self.assertFalse(any(PRIVATE_STAGE_SEGMENT in row['last_path'] for row in self.store.list_documents()))
