#!/usr/bin/env python3
"""CycloneDX inventory of a verified bundled desktop CPython seed and its pip wheel.

Downloaded-at-first-start Piper wheels and voice models are not bundled in
this artifact. Their independent pinned manifest remains separate.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from email.parser import BytesParser
import hashlib
import json
from pathlib import Path
import re
import runpy
import sys
import uuid
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from tools.generate_sbom import write_xml_sbom  # noqa: E402

_REVISION = re.compile(r"[0-9a-f]{40}")
_VERSION = re.compile(r"(3\.(?:12|14))\.\d+")
_PIP_WHEEL = re.compile(r"pip-([0-9]+(?:\.[0-9]+)+)-py3-none-any\.whl")
_SEED = runpy.run_path(str(ROOT / "app/desktop_piper_python.py"))


def digest(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _hash(path: Path) -> list[dict]:
    return [{"alg": "SHA-256", "content": digest(path)}]


def _bootstrap_pip(seed: Path, version: str) -> dict:
    wheel_dir = seed / f"lib/python{version}/ensurepip/_bundled"
    wheels = sorted(wheel_dir.glob("*.whl"))
    if len(wheels) != 1 or not (match := _PIP_WHEEL.fullmatch(wheels[0].name)):
        raise ValueError("Expected one ordinary bundled pip wheel")
    wheel = wheels[0]
    pip_version = match[1]
    with zipfile.ZipFile(wheel) as archive:
        parts = [entry for entry in archive.infolist() if entry.filename.endswith(".dist-info/METADATA")]
        if (len(parts) != 1 or parts[0].filename != f"pip-{pip_version}.dist-info/METADATA"
                or parts[0].file_size > 256 * 1024):
            raise ValueError("Unexpected bundled pip metadata")
        message = BytesParser().parsebytes(archive.read(parts[0]), headersonly=True)
    if message.get_all("Name") != ["pip"] or message.get_all("Version") != [pip_version]:
        raise ValueError("Bundled pip metadata does not match the wheel name")
    return {"type":"library", "name":"pip", "version":pip_version,
            "bom-ref":f"pkg:pypi/pip@{pip_version}", "purl":f"pkg:pypi/pip@{pip_version}",
            "hashes":_hash(wheel), "properties":[{"name":"simpleoffice:distribution","value":"bundled-ensurepip-wheel"}]}


def build_seed_sbom(seed: Path, artifact: Path, revision: str) -> dict:
    if not _REVISION.fullmatch(revision):
        raise ValueError("Expected full release Git revision")
    if seed.is_symlink() or artifact.is_symlink() or not artifact.is_file():
        raise ValueError("Expected regular seed and artifact")
    manifest = seed / "runtime.json"
    if (manifest.is_symlink() or not manifest.is_file()
            or manifest.stat().st_size > 2 * 1024 * 1024):
        raise ValueError("Invalid seed manifest")
    metadata = json.loads(manifest.read_bytes())
    match = _VERSION.fullmatch(str(metadata.get("python_version", "")))
    if not match or metadata.get("version") != match[1]:
        raise ValueError("Invalid seed Python version")
    version = match[1]
    _SEED["verified_seed"](seed, expected_version=version)
    license_file = seed / f"lib/python{version}/LICENSE.txt"
    if not license_file.is_file():
        raise ValueError("CPython redistribution license missing")
    pip = _bootstrap_pip(seed,version)
    artifact_hash = digest(artifact)
    manifest_hash = digest(manifest)
    project_ref = f"simpleoffice4me:desktop-piper-seed:{revision}"
    artifact_ref = f"file:sha256:{artifact_hash}"
    python_ref = f"cpython-seed:sha256:{manifest_hash}"
    bundled = {"type":"framework","name":"CPython","version":metadata["python_version"],
               "bom-ref":python_ref,
               "licenses":[{"license":{"name":"CPython redistribution license (bundled LICENSE.txt)"}}],
               "properties":[{"name":"simpleoffice:distribution","value":"bundled-relocatable-seed"},
                             {"name":"simpleoffice:seed-manifest-sha256","value":manifest_hash},
                             {"name":"simpleoffice:license-sha256","value":digest(license_file)},
                             {"name":"simpleoffice:seed-file-count","value":str(len(metadata["files"]))}]}
    file = {"type":"file","name":artifact.name,"bom-ref":artifact_ref,
            "hashes":[{"alg":"SHA-256","content":artifact_hash}]}
    serial = uuid.uuid5(uuid.NAMESPACE_URL, f"{revision}:{artifact_hash}:{manifest_hash}")
    return {"bomFormat":"CycloneDX","specVersion":"1.6","serialNumber":f"urn:uuid:{serial}","version":1,
            "metadata":{"timestamp":datetime.now(timezone.utc).isoformat(),
                        "component":{"type":"application","name":"SimpleOffice4Me desktop private Python seed",
                                     "version":revision,"bom-ref":project_ref}},
            "components":[file,bundled,pip],
            "dependencies":[{"ref":project_ref,"dependsOn":[artifact_ref]},
                            {"ref":artifact_ref,"dependsOn":[python_ref]},
                            {"ref":python_ref,"dependsOn":[pip["bom-ref"]]},
                            {"ref":pip["bom-ref"],"dependsOn":[]}]}


def main() -> None:
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed",type=Path,required=True)
    parser.add_argument("--artifact",type=Path,required=True)
    parser.add_argument("--revision",required=True)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--xml-output",type=Path,required=True)
    args=parser.parse_args()
    bom=build_seed_sbom(args.seed,args.artifact,args.revision)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(bom,indent=2)+"\n",encoding="utf-8")
    write_xml_sbom(bom,args.xml_output)


if __name__=="__main__":
    main()
