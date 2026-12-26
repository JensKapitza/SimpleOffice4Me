from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tools.check_project_policy import policy_errors

VALID_AGENTS = """
Sicherheit und Datenintegrität
Root Cause vor Symptom-Fix
Best-of-all
Definition of Done
python -m compileall -q app tools
python -m unittest discover -s tests -v
pip-audit
tools/cra_check.py
SBOM
"""

VALID_CI = """
jobs:
  pr-regression:
    if: github.event_name == 'pull_request'
    strategy:
      matrix:
        python-version: ['3.14']
  python315-pr:
    if: github.event_name == 'pull_request'
    continue-on-error: true
    steps:
      - with:
          python-version: '3.15'
  tests:
    if: github.event_name != 'pull_request'
    continue-on-error: ${{ matrix.runtime == 'experimental' }}
    strategy:
      matrix:
        include:
          - {python-version: "3.14", os: ubuntu-24.04, runtime: stable}
          - {python-version: "3.15", os: ubuntu-24.04, runtime: experimental}
  quality-gates:
python simpleoffice_runtime_support.py
python tools/check_project_policy.py .
python tools/check_file_size.py . --limit 1000
python tools/check_function_size.py app tools --limit 300
python tools/check_secret_leaks.py .
python -m compileall -q app tools
python -m unittest discover -s tests -v
python -m pip_audit
python tools/cra_check.py
python tools/generate_sbom.py
"""

class ProjectPolicyTest(unittest.TestCase):
    def make_repo(self) -> Path:
        tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(tempdir.cleanup)
        root = Path(tempdir.name)
        (root / ".github" / "workflows").mkdir(parents=True)
        (root / "AGENTS.md").write_text(VALID_AGENTS, encoding="utf-8")
        (root / ".github" / "copilot-instructions.md").write_text(
            "Follow AGENTS.md before modifying this repository.\n", encoding="utf-8"
        )
        (root / ".github" / "workflows" / "ci.yml").write_text(VALID_CI, encoding="utf-8")
        (root / "pyproject.toml").write_text(
            '[project]\nrequires-python = ">=3.11"\n', encoding="utf-8"
        )
        return root

    def test_valid_python_repository_has_no_policy_errors(self) -> None:
        root = self.make_repo()
        self.assertEqual([], policy_errors(root))

    def test_missing_ci_gate_is_reported(self) -> None:
        root = self.make_repo()
        ci_path = root / ".github" / "workflows" / "ci.yml"
        ci_path.write_text(VALID_CI.replace("python -m pip_audit\n", ""), encoding="utf-8")

        errors = policy_errors(root)

        self.assertTrue(any("python -m pip_audit" in error for error in errors), errors)

    def test_pr_matrix_rejects_readded_python_311_or_missing_python_314(self) -> None:
        root = self.make_repo()
        ci_path = root / ".github" / "workflows" / "ci.yml"
        for matrix in ("['3.11', '3.14']", "['3.15']"):
            with self.subTest(matrix=matrix):
                ci_path.write_text(VALID_CI.replace("['3.14']", matrix), encoding="utf-8")
                errors = policy_errors(root)
                self.assertTrue(any("Python 3.14 only" in error for error in errors), errors)

    def test_full_ci_rejects_readded_python_311(self) -> None:
        root = self.make_repo()
        ci_path = root / ".github" / "workflows" / "ci.yml"
        ci_path.write_text(VALID_CI.replace(
            "        include:\n",
            "        include:\n          - {python-version: '3.11', os: ubuntu-24.04, runtime: stable}\n",
        ), encoding="utf-8")
        errors = policy_errors(root)
        self.assertTrue(any("full CI" in error for error in errors), errors)

    def test_stable_and_experimental_jobs_cannot_swap_blocking_status(self) -> None:
        root = self.make_repo()
        ci_path = root / ".github" / "workflows" / "ci.yml"
        mutations = (
            ("pr-regression:\n", "pr-regression:\n    continue-on-error: true\n", "as a blocking job"),
            ("matrix.runtime == 'experimental'", "matrix.runtime == 'stable'", "full CI"),
            ("continue-on-error: true", "continue-on-error: false", "remain experimental and non-blocking"),
        )
        for before, after, expected in mutations:
            with self.subTest(expected=expected):
                ci_path.write_text(VALID_CI.replace(before, after), encoding="utf-8")
                errors = policy_errors(root)
                self.assertTrue(any(expected in error for error in errors), errors)

    def test_python_baseline_cannot_be_raised_silently(self) -> None:
        root = self.make_repo()
        (root / "pyproject.toml").write_text(
            '[project]\nrequires-python = ">=3.12"\n', encoding="utf-8"
        )

        errors = policy_errors(root)

        self.assertTrue(any("Python >=3.11" in error for error in errors), errors)

if __name__ == "__main__":
    unittest.main()
