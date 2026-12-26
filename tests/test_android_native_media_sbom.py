"""Synthetic APK/media companion tests for the scoped native SBOM."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from tools import android_native_media_sbom as sbom


class NativeMediaSbomTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.checkout = self.root / "checkout"
        # Small independent recipe fixtures; the real checkout is checked
        # at build and collection time, never an adjacent developer directory.
        recipes = {
            sbom.FF_RECIPE: "version=9.1\n",
            sbom.OCR_CMAKE: (
                "pinned_source(ocr_core tesseract-ocr tesseract 5.5.5 4292f6890aa86ef64eba32090358f40f69dd6d28)\n"
                "pinned_source(ocr_lept DanBloomberg leptonica 1.87.0 13275a278eb55b5746e33f95fbf5a2c8f604b3ab)\n"
                "pinned_source(ocr_cpu google cpu_features v0.11.0 81d13c49649f0714dd41fb56bb246398b6584085)\n"),
            sbom.PIPER_RECIPE: (
                "checkout piper OHF-Voice/piper1-gpl 639388b6317fc4731e91d53da42aea68fd4166ff # v1.8.0\n"
                "checkout espeak espeak-ng/espeak-ng 212928b394a96e8fd2096616bfd54e17845c48f6\n"
                "ort_source=f2c39fe2f838cf35ce7da92824f5a5e3ee6e88a7 # v1.30.0\n"),
            sbom.ORT_RECIPE: "ort_version=1.30.0\nort_sha=e7fb945e402205f6db858d65bb78d2bdb0812317b383976c9e3bceb4862c73f1\n",
            sbom.MODEL_RECIPE: 'COMMIT = "65727574dfcd264acbb0c3e07860e4e9e9b22185" # Signed 4.1.0 tag\n',
        }
        for recipe, content in recipes.items():
            target = self.checkout / recipe
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
        self.apk = self.root / "synthetic.apk"
        self.entries = {path: ("synthetic " + path).encode() for path in (*sbom.MEMBERS, *sbom.NOTICES)}
        self.write_apk()
        for name in sbom.SOURCE_NAMES:
            (self.root / name).write_bytes(("synthetic " + name).encode())

    def write_apk(self):
        with zipfile.ZipFile(self.apk, "w") as archive:
            for path, content in self.entries.items():
                archive.writestr(path, content)

    def build(self):
        return sbom.build(self.apk, self.root, self.checkout, "a" * 40)

    def test_scoped_component_and_file_relationships(self):
        document = self.build()
        self.assertEqual("incomplete", document["compositions"][0]["aggregate"])
        by_name = {c["name"]: c for c in document["components"]}
        for name, *_ in sbom.PINS:
            self.assertIn(name, by_name)
        for path, value in self.entries.items():
            self.assertEqual(hashlib.sha256(value).hexdigest(),
                             by_name[path]["hashes"][0]["content"])
        self.assertNotIn("sha256", by_name["Tesseract"])
        self.assertEqual(document, self.build())
        deps = {d["ref"]: d["dependsOn"] for d in document["dependencies"]}
        self.assertEqual({"native:tesseract", "native:leptonica", "native:cpu_features"},
                         set(deps["apk:lib/arm64-v8a/libsimpleoffice_ocr.so"]))

    def test_changed_apk_and_companion_change_bom(self):
        first = self.build()
        self.entries[sbom.ABI + "libonnxruntime.so"] += b"modified"
        self.write_apk()
        second = self.build()
        self.assertNotEqual(first, second)
        (self.root / sbom.SOURCE_NAMES[0]).write_bytes(b"modified source")
        self.assertNotEqual(second, self.build())

    def test_missing_notice_and_stale_recipe_fail(self):
        del self.entries[sbom.NOTICES[0]]
        self.write_apk()
        with self.assertRaises(KeyError):
            self.build()
        self.entries[sbom.NOTICES[0]] = b"fixture"
        self.write_apk()
        p = self.checkout / sbom.FF_RECIPE
        p.write_text(p.read_text().replace("version=9.1", "version=9.2"))
        with self.assertRaises(ValueError):
            self.build()

    def test_verify_rejects_mutation_and_exclusive_stage(self):
        args = ["cli", "stage", str(self.apk), str(self.root), "--trusted-checkout", str(self.checkout), "--commit", "a" * 40]
        with patch("sys.argv", args):
            sbom.main()
        with patch("sys.argv", args), self.assertRaises(SystemExit):
            sbom.main()
        args[1] = "verify"
        with patch("sys.argv", args):
            sbom.main()
        result = self.root / sbom.NAME
        data = json.loads(result.read_text())
        data["metadata"]["component"]["name"] = "different"
        result.write_text(json.dumps(data))
        with patch("sys.argv", args), self.assertRaises(SystemExit):
            sbom.main()


if __name__ == "__main__":
    unittest.main()
