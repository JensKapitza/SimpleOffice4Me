"""Offline regression tests for the time-limited audit policy."""
import json
import unittest
from datetime import datetime, timedelta, timezone
from subprocess import CompletedProcess
from unittest.mock import patch

from tools import pip_audit_pillow_exception as policy


def dependency(name="pillow", version="13.0.0", advisory=policy.ADVISORY):
    return {"name": name, "version": version, "vulns": [{"id": advisory, "aliases": []}]}


class PillowAuditExceptionTests(unittest.TestCase):
    def run_audit(self, report, *, code=1, now=policy.CUTOFF - timedelta(seconds=1), scope=None):
        output = report if isinstance(report, str) else json.dumps(report)
        with patch.object(policy.subprocess, "run", return_value=CompletedProcess([], code, output)) as run:
            with patch.object(policy.sys, "stdout"), patch.object(policy.sys, "stderr"):
                result = policy.main(scope if scope is not None else [], now=now)
            return result, run.call_args.args[0]

    def test_exact_finding_only_and_preserves_audit_scope(self):
        row = dependency("Pillow")
        row["vulns"] = [{"id": "PYSEC-fixture", "aliases": [policy.ADVISORY]}]
        report = {"dependencies": [row, {"name": "local-project", "skip_reason": "not on PyPI"}]}
        result, command = self.run_audit(report, scope=["."])
        self.assertEqual(0, result)
        self.assertEqual(["-m", "pip_audit", "."], command[1:4])

    def test_normal_audit_at_and_after_cutoff(self):
        for now in (policy.CUTOFF, policy.CUTOFF + timedelta(seconds=1),
                    datetime(2026, 12, 31, 19, tzinfo=timezone(timedelta(hours=-5)))):
            with self.subTest(now=now):
                result, command = self.run_audit({"dependencies": [dependency()]}, now=now)
                self.assertEqual(1, result)
                self.assertEqual(["-m", "pip_audit"], command[1:])

    def test_wrong_version_package_or_advisory_remains_blocking(self):
        for row in (dependency(version="12.0.0"), dependency(name="other"),
                    dependency(advisory="CVE-2026-0000")):
            with self.subTest(row=row):
                self.assertEqual(1, self.run_audit({"dependencies": [row]})[0])

    def test_second_finding_remains_blocking(self):
        report = {"dependencies": [dependency(), dependency(name="other", advisory="CVE-2026-0000")]}
        self.assertEqual(1, self.run_audit(report)[0])

    def test_missing_or_malformed_report_remains_blocking(self):
        for report in ("invalid json", {"dependencies": []}, {"dependencies": [{"name": "pillow"}]},
                       {"dependencies": [dependency(), {"name": "pillow", "skip_reason": "unknown"}]}):
            with self.subTest(report=report):
                self.assertEqual(1, self.run_audit(report)[0])
        self.assertEqual(2, self.run_audit({"dependencies": [dependency()]}, code=2)[0])

    def test_naive_time_keeps_normal_audit(self):
        now = policy.CUTOFF.replace(tzinfo=None) - timedelta(days=1)
        result, command = self.run_audit({"dependencies": [dependency()]}, now=now)
        self.assertEqual(1, result)
        self.assertEqual(["-m", "pip_audit"], command[1:])


if __name__ == "__main__":
    unittest.main()
