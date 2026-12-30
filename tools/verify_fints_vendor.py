"""Verify the separately distributed, patched PyFinTS wheel and source."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import importlib.metadata
import json
import sys
import zipfile
from pathlib import Path


VERSION = "5.0.1+simpleoffice.1"
UPSTREAM_VERSION = "5.0.1"
WHEEL = f"fints-{VERSION}-py3-none-any.whl"
VENDOR = Path(__file__).resolve().parents[1] / "libs/python-fints"
HASHES = {
    WHEEL: "fa10bfaed4abd270a66cdbf3b6e45200aec352546f35caa4b7d9fe6b41ca46a0",
    f"fints-{VERSION}-source.tar.gz": "6eac4f83fe402577512bcba3c807b42fe6db436d0e5dc097d9cbc8050545fbb9",
    "remediation.patch.gz": "cdacc194da30d6aeb07e36aec52b183ca396d52fb76a7db055c0a309a967437a",
    "LICENSE.txt": "da7eabb7bafdf7d3ae5e9f223aa5bdc1eece45ac569dc21b3b037520b4464768",
    "NOTICE.md": "854b2a2720625b772ec15e82eed73e21d458a0a371e9e6632299e3ca0afeefb8",
}


def verify_file(path: Path, expected: str) -> None:
    with path.open("rb") as file:
        actual = hashlib.file_digest(file, "sha256").hexdigest()
    if actual != expected:
        raise ValueError(f"PyFinTS checksum mismatch: {path.name}")


def verify_vendor(wheelhouse: Path | None = None) -> None:
    for name, digest in HASHES.items():
        verify_file(VENDOR / name, digest)
    with gzip.open(VENDOR / "remediation.patch.gz", "rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != "39c79769e45b53d2336f61a3b2ddf6ccf9c0b6d1073fe4c4f3dff04d6dccb904":
            raise ValueError("PyFinTS source patch checksum mismatch")
    for directory in (VENDOR,) if wheelhouse is None else (VENDOR, wheelhouse):
        matching = [file.name for file in directory.iterdir()
                    if file.name.casefold().startswith("fints-") and file.suffix.casefold() == ".whl"]
        if matching != [WHEEL]:
            raise ValueError("Missing, duplicate or untrusted PyFinTS wheel")
        verify_file(directory / WHEEL, HASHES[WHEEL])


def verify_installed() -> None:
    matches = [dist for dist in importlib.metadata.distributions()
               if dist.metadata.get("Name", "").casefold() == "fints"]
    if len(matches) != 1:
        raise ValueError("Missing or duplicate PyFinTS distribution")
    dist = matches[0]
    if dist.version != VERSION or dist.metadata.get("License-Expression") != "LGPL-3.0-or-later":
        raise ValueError("Incorrect PyFinTS distribution/version/license")
    with zipfile.ZipFile(VENDOR / WHEEL) as wheel:
        for name in wheel.namelist():
            if name.startswith("fints/") and not name.endswith("/"):
                if dist.locate_file(name).read_bytes() != wheel.read(name):
                    raise ValueError(f"Installed PyFinTS file differs from official wheel: {name}")
    if any(req.lower().strip().startswith("bleach") for req in dist.requires or ()):
        raise ValueError("Unexpected Bleach dependency in installed PyFinTS")


def verify_no_bleach(*, clean_environment: bool = True) -> None:
    try:
        importlib.metadata.distribution("bleach")
    except importlib.metadata.PackageNotFoundError:
        return
    if clean_environment:
        raise ValueError("Bleach unexpectedly installed in the clean banking environment")
    print("WARNUNG: Bleach ist in der bestehenden Python-Umgebung weiterhin installiert. "
          "Die verifizierte FinTS-Version benoetigt es nicht. Bitte andere Abhaengigkeiten "
          "pruefen, bevor Bleach entfernt wird. Die Umgebung ist nicht als bereinigt nachgewiesen.",
          file=sys.stderr)


def verify_audit(path: Path, upstream: Path) -> None:
    def fints_record(report: Path) -> dict:
        dependencies = json.loads(report.read_text(encoding="utf-8"))["dependencies"]
        matches = [dep for dep in dependencies if dep.get("name", "").lower() == "fints"]
        if len(matches) != 1:
            raise ValueError(f"PyFinTS audit record missing or ambiguous: {report.name}")
        return matches[0]

    local = fints_record(path)
    baseline = fints_record(upstream)
    if baseline.get("version") != UPSTREAM_VERSION or baseline.get("vulns") != [] or baseline.get("skip_reason"):
        raise ValueError("Upstream PyFinTS vulnerability audit not clean/complete")
    if local.get("skip_reason"):
        # Only the precise PyPI 404 for this downstream local version may be
        # represented by a separately checked upstream record. Never hide an
        # actual reported vulnerability or a failed/other advisory lookup.
        missing_local = f"Dependency not found on PyPI and could not be audited: fints ({VERSION})"
        if local["skip_reason"] != missing_local or "vulns" in local or "version" in local:
            raise ValueError("Unexpected downstream PyFinTS audit skip")
        print(f"Downstream PyFinTS advisory lookup: {local['skip_reason']}; verified upstream {UPSTREAM_VERSION} separately.")
    elif local.get("version") != VERSION or local.get("vulns") != []:
        raise ValueError("Downstream PyFinTS vulnerability audit not clean/complete")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheelhouse", type=Path)
    installed = parser.add_mutually_exclusive_group()
    installed.add_argument("--installed", action="store_true", help="check a new clean environment")
    installed.add_argument("--installed-upgrade", action="store_true",
                           help="check installed PyFinTS; warn about previously installed Bleach")
    parser.add_argument("--audit-report", type=Path)
    parser.add_argument("--upstream-audit-report", type=Path)
    args = parser.parse_args()
    verify_vendor(args.wheelhouse)
    if args.installed or args.installed_upgrade:
        verify_installed()
        verify_no_bleach(clean_environment=args.installed)
    if args.audit_report or args.upstream_audit_report:
        if not (args.audit_report and args.upstream_audit_report):
            parser.error("both audit reports are required")
        verify_audit(args.audit_report, args.upstream_audit_report)
    print(f"Verified PyFinTS {VERSION}: wheel/source/patch + requested checks")


if __name__ == "__main__":
    main()
