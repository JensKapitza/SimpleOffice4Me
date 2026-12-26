#!/usr/bin/env python3
"""Validate repository-level development policy and CI consistency.

This check intentionally avoids third-party dependencies so it can run before
or alongside the normal test suite on every supported Python version.
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

REQUIRED_AGENT_MARKERS = (
    "Sicherheit und Datenintegrität",
    "Root Cause vor Symptom-Fix",
    "Best-of-all",
    "Definition of Done",
    "python -m compileall -q app tools",
    "python -m unittest discover -s tests -v",
    "pip-audit",
    "tools/cra_check.py",
    "SBOM",
)

REQUIRED_CI_MARKERS = (
    "python simpleoffice_runtime_support.py",
    "python tools/check_project_policy.py .",
    "python tools/check_file_size.py . --limit 1000",
    "python tools/check_function_size.py app tools --limit 300",
    "python -m compileall -q app tools",
    "python -m unittest discover -s tests -v",
    "python tools/check_secret_leaks.py .",
    "python -m pip_audit",
    "python tools/cra_check.py",
    "python tools/generate_sbom.py",
)

def _read(path: Path, errors: list[str]) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        errors.append(f"missing required file: {path}")
    except (OSError, UnicodeError) as exc:
        errors.append(f"cannot read {path}: {exc}")
    return ""

def _missing_markers(text: str, markers: tuple[str, ...]) -> list[str]:
    return [marker for marker in markers if marker not in text]

def validate_agents(root: Path, errors: list[str]) -> None:
    text = _read(root / "AGENTS.md", errors)
    if not text:
        return
    for marker in _missing_markers(text, REQUIRED_AGENT_MARKERS):
        errors.append(f"AGENTS.md is missing policy marker: {marker}")

def validate_copilot_instructions(root: Path, errors: list[str]) -> None:
    text = _read(root / ".github" / "copilot-instructions.md", errors)
    if text and "AGENTS.md" not in text:
        errors.append(".github/copilot-instructions.md must point to AGENTS.md")

def validate_python_requirement(root: Path, errors: list[str]) -> None:
    text = _read(root / "pyproject.toml", errors)
    if not text:
        return
    match = re.search(r'^requires-python\s*=\s*["\']([^"\']+)["\']', text, re.MULTILINE)
    if match is None:
        errors.append("pyproject.toml does not define requires-python")
        return
    requirement = match.group(1).replace(" ", "")
    if requirement != ">=3.11":
        errors.append(
            "pyproject.toml requires-python must require Python >=3.11; "
            f"found {match.group(1)!r}"
        )

def _ci_job(text: str, name: str) -> str:
    match = re.search(rf"(?ms)^  {name}:\n(.*?)(?=^  [\w-]+:|\Z)", text)
    return match.group(1) if match else ""

def validate_ci_runtime_matrix(text: str, errors: list[str]) -> None:
    pull_requests = _ci_job(text, "pr-regression")
    if (
        "    if: github.event_name == 'pull_request'\n" not in pull_requests
        or re.findall(r"(?m)^        python-version: \[(.*)\]$", pull_requests) != ["'3.14'"]
        or re.search(r"(?m)^    continue-on-error:", pull_requests)
    ):
        errors.append("ci.yml PR regression must run Python 3.14 only, as a blocking job")

    full_ci = _ci_job(text, "tests")
    include = re.search(r"(?ms)^        include:\n(.*?)(?=^    steps:|\Z)", full_ci)
    rows = (line.strip() for line in include.group(1).splitlines()) if include else ()
    matrix_rows = [
        re.fullmatch(r'- \{python-version: "([^"]+)", os: [^,]+, runtime: ([^}]+)\}', row)
        for row in rows
        if row and not row.startswith("#")
    ]
    if (
        "    if: github.event_name != 'pull_request'\n" not in full_ci
        or [row.groups() if row else None for row in matrix_rows] != [("3.14", "stable"), ("3.15", "experimental")]
        or "    continue-on-error: ${{ matrix.runtime == 'experimental' }}\n" not in full_ci
    ):
        errors.append("ci.yml full CI must keep Python 3.14 blocking and Python 3.15 experimental")

    experimental_pr = _ci_job(text, "python315-pr")
    if (
        "    if: github.event_name == 'pull_request'\n" not in experimental_pr
        or "    continue-on-error: true\n" not in experimental_pr
        or "          python-version: '3.15'\n" not in experimental_pr
    ):
        errors.append("ci.yml Python 3.15 pull-request job must remain experimental and non-blocking")

def validate_ci(root: Path, errors: list[str]) -> None:
    text = _read(root / ".github" / "workflows" / "ci.yml", errors)
    if not text:
        return
    for marker in _missing_markers(text, REQUIRED_CI_MARKERS):
        errors.append(f"ci.yml is missing required quality gate: {marker}")
    validate_ci_runtime_matrix(text, errors)

def policy_errors(root: Path) -> list[str]:
    root = root.resolve()
    errors: list[str] = []
    validate_agents(root, errors)
    validate_copilot_instructions(root, errors)
    validate_python_requirement(root, errors)
    validate_ci(root, errors)
    return errors

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", nargs="?", default=".")
    args = parser.parse_args()

    errors = policy_errors(Path(args.root))
    if not errors:
        print("OK: project policy, Python baseline and CI quality gates are consistent")
        return 0

    print("Project policy consistency errors:")
    for error in errors:
        print(f"- {error}")
    return 1

if __name__ == "__main__":
    raise SystemExit(main())
