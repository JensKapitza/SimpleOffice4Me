"""Version allocation for the Android stable and preview signing entry points."""
from datetime import datetime, timezone
from pathlib import Path
import unittest

from tools.android_release_version import EPOCH, signing_version_fields


class AndroidPublicVersionTests(unittest.TestCase):
    def test_shared_time_instead_of_independent_workflow_counters(self):
        older = datetime(2026, 12, 14, 14, 59, 59, tzinfo=timezone.utc)
        now = datetime(2026, 12, 14, 15, 0, 0, tzinfo=timezone.utc)
        newer = datetime(2026, 12, 14, 15, 0, 1, tzinfo=timezone.utc)
        old_max = (older.date() - EPOCH.date()).days * 10000 + 9999
        stable, preview, next_stable = (signing_version_fields(t)[2] for t in (older, now, newer))
        self.assertLess(old_max, stable)
        self.assertEqual(preview, stable + 1)
        self.assertEqual(next_stable, preview + 1)

    def test_utc_midnight_and_bounds(self):
        before = datetime(2026, 12, 14, 23, 59, 59, tzinfo=timezone.utc)
        after = datetime(2026, 12, 15, tzinfo=timezone.utc)
        self.assertEqual(signing_version_fields(before)[:2], ("20261214", 8640))
        self.assertEqual(signing_version_fields(after)[:2], ("20261215", 1))
        self.assertEqual(signing_version_fields(after)[2] - signing_version_fields(before)[2], 1)
        for t in (datetime(2019, 12, 31, tzinfo=timezone.utc), datetime(2026, 12, 14),
                  datetime(2100, 1, 1, tzinfo=timezone.utc)):
            with self.assertRaises(ValueError):
                signing_version_fields(t)

    def test_shared_signing_job_records_and_checks_the_manifest_value(self):
        workflow = Path(".github/workflows/android-apk-release.yml").read_text()
        gradle = Path("android/apk/app/build.gradle").read_text()
        self.assertIn('group: simpleoffice4me-signed-android-build', workflow)
        self.assertIn('python3 -m tools.android_release_version >> "$GITHUB_ENV"', workflow)
        self.assertNotIn('SIMPLEOFFICE_BUILD_SEQUENCE=${{ github.run_number }}', workflow)
        self.assertIn('versionCode=\'$SIMPLEOFFICE_ANDROID_SIGNED_VERSION_CODE\'', workflow)
        self.assertIn('signedVersionCode ? signedVersionCode.toLong() : daysSinceEpoch * 10000L + buildSequence', gradle)
