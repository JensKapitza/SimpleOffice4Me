"""Offline regression tests for the time-limited audit policy."""
import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from tools import pip_audit_pillow_exception as policy


def dependency(name="pillow", version="13.0.0", advisory=policy.ADVISORY):
    return {"name": name, "version": version, "vulns": [{"id": advisory, "aliases": []}]}


class PillowAuditExceptionTests(unittest.TestCase):
    def run_audit(self, report, *, code=1, now=policy.CUTOFF - timedelta(seconds=1)):
        output = report if isinstance(report, str) else json.dumps(report)
        with patch.object(policy.sys, "stderr"):
            return policy.check_audit(code, output, now=now)

    def test_exact_finding_only(self):
        row = dependency("Pillow")
        row["vulns"] = [{"id": "PYSEC-fixture", "aliases": [policy.ADVISORY]}]
        report = {"dependencies": [row, {"name": "local-project", "skip_reason": "not on PyPI"}]}
        self.assertEqual(0, self.run_audit(report))

    def test_normal_audit_at_and_after_cutoff(self):
        for now in (policy.CUTOFF, policy.CUTOFF + timedelta(seconds=1),
                    datetime(2027, 1, 1, tzinfo=timezone(timedelta(hours=1)))):
            with self.subTest(now=now):
                self.assertEqual(1, self.run_audit({"dependencies": [dependency()]}, now=now))

    def test_wrong_version_package_or_advisory_remains_blocking(self):
        for row in (dependency(version="12.0.0"), dependency(name="other"),
                    dependency(advisory="CVE-2026-0000")):
            with self.subTest(row=row):
                self.assertEqual(1, self.run_audit({"dependencies": [row]}))

    def test_second_finding_remains_blocking(self):
        report = {"dependencies": [dependency(), dependency(name="other", advisory="CVE-2026-0000")]}
        self.assertEqual(1, self.run_audit(report))

    def test_missing_or_malformed_report_remains_blocking(self):
        for report in ("invalid json", {"dependencies": []}, {"dependencies": [{"name": "pillow"}]},
                       {"dependencies": [dependency(), {"name": "pillow", "skip_reason": "unknown"}]}):
            with self.subTest(report=report):
                self.assertEqual(1, self.run_audit(report))
        self.assertEqual(2, self.run_audit({"dependencies": [dependency()]}, code=2))

    def test_naive_time_keeps_normal_audit(self):
        now = policy.CUTOFF.replace(tzinfo=None) - timedelta(days=1)
        self.assertEqual(1, self.run_audit({"dependencies": [dependency()]}, now=now))


if __name__ == "__main__":
    unittest.main()
