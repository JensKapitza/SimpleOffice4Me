"""Black-box checks for APK Chaquopy wheel inventory extraction."""
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import zipfile

from tools.android_apk_python_sbom import (
    enforce_android_pillow_policy,
    enforce_gradle_package_pins,
    packaged_distributions,
)
from tools.generate_sbom import build_sbom


def make_apk(path: Path, metadata: bytes | None, archive_name="assets/chaquopy/requirements-common.imy"):
    nested = BytesIO()
    with zipfile.ZipFile(nested, "w") as requirements:
        if metadata is not None:
            requirements.writestr("Pillow-11.0.0.dist-info/METADATA", metadata)
    with zipfile.ZipFile(path, "w") as apk:
        apk.writestr(archive_name, nested.getvalue())


class AndroidApkPythonSbomTests(unittest.TestCase):
    def test_apk_inventory_requires_every_gradle_pin_at_the_exact_version(self):
        from types import SimpleNamespace

        with TemporaryDirectory() as tmp:
            gradle = Path(tmp) / "build.gradle"
            gradle.write_text(
                "install 'Pillow==13.0.0'\ninstall 'cffi==2.0.0'\n",
                encoding="utf-8",
            )
            packages = [
                SimpleNamespace(metadata={"Name": "Pillow"}, version="13.0.0"),
                SimpleNamespace(metadata={"Name": "cffi"}, version="2.0.0"),
            ]
            enforce_gradle_package_pins(packages, gradle)
            with self.assertRaisesRegex(ValueError, "missing=cffi"):
                enforce_gradle_package_pins(packages[:1], gradle)
            packages[1] = SimpleNamespace(metadata={"Name": "cffi"}, version="1.17.1")
            with self.assertRaisesRegex(ValueError, "version_mismatch=cffi==2.0.0"):
                enforce_gradle_package_pins(packages, gradle)

    def test_security_gate_rejects_bundled_pillow_11(self):
        with TemporaryDirectory() as tmp:
            apk = Path(tmp) / "app.apk"
            make_apk(apk, b"Metadata-Version: 2.1\nName: Pillow\nVersion: 11.0.0\n")
            with self.assertRaisesRegex(ValueError, "below the 13.1.0 security baseline"):
                enforce_android_pillow_policy(packaged_distributions(apk))

    def test_security_gate_accepts_updated_pillow(self):
        with TemporaryDirectory() as tmp:
            apk = Path(tmp) / "app.apk"
            make_apk(apk, b"Metadata-Version: 2.1\nName: Pillow\nVersion: 13.1.0\n")
            enforce_android_pillow_policy(packaged_distributions(apk))

    def test_security_gate_rejects_previous_release_and_prerelease(self):
        for version in ("13.0.0", "13.1.0rc1"):
            with self.subTest(version=version), TemporaryDirectory() as tmp:
                apk = Path(tmp) / "app.apk"
                make_apk(apk, f"Metadata-Version: 2.1\nName: Pillow\nVersion: {version}\n".encode())
                with self.assertRaisesRegex(ValueError, "below the 13.1.0"):
                    enforce_android_pillow_policy(packaged_distributions(apk))

    def test_security_gate_rejects_missing_pillow(self):
        from types import SimpleNamespace
        package = SimpleNamespace(metadata={"Name": "Flask"}, version="3.1.3")
        with self.assertRaisesRegex(ValueError, "missing Pillow metadata"):
            enforce_android_pillow_policy([package])

    def test_security_gate_rejects_old_pillow_even_with_new_chaquopy(self):
        from types import SimpleNamespace
        package = SimpleNamespace(metadata={"Name": "Pillow"}, version="11.0.0")
        with self.assertRaisesRegex(ValueError, "below the 13.1.0"):
            enforce_android_pillow_policy([package])

    def test_extracts_actual_bundled_version(self):
        with TemporaryDirectory() as tmp:
            apk = Path(tmp) / "app.apk"
            make_apk(apk, b"Metadata-Version: 2.1\nName: Pillow\nVersion: 11.0.0\nRequires-Dist: typing-extensions\n")
            packages = packaged_distributions(apk)
        self.assertEqual([("Pillow", "11.0.0")], [(p.metadata["Name"], p.version) for p in packages])
        self.assertEqual(["typing-extensions"], packages[0].requires)

    def test_sbom_uses_only_distributions_extracted_from_the_apk(self):
        with TemporaryDirectory() as tmp:
            apk = Path(tmp) / "app.apk"
            make_apk(apk, b"Metadata-Version: 2.1\nName: Pillow\nVersion: 11.0.0\n")
            document = build_sbom(packaged_distributions(apk))
        self.assertEqual(["pkg:pypi/pillow@11.0.0"], [item["purl"] for item in document["components"]])

    def test_sbom_fails_when_bundled_wheel_dependency_is_missing(self):
        with TemporaryDirectory() as tmp:
            apk = Path(tmp) / "app.apk"
            make_apk(apk, b"Metadata-Version: 2.1\nName: Pillow\nVersion: 11.0.0\nRequires-Dist: missing-wheel\n")
            with self.assertRaisesRegex(ValueError, "unresolved installed Python dependency: missing-wheel"):
                build_sbom(packaged_distributions(apk))

    def test_missing_wheel_metadata_is_not_claimed_complete(self):
        with TemporaryDirectory() as tmp:
            apk = Path(tmp) / "app.apk"
            make_apk(apk, None)
            with self.assertRaisesRegex(ValueError, "no dist-info"):
                packaged_distributions(apk)

    def test_empty_abi_archive_is_allowed_when_common_archive_has_metadata(self):
        with TemporaryDirectory() as tmp:
            apk = Path(tmp) / "app.apk"
            nested = BytesIO()
            with zipfile.ZipFile(nested, "w") as requirements:
                requirements.writestr("Pillow-12.2.0.dist-info/METADATA",
                                      "Metadata-Version: 2.1\nName: Pillow\nVersion: 12.2.0\n")
            empty = BytesIO()
            with zipfile.ZipFile(empty, "w") as requirements:
                requirements.writestr("package/__init__.py", "")
            with zipfile.ZipFile(apk, "w") as output:
                output.writestr("assets/chaquopy/requirements-common.imy", nested.getvalue())
                output.writestr("assets/chaquopy/requirements-arm64-v8a.imy", empty.getvalue())
            packages = packaged_distributions(apk)
        self.assertEqual([("Pillow", "12.2.0")], [(p.metadata["Name"], p.version) for p in packages])

    def test_no_chaquopy_requirements_archive_fails(self):
        with TemporaryDirectory() as tmp:
            apk = Path(tmp) / "app.apk"
            with zipfile.ZipFile(apk, "w") as archive:
                archive.writestr("assets/example.txt", "example")
            with self.assertRaisesRegex(ValueError, "no Chaquopy"):
                packaged_distributions(apk)


if __name__ == "__main__":
    unittest.main()
