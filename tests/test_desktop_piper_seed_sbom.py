"""Private CPython seed BOM identifies only actual bundled files."""
import hashlib
import json
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest
import zipfile
from unittest.mock import patch
from xml.etree import ElementTree as ET

from tools.desktop_piper_seed_sbom import build_seed_sbom, verify_seed_sbom_pair
from tools.generate_sbom import CYCLONEDX_NAMESPACE, write_xml_sbom


class DesktopPiperSeedSbomTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.seed = self.root / "seed"
        stdlib = self.seed / "lib/python3.14"
        bundle = stdlib / "ensurepip/_bundled"
        bundle.mkdir(parents=True)
        (self.seed / "bin").mkdir()
        binary = self.seed / "bin/python"
        binary.write_bytes(b"synthetic executable")
        binary.chmod(0o700)
        (stdlib / "LICENSE.txt").write_text("synthetic license")
        self.wheel = bundle / "pip-25.3-py3-none-any.whl"
        with zipfile.ZipFile(self.wheel, "w") as archive:
            archive.writestr("pip-25.3.dist-info/METADATA", "Metadata-Version: 2.4\nName: pip\nVersion: 25.3\n")
        self.manifest()
        self.artifact = self.root / "fixture.AppImage"
        self.artifact.write_bytes(b"synthetic artifact")

    def manifest(self):
        files = {path.relative_to(self.seed).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                 for path in self.seed.rglob("*") if path.is_file() and path.name != "runtime.json"}
        (self.seed / "runtime.json").write_text(json.dumps({
            "schema": 1, "version": "3.14", "python_version": "3.14.2", "files": files}))

    def test_seed_and_bootstrap_pip_are_bound_to_actual_artifact(self):
        bom = build_seed_sbom(self.seed, self.artifact, "a" * 40)
        components = {component["name"]: component for component in bom["components"]}
        self.assertEqual(set(components), {"fixture.AppImage", "CPython", "pip"})
        self.assertEqual(components["CPython"]["version"], "3.14.2")
        self.assertEqual(components["pip"]["version"], "25.3")
        self.assertEqual(components["pip"]["hashes"][0]["content"], hashlib.sha256(self.wheel.read_bytes()).hexdigest())
        self.assertEqual(components["fixture.AppImage"]["hashes"][0]["content"],
                         hashlib.sha256(self.artifact.read_bytes()).hexdigest())
        self.assertNotIn("piper-tts", json.dumps(bom))
        out = self.root / "bom.xml"
        write_xml_sbom(bom,out)
        self.assertIn("CPython",out.read_text())

    def pair(self, revision="a" * 40):
        bom = build_seed_sbom(self.seed, self.artifact, revision)
        json_path, xml_path = self.root / "seed.json", self.root / "seed.xml"
        json_path.write_text(json.dumps(bom), encoding="utf-8")
        write_xml_sbom(bom, xml_path)
        return json_path, xml_path

    def test_release_pair_accepts_exact_artifact_revision_json_and_xml(self):
        json_path, xml_path = self.pair()
        original = json_path.read_bytes(), xml_path.read_bytes()
        verify_seed_sbom_pair(self.artifact, json_path, xml_path, "a" * 40)
        self.assertEqual(original, (json_path.read_bytes(), xml_path.read_bytes()))
        run = subprocess.run([sys.executable, "-m", "tools.desktop_piper_seed_sbom", "--verify-pair",
                              "--artifact", str(self.artifact), "--revision", "a" * 40,
                              "--output", str(json_path), "--xml-output", str(xml_path)],
                             capture_output=True, timeout=15)
        self.assertEqual(0, run.returncode, run.stderr)
        self.artifact.write_bytes(b"not the tested AppImage")
        run = subprocess.run([sys.executable, "-m", "tools.desktop_piper_seed_sbom", "--verify-pair",
                              "--artifact", str(self.artifact), "--revision", "a" * 40,
                              "--output", str(json_path), "--xml-output", str(xml_path)],
                             capture_output=True, timeout=15)
        self.assertNotEqual(0, run.returncode)

    def test_release_pair_is_independent_of_global_xml_namespace_registration(self):
        with patch.dict(ET._namespace_map):
            # Clean legacy output uses the default CycloneDX namespace. UBL
            # invoice generation and other callers may replace that mapping.
            ET.register_namespace("", CYCLONEDX_NAMESPACE)
            json_path, xml_path = self.pair()
            bom = json.loads(json_path.read_bytes())
            expected = xml_path.read_bytes()
            self.assertTrue(expected.startswith(
                b"<?xml version='1.0' encoding='utf-8'?>\n"
                b'<bom xmlns="http://cyclonedx.org/schema/bom/1.6" '))
            ET.register_namespace("", "urn:oasis:names:specification:ubl:schema:xsd:Invoice-2")
            for prefix in (None, "custom"):
                with self.subTest(prefix=prefix):
                    if prefix:
                        ET.register_namespace(prefix, CYCLONEDX_NAMESPACE)
                    before = dict(ET._namespace_map)
                    write_xml_sbom(bom, xml_path)
                    verify_seed_sbom_pair(self.artifact, json_path, xml_path, "a" * 40)
                    run = subprocess.run([sys.executable, "-m", "tools.desktop_piper_seed_sbom", "--verify-pair",
                                          "--artifact", str(self.artifact), "--revision", "a" * 40,
                                          "--output", str(json_path), "--xml-output", str(xml_path)],
                                         capture_output=True, timeout=15)
                    self.assertEqual(0, run.returncode, run.stderr)
                    self.assertEqual(expected, xml_path.read_bytes())
                    self.assertEqual(before, ET._namespace_map)
                    root = ET.parse(xml_path).getroot()
                    self.assertEqual(f"{{{CYCLONEDX_NAMESPACE}}}bom", root.tag)
                    self.assertTrue(all(node.tag.startswith(f"{{{CYCLONEDX_NAMESPACE}}}") for node in root.iter()))

    def test_release_pair_rejects_wrong_revision_artifact_and_disagreeing_xml(self):
        for case in ("wrong revision", "changed bytes", "different name", "xml revision", "xml hash",
                     "xml seed", "duplicate file component", "duplicate JSON", "malformed JSON"):
            with self.subTest(case=case):
                self.artifact.write_bytes(b"synthetic artifact")
                json_path, xml_path = self.pair()
                artifact, revision = self.artifact, "a" * 40
                if case == "wrong revision":
                    revision = "b" * 40
                elif case == "changed bytes":
                    artifact.write_bytes(b"changed")
                elif case == "different name":
                    artifact = self.root / "other.AppImage"
                    artifact.write_bytes(self.artifact.read_bytes())
                elif case.startswith("xml"):
                    old = {"xml revision": "a" * 40, "xml hash": hashlib.sha256(artifact.read_bytes()).hexdigest(),
                           "xml seed": "CPython"}[case]
                    raw = xml_path.read_text(encoding="utf-8")
                    self.assertIn(old, raw)
                    xml_path.write_text(raw.replace(old, "different"), encoding="utf-8")
                elif case == "duplicate file component":
                    bom = json.loads(json_path.read_bytes())
                    bom["components"].append(bom["components"][0])
                    json_path.write_text(json.dumps(bom), encoding="utf-8")
                    write_xml_sbom(bom, xml_path)
                elif case == "duplicate JSON":
                    raw = json_path.read_text(encoding="utf-8")
                    json_path.write_text(raw.replace('"bomFormat":', '"bomFormat":"CycloneDX","bomFormat":', 1),
                                         encoding="utf-8")
                else:
                    json_path.write_text("{", encoding="utf-8")
                with self.assertRaises(ValueError):
                    verify_seed_sbom_pair(artifact, json_path, xml_path, revision)

    def test_release_pair_rejects_missing_oversize_or_empty_documents(self):
        for case in ("missing JSON", "missing XML", "empty JSON", "oversized XML", "symlink XML"):
            with self.subTest(case=case):
                json_path, xml_path = self.pair()
                if case == "missing JSON":
                    json_path.unlink()
                elif case == "missing XML":
                    xml_path.unlink()
                elif case == "empty JSON":
                    json_path.write_bytes(b"")
                elif case == "oversized XML":
                    xml_path.write_bytes(b"x" * (2 * 1024 * 1024 + 1))
                else:
                    target = self.root / "symlink-target.xml"
                    xml_path.rename(target)
                    xml_path.symlink_to(target)
                with self.assertRaises(ValueError):
                    verify_seed_sbom_pair(self.artifact, json_path, xml_path, "a" * 40)
                if xml_path.is_symlink():
                    xml_path.unlink()

    def test_modified_seed_fails_closed(self):
        self.wheel.write_bytes(b"different")
        with self.assertRaises(ValueError):
            build_seed_sbom(self.seed,self.artifact,"a"*40)

    def test_unrecorded_file_and_wrong_revision_are_rejected(self):
        with self.assertRaises(ValueError):
            build_seed_sbom(self.seed,self.artifact,"abc")
        (self.seed/"unknown").write_text("not recorded")
        with self.assertRaises(ValueError):
            build_seed_sbom(self.seed,self.artifact,"a"*40)

    def test_bootstrap_version_must_match_wheel_name(self):
        with zipfile.ZipFile(self.wheel,"w") as archive:
            archive.writestr("pip-25.3.dist-info/METADATA","Metadata-Version: 2.4\nName: pip\nVersion: 24.0\n")
        self.manifest()
        with self.assertRaises(ValueError):
            build_seed_sbom(self.seed,self.artifact,"a"*40)
