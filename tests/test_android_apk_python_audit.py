"""Offline, synthetic APK and publisher boundary tests (no signing or network)."""
import copy
from datetime import timedelta
import io
import json
from pathlib import Path
import subprocess
import shutil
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
        self.report = root / "audit.json"
        self.receipt = root / "receipt.json"
        self.before = CUTOFF - timedelta(seconds=1)
        self.write_fixture("13.1.0")

    def write_fixture(self, pillow_version):
        self.gradle.write_text(f"install 'Pillow=={pillow_version}'\ninstall 'cffi==2.0.0'\n")
        nested = io.BytesIO()
        with zipfile.ZipFile(nested, "w") as archive:
            for name, version in (("Pillow", pillow_version), ("cffi", "2.0.0"), ("demo", "1.0")):
                archive.writestr(f"{name}-{version}.dist-info/METADATA",
                                 f"Name: {name}\nVersion: {version}\n")
        with zipfile.ZipFile(self.apk, "w") as archive:
            archive.writestr("assets/chaquopy/requirements-common.imy", nested.getvalue())
        self.expected = {"pillow": pillow_version, "cffi": "2.0.0", "demo": "1.0"}
        self.clean = {"dependencies": [{"name": n, "version": v, "vulns": []}
                                       for n, v in self.expected.items()]}
        self.affected = copy.deepcopy(self.clean)
        self.affected["dependencies"][0]["vulns"] = [{"id": ADVISORY, "aliases": []}]

    def write(self, report, status, now=None):
        self.report.write_text(json.dumps(report))
        audit.create_receipt(self.apk, self.gradle, self.report, status, self.receipt, now=now)

    def test_inventory_and_clean_receipt_after_cutoff(self):
        self.assertEqual(self.expected, audit.inventory(self.apk, self.gradle))
        self.write(self.clean, 0, CUTOFF)
        self.assertEqual(audit.verify_receipt(self.apk, self.gradle, self.receipt, now=CUTOFF), 0)

    def test_affected_receipt_expires_without_rebuilding(self):
        self.write_fixture("13.0.0")
        # Preserve the historical audit exception boundary independently of the
        # stricter APK inventory floor introduced by the security upgrade.
        self.assertEqual(1, audit.validate_report(self.affected, self.expected, 1, now=self.before))
        for now in (CUTOFF, CUTOFF + timedelta(seconds=1)):
            with self.subTest(now=now), self.assertRaisesRegex(ValueError, "block this release"):
                audit.validate_report(self.affected, self.expected, 1, now=now)
        # An already issued, byte-matching legacy receipt must not bypass the
        # new security floor, even when checked with a pre-cutoff timestamp.
        legacy = {"schema": 1, "apk_sha256": audit.digest(self.apk), "audit_status": 1,
                  "inventory": self.expected, "report": self.affected}
        self.receipt.write_text(json.dumps(legacy))
        for now in (self.before, CUTOFF, CUTOFF + timedelta(seconds=1)):
            with self.subTest(now=now), self.assertRaisesRegex(ValueError, "below the 13.1.0 security baseline"):
                audit.verify_receipt(self.apk, self.gradle, self.receipt, now=now)
            with self.subTest(now=now), self.assertRaisesRegex(ValueError, "below the 13.1.0 security baseline"):
                self.write(self.affected, 1, now)

    def test_fixed_version_finding_is_not_covered_by_legacy_exception(self):
        for now in (self.before, CUTOFF):
            with self.subTest(now=now), self.assertRaisesRegex(ValueError, "block this release"):
                self.write(self.affected, 1, now)
            self.assertFalse(self.receipt.exists())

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
            [{"name": "pillow", "version": "13.1.0", "vulns": None}] + rows[1:],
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
        self.gradle.write_text("install 'Pillow==13.1.1'\n")
        with self.assertRaises(ValueError):
            self.write(self.clean, 0)

    def test_smoke_diagnoses_two_packages_without_creating_a_receipt(self):
        report = copy.deepcopy(self.affected)
        report["dependencies"][1]["vulns"] = [{
            "id": "GHSA-fixture-fixture-fixture",
            "aliases": ["CVE-2026-1234", "CVE-2026-1234"],
            "description": "::error::DO-NOT-LOG",
            "fix_versions": ["DO-NOT-LOG"],
        }]
        self.report.write_text(json.dumps(report))
        command = ["python", "-m", "tools.android_apk_python_audit",
                   "diagnose-smoke", str(self.apk), str(self.report), "--gradle",
                   str(self.gradle), "--status", "1"]
        run = subprocess.run(command, capture_output=True, text=True, timeout=5)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertEqual(1, len(run.stdout.splitlines()))
        expected = {"kind": "apk-python-audit-diagnostic", "audit_exit_status": 1,
                    "affected": [{"name": "cffi", "version": "2.0.0",
                                  "advisory_ids": ["CVE-2026-1234", "GHSA-fixture-fixture-fixture"]},
                                 {"name": "pillow", "version": "13.1.0",
                                  "advisory_ids": [ADVISORY]}]}
        self.assertEqual(expected, json.loads(run.stdout))
        self.assertNotIn("DO-NOT-LOG", run.stdout + run.stderr)
        self.assertFalse(self.receipt.exists())
        with self.assertRaisesRegex(ValueError, "block this release"):
            self.write(report, 1, self.before)
        self.assertFalse(self.receipt.exists())

    def test_smoke_diagnostic_fails_closed_for_invalid_or_missing_report(self):
        raw = copy.deepcopy(self.affected)
        base = raw["dependencies"][0]["vulns"][0]
        for bad in ("::error::unsafe\ntext", "é", "x" * 129):
            modified = copy.deepcopy(raw)
            modified["dependencies"][0]["vulns"][0] = {**base, "id": bad}
            with self.subTest(bad=bad):
                self.report.write_text(json.dumps(modified))
                with self.assertRaises(ValueError):
                    audit.diagnose_smoke(self.apk, self.gradle, self.report, 1)
        cases = [(self.clean, 1), (self.affected, 2), (self.clean, 255),
                 ({"dependencies": raw["dependencies"][:-1]}, 1)]
        for report, status in cases:
            self.report.write_text(json.dumps(report))
            with self.subTest(status=status), self.assertRaises(ValueError):
                audit.diagnose_smoke(self.apk, self.gradle, self.report, status)
        oversized = copy.deepcopy(raw)
        oversized["dependencies"][0]["vulns"][0]["aliases"] = ["CVE-2026-1234"] * 513
        self.report.write_text(json.dumps(oversized))
        with self.assertRaises(ValueError):
            audit.diagnose_smoke(self.apk, self.gradle, self.report, 1)
        self.report.write_text("x" * (4 * 1024 * 1024 + 1))
        with self.assertRaises(ValueError):
            audit.diagnose_smoke(self.apk, self.gradle, self.report, 1)
        for malformed in ('{"dependencies":[],"dependencies":[]}', '{"dependencies": NaN}', '{'):
            self.report.write_text(malformed)
            with self.assertRaises(ValueError):
                audit.diagnose_smoke(self.apk, self.gradle, self.report, 1)
        self.report.unlink()
        with self.assertRaises(OSError):
            audit.diagnose_smoke(self.apk, self.gradle, self.report, 1)
        self.assertFalse(self.receipt.exists())

    def test_smoke_diagnostic_is_not_a_pillow_policy_exception(self):
        for report, status in ((self.clean, 0), (self.affected, 1)):
            self.report.write_text(json.dumps(report))
            diagnostic = json.loads(audit.diagnose_smoke(self.apk, self.gradle, self.report, status))
            self.assertEqual(status, diagnostic["audit_exit_status"])
            self.assertFalse(self.receipt.exists())
            self.assertEqual(bool(status), bool(diagnostic["affected"]))
        with self.assertRaisesRegex(ValueError, "block this release"):
            self.write(self.affected, 1, CUTOFF)
        self.assertFalse(self.receipt.exists())

    def test_updated_android_pypdf_pin_rejects_stale_actual_wheel(self):
        self.gradle.write_text(self.gradle.read_text() + "install 'pypdf==7.4.2'\n")
        nested = io.BytesIO()
        with zipfile.ZipFile(nested, "w") as archive:
            archive.writestr("pypdf-7.0.1.dist-info/METADATA", "Name: pypdf\nVersion: 7.0.1\n")
        with zipfile.ZipFile(self.apk, "a") as archive:
            archive.writestr("assets/chaquopy/requirements-arm64-v8a.imy", nested.getvalue())
        with self.assertRaisesRegex(ValueError, "pypdf==7.4.2"):
            audit.inventory(self.apk, self.gradle)
        self.assertFalse(self.receipt.exists())
        # A fresh APK with exactly the new pin passes the same inventory and receipt boundary.
        current_apk = self.apk.with_name("updated-fixture.apk")
        nested = io.BytesIO()
        with zipfile.ZipFile(nested, "w") as archive:
            archive.writestr("pypdf-7.4.2.dist-info/METADATA", "Name: pypdf\nVersion: 7.4.2\n")
        with zipfile.ZipFile(self.apk) as old, zipfile.ZipFile(current_apk, "w") as updated:
            common = "assets/chaquopy/requirements-common.imy"
            updated.writestr(common, old.read(common))
            updated.writestr("assets/chaquopy/requirements-arm64-v8a.imy", nested.getvalue())
        report = copy.deepcopy(self.clean)
        report["dependencies"].append({"name": "pypdf", "version": "7.4.2", "vulns": []})
        self.report.write_text(json.dumps(report))
        audit.create_receipt(current_apk, self.gradle, self.report, 0, self.receipt)
        self.assertEqual(0, audit.verify_receipt(current_apk, self.gradle, self.receipt))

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
        self.assertEqual("cffi==2.0.0\ndemo==1.0\npillow==13.1.0\n", inventory_path.read_text())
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


class AndroidSmokeAuditWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.workflow = yaml.safe_load(
            Path(".github/workflows/android-apk-build.yml").read_text(encoding="utf-8")
        )
        self.steps = self.workflow["jobs"]["apk"]["steps"]
        self.scope = next(step for step in self.steps if step.get("id") == "apk-audit-scope")

    def test_workflow_yaml_parser_is_declared_in_test_extra_only(self):
        import ast
        import tomllib
        from packaging.requirements import Requirement

        project = tomllib.loads(Path("pyproject.toml").read_text())["project"]
        self.assertIn("PyYAML==6.0.5", project["optional-dependencies"]["test"])
        self.assertNotIn("pyyaml", {Requirement(item).name.casefold() for item in project["dependencies"]})
        legacy = ast.parse(Path("setup.py").read_text())
        call = next(stmt.value for stmt in legacy.body if isinstance(stmt, ast.Expr)
                    and isinstance(stmt.value, ast.Call) and getattr(stmt.value.func, "id", None) == "setup")
        extras = ast.literal_eval(next(arg.value for arg in call.keywords if arg.arg == "extras_require"))
        self.assertEqual(project["optional-dependencies"]["test"], extras["test"])
        lock = Path("requirements-ci-security-tools.txt").read_text()
        self.assertIn("pyyaml==6.0.5", lock)
        self.assertIn("sha256:33a42822785818bfb7622680a044ac602ff6552c4fd42b126d6ffeee0829e041", lock)
        self.assertIn("3.14", self.workflow["jobs"]["apk"]["strategy"]["matrix"]["include"][0]["python"])

    def test_existing_release_variant_is_audited_after_cleanup_with_no_secrets(self):
        names = [step.get("name", "") for step in self.steps]
        audit_index = names.index("Audit the ephemeral signed release smoke APK Python inventory")
        audit_step = self.steps[audit_index]
        setup = next(step for step in self.steps if step.get("id") == "apk-audit-python")
        upload = self.steps[audit_index + 1]
        self.assertEqual({"contents": "read"}, self.workflow["permissions"])
        self.assertEqual("arm64-v8a", self.workflow["jobs"]["apk"]["strategy"]["matrix"]["include"][0]["abi"])
        for name in ("Build debug APK and ephemeral signed release smoke APK",
                     "Verify ephemeral signed release smoke APK", "Remove ephemeral release signing key"):
            self.assertLess(names.index(name), audit_index)
        self.assertLess(audit_index, names.index("Upload installable APK"))
        self.assertEqual("3.12", setup["with"]["python-version"])
        self.assertIs(setup["with"]["update-environment"], False)
        self.assertEqual("github.event_name == 'pull_request'", self.scope["if"])
        for step in (setup, audit_step, upload):
            self.assertEqual("github.event_name == 'pull_request' && steps.apk-audit-scope.outputs.run != 'false'",
                             step["if"])
            self.assertNotIn("secrets.", str(step))
            self.assertNotIn("continue-on-error", step)
        script = audit_step["run"]
        self.assertIn("apk=android/apk/app/build/outputs/apk/release/app-release.apk", script)
        self.assertIn('test ! -e "$RUNNER_TEMP/android-release-smoke"', script)
        signed = self.workflow_for_signed_audit()
        for option in ("--require-hashes --only-binary=:all: -r requirements-ci-security-tools.txt",
                       "pip_audit --strict --disable-pip --no-deps",
                       "--format=json --aliases=on --desc=off --output"):
            self.assertIn(option, script)
            self.assertIn(option, signed)
        self.assertLess(script.index("pip_audit --strict"), script.index("android_apk_python_audit diagnose-smoke"))
        self.assertLess(script.index("android_apk_python_audit diagnose-smoke"),
                        script.index("android_apk_python_audit receipt"))
        self.assertNotIn("diagnose-smoke", signed)
        self.assertNotIn("continue-on-error", audit_step)
        for action in ("inventory", "receipt", "verify", "diagnose-smoke"):
            self.assertIn(f"tools.android_apk_python_audit {action}", script)
        self.assertIn('[[ "$verified" = "$status" ]]', script)
        self.assertIn('sha256sum --strict --check "$out/APK-SHA256SUMS"', script)
        self.assertIn("Android-Python-Audit.json", upload["with"]["path"])
        self.assertNotIn(".apk", upload["with"]["path"])
        self.assertEqual("error", upload["with"]["if-no-files-found"])

    @staticmethod
    def workflow_for_signed_audit():
        data = yaml.safe_load(Path(".github/workflows/android-apk-release.yml").read_text())
        return next(step["run"] for step in data["jobs"]["release"]["steps"]
                    if step.get("name") == "Audit the signed APK's embedded Python inventory")

    def test_paths_trigger_and_selector_cover_audit_changes(self):
        import fnmatch
        import re
        paths = self.workflow[True]["pull_request"]["paths"]
        scope_paths = re.findall(r"'([^']+)'", self.scope["run"].split("git diff --name-only HEAD^1 HEAD --", 1)[1]
                                 .split(')"; then', 1)[0])
        self.assertEqual(len(scope_paths), len(set(scope_paths)))
        required = ("tools/android_apk_python_audit.py", "tests/test_android_apk_python_audit.py",
                    "tools/pip_audit_pillow_exception.py", "tests/test_pillow_audit_exception.py",
                    "requirements-ci-security-tools.txt", ".github/workflows/android-apk-release.yml",
                    ".github/workflows/project-preview-release.yml", ".github/workflows/project-release.yml")
        self.assertTrue(set(required).issubset(scope_paths))
        for path in scope_paths:
            self.assertTrue(any(fnmatch.fnmatch(path, trigger) for trigger in paths), path)

    @unittest.skipUnless(shutil.which("git") and shutil.which("bash"), "needs git and bash")
    def test_actual_scope_script_checks_merge_delta_and_unknown_ancestry(self):
        import os
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            env = {**os.environ, "GIT_AUTHOR_NAME": "CI Fixture", "GIT_AUTHOR_EMAIL": "ci@example.invalid",
                   "GIT_COMMITTER_NAME": "CI Fixture", "GIT_COMMITTER_EMAIL": "ci@example.invalid"}
            def git(*args, input=None):
                return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
                                       *args], cwd=root, env=env, input=input,
                                      text=True, capture_output=True, check=True, timeout=5).stdout.strip()

            git("init", "-q")
            git("commit", "--allow-empty", "-qm", "base")
            base = git("rev-parse", "HEAD")
            output = root / "github-output"

            def evaluate(head):
                output.write_text("", encoding="utf-8")
                run = subprocess.run(["bash", "-c", self.scope["run"]], cwd=root,
                                     env={**env, "PR_HEAD": head, "GITHUB_OUTPUT": str(output)},
                                     capture_output=True, text=True, timeout=5)
                self.assertEqual(0, run.returncode, run.stderr)
                return output.read_text(encoding="utf-8").strip()

            # An unrelated PR can skip; a changed security policy/lock/implementation cannot.
            for path, want in (("app/inventory.py", "run=false"),
                               ("requirements-ci-security-tools.txt", "run=true"),
                               ("tools/android_apk_python_audit.py", "run=true"),
                               (".github/workflows/project-release.yml", "run=true")):
                with self.subTest(path=path):
                    git("reset", "--hard", base)
                    file = root / path
                    file.parent.mkdir(parents=True, exist_ok=True)
                    file.write_text("fixture", encoding="utf-8")
                    git("add", path)
                    tree = git("write-tree")
                    head = git("commit-tree", tree, "-p", base, input="head")
                    merge = git("commit-tree", tree, "-p", base, "-p", head, input="merge")
                    git("reset", "--hard", merge)
                    self.assertEqual(want, evaluate(head))
                    self.assertEqual("run=true", evaluate("0" * 40))
                    self.assertEqual("run=true", evaluate(""))
                    git("reset", "--hard", head)
                    self.assertEqual("run=true", evaluate(head))


if __name__ == "__main__":
    unittest.main()
