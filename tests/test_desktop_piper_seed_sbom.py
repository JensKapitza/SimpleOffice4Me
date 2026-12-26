"""Private CPython seed BOM identifies only actual bundled files."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

from tools.desktop_piper_seed_sbom import build_seed_sbom
from tools.generate_sbom import write_xml_sbom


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
