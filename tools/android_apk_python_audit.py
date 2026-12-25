"""Audit the exact embedded Python inventory of a signed APK, not host Python."""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import sys
import zipfile

from packaging.utils import canonicalize_name
from packaging.version import Version

from tools.android_apk_python_sbom import (
    enforce_android_pillow_policy, enforce_gradle_package_pins, packaged_distributions,
)
from tools.pip_audit_pillow_exception import check_audit


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def invalid_constant(_value):
    raise ValueError("Non-finite JSON value")


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object,
                      parse_constant=invalid_constant)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inventory(apk, gradle):
    packages = packaged_distributions(apk)
    enforce_android_pillow_policy(packages)
    enforce_gradle_package_pins(packages, gradle)
    result = {}
    for package in packages:
        name = canonicalize_name(package.metadata["Name"])
        version = str(Version(package.version))
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name):
            raise ValueError("Invalid embedded distribution name")
        result[name] = version
    return dict(sorted(result.items()))


def validate_report_inventory(report, expected, status):
    if type(status) is not int or status not in (0, 1):
        raise ValueError("Audit did not finish normally")
    if not isinstance(report, dict) or not isinstance(report.get("dependencies"), list):
        raise ValueError("Invalid audit report")
    seen = {}
    findings = 0
    for row in report["dependencies"]:
        if not isinstance(row, dict) or "skip_reason" in row:
            raise ValueError("Audit did not cover all APK distributions")
        name, version, vulns = row.get("name"), row.get("version"), row.get("vulns")
        if not isinstance(name, str) or not isinstance(version, str) or not isinstance(vulns, list):
            raise ValueError("Invalid audit dependency")
        name = canonicalize_name(name)
        if name in seen:
            raise ValueError("Duplicate audited dependency")
        seen[name] = str(Version(version))
        for vuln in vulns:
            if not isinstance(vuln, dict) or not isinstance(vuln.get("id"), str):
                raise ValueError("Invalid vulnerability")
            aliases = vuln.get("aliases", [])
            if not isinstance(aliases, list) or not all(isinstance(item, str) for item in aliases):
                raise ValueError("Invalid vulnerability aliases")
        findings += len(vulns)
    if not expected or seen != expected or bool(findings) != bool(status):
        raise ValueError("Audit report does not match exact APK inventory or exit status")


def validate_report(report, expected, status, *, now: datetime | None = None):
    validate_report_inventory(report, expected, status)
    if check_audit(status, json.dumps(report), now=now):
        raise ValueError("APK audit findings block this release")
    return status



def diagnose_smoke(apk, gradle, report_path, status):
    """Return bounded structured finding identities, not a policy receipt."""
    if report_path.stat().st_size > 4 * 1024 * 1024:
        raise ValueError("Smoke audit report exceeds diagnostic bound")
    expected = inventory(apk, gradle)
    report = load_json(report_path)
    validate_report_inventory(report, expected, status)
    affected = {}
    count = 0
    for row in report["dependencies"]:
        if not row["vulns"]:
            continue
        name = canonicalize_name(row["name"])
        ids = set()
        for vuln in row["vulns"]:
            for advisory in (vuln["id"], *vuln.get("aliases", [])):
                count += 1
                if count > 512 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", advisory):
                    raise ValueError("Invalid or oversized smoke advisory identifier list")
                ids.add(advisory)
        affected[name] = {"name": name, "version": expected[name], "advisory_ids": sorted(ids)}
    # No raw descriptions, URLs, paths, credentials, or arbitrary scanner fields.
    result = {"kind": "apk-python-audit-diagnostic", "audit_exit_status": status,
              "affected": [affected[name] for name in sorted(affected)]}
    encoded = json.dumps(result, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    if len(encoded) > 65536:
        raise ValueError("Smoke audit diagnostic exceeds output bound")
    return encoded


def create_receipt(apk, gradle, report_path, status, output, *, now=None):
    expected = inventory(apk, gradle)
    report = load_json(report_path)
    validate_report(report, expected, status, now=now)
    receipt = {"schema": 1, "apk_sha256": digest(apk), "audit_status": status,
               "inventory": expected, "report": report}
    output.write_text(json.dumps(receipt, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def verify_receipt(apk, gradle, receipt_path, *, now=None):
    receipt = load_json(receipt_path)
    if not isinstance(receipt, dict) or type(receipt.get("schema")) is not int or receipt["schema"] != 1:
        raise ValueError("Invalid APK audit receipt")
    expected = inventory(apk, gradle)
    if receipt.get("apk_sha256") != digest(apk) or receipt.get("inventory") != expected:
        raise ValueError("APK audit receipt does not match this APK")
    return validate_report(receipt.get("report"), expected, receipt.get("audit_status"), now=now)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["inventory", "receipt", "verify", "diagnose-smoke"])
    parser.add_argument("apk", type=Path)
    parser.add_argument("file", type=Path)
    parser.add_argument("--gradle", type=Path, default=Path("android/apk/app/build.gradle"))
    parser.add_argument("--report", type=Path)
    parser.add_argument("--status", type=int)
    args = parser.parse_args()
    try:
        if args.mode == "inventory":
            expected = inventory(args.apk, args.gradle)
            args.file.write_text("".join(f"{n}=={v}\n" for n, v in expected.items()), encoding="utf-8")
        elif args.mode == "receipt":
            if args.report is None or args.status is None:
                parser.error("--report and --status required")
            create_receipt(args.apk, args.gradle, args.report, args.status, args.file)
        elif args.mode == "diagnose-smoke":
            if args.status is None:
                parser.error("--status required")
            print(diagnose_smoke(args.apk, args.gradle, args.file, args.status))
        else:
            print(verify_receipt(args.apk, args.gradle, args.file))
    except (OSError, ValueError, zipfile.BadZipFile, RecursionError) as exc:
        parser.error("Invalid or unavailable smoke audit diagnostic"
                     if args.mode == "diagnose-smoke" else str(exc))


if __name__ == "__main__":
    main()
