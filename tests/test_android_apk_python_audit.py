"""Offline, synthetic APK and publisher boundary tests (no signing or network)."""
import copy
from datetime import timedelta
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
import zipfile

import yaml

from tools import android_apk_python_audit as audit
from tools.pip_audit_pillow_exception import CUTOFF, ADVISORY


class AndroidApkAuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.apk = root / "signed-fixture.apk"
        self.gradle = root / "build.gradle"
        self.gradle.write_text("install 'Pillow==13.0.0'\ninstall 'cffi==2.0.0'\n")
        nested = io.BytesIO()
        with zipfile.ZipFile(nested, "w") as archive:
            for name, version in (("Pillow", "13.0.0"), ("cffi", "2.0.0"), ("demo", "1.0")):
                archive.writestr(f"{name}-{version}.dist-info/METADATA",
                                 f"Name: {name}\nVersion: {version}\n")
        with zipfile.ZipFile(self.apk, "w") as archive:
            archive.writestr("assets/chaquopy/requirements-common.imy", nested.getvalue())
        self.report = root / "audit.json"
        self.receipt = root / "receipt.json"
        self.expected = {"pillow": "13.0.0", "cffi": "2.0.0", "demo": "1.0"}
        self.clean = {"dependencies": [{"name": n, "version": v, "vulns": []}
                                       for n, v in self.expected.items()]}
        self.affected = copy.deepcopy(self.clean)
        self.affected["dependencies"][0]["vulns"] = [{"id": ADVISORY, "aliases": []}]
        self.before = CUTOFF - timedelta(seconds=1)

    def write(self, report, status, now=None):
        self.report.write_text(json.dumps(report))
        audit.create_receipt(self.apk, self.gradle, self.report, status, self.receipt, now=now)

    def test_inventory_and_clean_receipt_after_cutoff(self):
        self.assertEqual(self.expected, audit.inventory(self.apk, self.gradle))
        self.write(self.clean, 0, CUTOFF)
        self.assertEqual(audit.verify_receipt(self.apk, self.gradle, self.receipt, now=CUTOFF), 0)

    def test_affected_receipt_expires_without_rebuilding(self):
        self.write(self.affected, 1, self.before)
        self.assertEqual(audit.verify_receipt(self.apk, self.gradle, self.receipt, now=self.before), 1)
        for now in (CUTOFF, CUTOFF + timedelta(seconds=1)):
            with self.subTest(now=now), self.assertRaises(ValueError):
                audit.verify_receipt(self.apk, self.gradle, self.receipt, now=now)
        with self.assertRaises(ValueError):
            self.write(self.affected, 1, CUTOFF)

    def test_changed_apk_bytes_rejected_even_when_inventory_unchanged(self):
        self.write(self.clean, 0)
        with zipfile.ZipFile(self.apk, "a") as archive:
            archive.writestr("fixture.txt", b"changed")
        with self.assertRaisesRegex(ValueError, "does not match"):
            audit.verify_receipt(self.apk, self.gradle, self.receipt)

    def test_missing_extra_duplicate_wrong_version_skip_and_wrong_status(self):
        rows = self.clean["dependencies"]
        alternatives = [
            rows[:-1], rows + [rows[0]], rows + [{"name": "extra", "version": "1", "vulns": []}],
            [{**rows[0], "version": "12.0"}] + rows[1:],
            [{"name": "pillow", "skip_reason": "not found"}] + rows[1:],
            [{"name": "pillow", "version": "13.0.0", "vulns": None}] + rows[1:],
        ]
        for value in alternatives:
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.write({"dependencies": value}, 0)
        for report, status in ((self.affected, 0), (self.clean, 1), (self.clean, 2), (self.clean, False)):
            with self.subTest(status=status), self.assertRaises(ValueError):
                self.write(report, status)
        second = copy.deepcopy(self.affected)
        second["dependencies"][1]["vulns"] = [{"id": "CVE-fixture", "aliases": []}]
        with self.assertRaises(ValueError):
            self.write(second, 1, self.before)

    def test_malformed_duplicate_json_and_missing_receipt(self):
        for value in ('{"dependencies":[],"dependencies":[]}', '{"dependencies": NaN}', '{'):
            self.report.write_text(value)
            with self.assertRaises(ValueError):
                audit.create_receipt(self.apk, self.gradle, self.report, 0, self.receipt)
        with self.assertRaises(OSError):
            audit.verify_receipt(self.apk, self.gradle, self.receipt)

    def test_exact_gradle_pins_enforced(self):
        self.gradle.write_text("install 'Pillow==13.0.1'\n")
        with self.assertRaises(ValueError):
            self.write(self.clean, 0)

    def test_cli_build_and_verify_receipt(self):
        inventory_path = self.receipt.with_name("requirements.txt")
        args = ["python", "-m", "tools.android_apk_python_audit"]
        for mode, output, extra in (
            ("inventory", inventory_path, []),
            ("receipt", self.receipt, ["--report", str(self.report), "--status", "0"]),
            ("verify", self.receipt, []),
        ):
            self.report.write_text(json.dumps(self.clean))
            run = subprocess.run(args + [mode, str(self.apk), str(output), "--gradle",
                                         str(self.gradle)] + extra,
                                 capture_output=True, text=True, timeout=5)
            self.assertEqual(0, run.returncode, run.stderr)
        self.assertEqual("cffi==2.0.0\ndemo==1.0\npillow==13.0.0\n", inventory_path.read_text())
        self.assertEqual("0", run.stdout.strip())


class ReleaseWorkflowAuditTests(unittest.TestCase):
    def workflow(self, file):
        return yaml.safe_load(Path(".github/workflows", file + ".yml").read_text())

    def test_signed_audit_after_key_scrub_before_upload(self):
        jobs = self.workflow("android-apk-release")["jobs"]
        steps = next(job["steps"] for job in jobs.values() if job.get("name") == "APK release ARM64 (signed)")
        names = [step.get("name", "") for step in steps]
        i = names.index("Audit the signed APK's embedded Python inventory")
        self.assertLess(names.index("Scrub release keystore from the runner"), i)
        self.assertLess(names.index("Verify release signature, fingerprint and ABI"), i)
        self.assertLess(i, names.index("Upload signed release APK"))
        self.assertIn("--require-hashes --only-binary=:all:", steps[i]["run"])
        self.assertIn("--strict --disable-pip --no-deps", steps[i]["run"])

    def test_collectors_combine_both_audits_and_publishers_recheck(self):
        for filename, job, reserve in (("project-preview-release", "collect", 1500),
                                        ("project-release", "build", 21600)):
            jobs = self.workflow(filename)["jobs"]
            collect = jobs[job]
            self.assertEqual("${{ steps.audit.outputs.status }}", collect["outputs"]["audit_status"])
            script = next(step["run"] for step in collect["steps"] if step.get("id") == "audit")
            self.assertIn("pip-audit", script)
            self.assertIn("tools/pip_audit_pillow_exception.py", script.replace("tools.", "tools/"))
            self.assertIn("android_apk_python_audit verify", script)
            self.assertIn("host_status | apk_status", script)
            publish = jobs["publish"]
            script = publish["steps"][-1]["run"]
            self.assertIn(f"require_current_audit {reserve}", script)
            self.assertNotIn("pip install", script)
            self.assertNotIn("actions/checkout", str(publish))
            lines = script.splitlines()
            for index, line in enumerate(lines):
                if line.strip().startswith(("gh release create", "gh release upload", "gh release edit",
                                            "gh api --method POST")):
                    self.assertEqual("require_current_audit", lines[index-1].strip())
            # Run the actual shell guard, with no network or gh commands.
            guard = script.split("require_current_audit() {", 1)[1].split("\n}", 1)[0]
            guard = "require_current_audit() {" + guard + "\n}\n"
            for status, timestamp, margin, good in (
                ("0", 1798758000, reserve, True), ("1", 1798757999, 0, True),
                ("1", 1798758000, 0, False), ("1", 1798757999, reserve, False),
                ("1", 1798758000-reserve-1, reserve, True), ("", 0, 0, False),
                ("2", 0, 0, False),
            ):
                run = subprocess.run(["bash", "-ec", f"AUDIT_STATUS='{status}'\ndate() {{ echo {timestamp}; }}\n"
                                      + guard + f"require_current_audit {margin}"],
                                     capture_output=True, timeout=3)
                self.assertEqual(good, run.returncode == 0, (status, timestamp, run.stderr))


if __name__ == "__main__":
    unittest.main()
