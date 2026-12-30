"""Pin, provenance, offline payload and advisory-identity verification."""
from email.parser import BytesParser
import hashlib
import io
from contextlib import redirect_stderr
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from tools import verify_fints_vendor as vendor


class FinTSVendorTests(unittest.TestCase):
    def test_artifacts_match_and_wheel_has_real_metadata(self):
        vendor.verify_vendor()
        with zipfile.ZipFile(vendor.VENDOR / vendor.WHEEL) as wheel:
            metadata = BytesParser().parsebytes(wheel.read(next(x for x in wheel.namelist() if x.endswith('.dist-info/METADATA'))))
            self.assertEqual('fints', metadata['Name'])
            self.assertEqual(vendor.VERSION, metadata['Version'])
            self.assertEqual('LGPL-3.0-or-later', metadata['License-Expression'])
            self.assertEqual(5, len(metadata.get_all('Requires-Dist')))
            self.assertFalse(any(x.startswith('bleach') for x in metadata.get_all('Requires-Dist')))
            license_bytes = wheel.read(next(x for x in wheel.namelist() if x.endswith('/licenses/LICENSE.txt')))
            self.assertEqual(vendor.HASHES['LICENSE.txt'], hashlib.sha256(license_bytes).hexdigest())

    def test_offline_wheelhouse_verifies_exact_copy_and_rejects_tamper(self):
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp)
            path = shutil.copyfile(vendor.VENDOR / vendor.WHEEL, stage / vendor.WHEEL)
            vendor.verify_vendor(stage)
            duplicate = stage / 'fints-5.0.1-py3-none-any.whl'
            shutil.copyfile(path, duplicate)
            with self.assertRaises(ValueError):
                vendor.verify_vendor(stage)
            duplicate.unlink()
            with path.open('ab') as out:
                out.write(b'tamper')
            with self.assertRaises(ValueError):
                vendor.verify_vendor(stage)

    def test_local_and_upstream_audit_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            local, upstream = Path(tmp) / 'local.json', Path(tmp) / 'upstream.json'
            def report(path, record):
                path.write_text(json.dumps({'dependencies': [record]}), encoding='utf-8')
            good = {'name': 'fints', 'version': vendor.UPSTREAM_VERSION, 'vulns': []}
            report(upstream, good)
            report(local, {'name': 'fints', 'version': vendor.VERSION, 'vulns': []})
            vendor.verify_audit(local, upstream)
            report(local, {'name': 'fints', 'skip_reason': f'Dependency not found on PyPI and could not be audited: fints ({vendor.VERSION})'})
            vendor.verify_audit(local, upstream)
            report(local, {'name': 'fints', 'skip_reason': 'timeout'})
            with self.assertRaises(ValueError):
                vendor.verify_audit(local, upstream)
            report(local, {'name': 'fints', 'version': vendor.VERSION, 'vulns': [{'id': 'CVE-example'}]})
            with self.assertRaises(ValueError):
                vendor.verify_audit(local, upstream)
            report(local, {'name': 'fints', 'version': vendor.VERSION, 'vulns': []})
            report(upstream, {**good, 'vulns': [{'id': 'CVE-example'}]})
            with self.assertRaises(ValueError):
                vendor.verify_audit(local, upstream)

    def test_existing_bleach_is_only_a_warning_on_upgrade(self):
        with patch.object(vendor.importlib.metadata, 'distribution', return_value=object()):
            with self.assertRaises(ValueError):
                vendor.verify_no_bleach()
            warning = io.StringIO()
            with redirect_stderr(warning):
                vendor.verify_no_bleach(clean_environment=False)
            self.assertIn('weiterhin installiert', warning.getvalue())
        postinst = (vendor.VENDOR.parents[1] / 'packaging/postinst.sh').read_text(encoding='utf-8')
        self.assertGreater(postinst.index('--installed-upgrade'), postinst.index('-m pip install'))
