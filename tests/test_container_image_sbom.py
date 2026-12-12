"""Tests for complete container image SBOM composition checks."""

import re
import unittest
from pathlib import Path

from tools.check_container_image_sbom import validate_combined_sbom


def _sbom(*purls: str) -> dict:
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "components": [{"purl": purl} for purl in purls],
    }


class ContainerImageSbomTests(unittest.TestCase):
    def test_accepts_image_inventory_with_python_and_debian_components(self):
        python_sbom = _sbom("pkg:pypi/flask@3.1.0", "pkg:pypi/simpleoffice4me@3.0.0")
        image_sbom = _sbom(
            "pkg:pypi/flask@3.1.0", "pkg:pypi/simpleoffice4me@3.0.0",
            "pkg:deb/debian/libc6@2.36-9",
        )
        image_sbom["components"].append({"name": "unidentified image artifact"})
        validate_combined_sbom(python_sbom, image_sbom)

    def test_rejects_omitted_python_component(self):
        with self.assertRaisesRegex(ValueError, "omits Python components"):
            validate_combined_sbom(_sbom("pkg:pypi/flask@3.1.0"), _sbom("pkg:deb/debian/libc6@2.36"))

    def test_rejects_python_inventory_component_without_purl(self):
        python_sbom = _sbom()
        python_sbom["components"].append({"name": "missing purl"})
        image_sbom = _sbom("pkg:pypi/flask@3.1.0", "pkg:deb/debian/libc6@2.36")
        with self.assertRaisesRegex(ValueError, "without a package URL"):
            validate_combined_sbom(python_sbom, image_sbom)

    def test_rejects_missing_os_inventory(self):
        with self.assertRaisesRegex(ValueError, "no Debian OS packages"):
            validate_combined_sbom(_sbom("pkg:pypi/flask@3.1.0"), _sbom("pkg:pypi/flask@3.1.0"))

    def test_rejects_missing_python_inventory(self):
        with self.assertRaisesRegex(ValueError, "no Python packages"):
            validate_combined_sbom(_sbom(), _sbom("pkg:deb/debian/libc6@2.36"))

    def test_requires_the_exact_debian_package_when_requested(self):
        python_sbom = _sbom("pkg:pypi/flask@3.1.0")
        for candidate in ("pkg:deb/debian/libzstd1@1.5.4", "pkg:pypi/zstd@1.5.4",
                          "pkg:deb/debian/zstd-tools@1.5.4", "pkg:deb/debian/zstd",
                          "pkg:deb/debian/zstd@?arch=amd64"):
            with self.subTest(candidate=candidate):
                image_sbom = _sbom("pkg:pypi/flask@3.1.0", "pkg:deb/debian/libc6@2.36", candidate)
                validate_combined_sbom(python_sbom, image_sbom)
                with self.assertRaisesRegex(ValueError, "omits required Debian package: zstd"):
                    validate_combined_sbom(python_sbom, image_sbom, required_debian_packages=("zstd",))
        for arch in ("amd64", "arm64"):
            with self.subTest(arch=arch):
                validate_combined_sbom(
                    python_sbom, _sbom("pkg:pypi/flask@3.1.0", f"pkg:deb/debian/zstd@1.5.4%2Bdfsg2-5?arch={arch}"),
                    required_debian_packages=("zstd",),
                )

    def test_rejects_wrong_cyclonedx_version(self):
        invalid = _sbom("pkg:pypi/flask@3.1.0")
        invalid["specVersion"] = "1.5"
        with self.assertRaisesRegex(ValueError, "CycloneDX 1.6"):
            validate_combined_sbom(invalid, _sbom("pkg:pypi/flask@3.1.0", "pkg:deb/debian/libc6@2.36"))


class ContainerPublicationGateTests(unittest.TestCase):
    def test_publish_waits_for_the_validated_architecture_matrix(self):
        workflow = Path(__file__).resolve().parents[1] / ".github/workflows/docker-build.yml"
        jobs = workflow.read_text(encoding="utf-8").split("\njobs:\n", 1)[1]
        artifact = re.search(r"(?m)^  artifact:\n((?: {4}[^\n]*\n|\n)*)", jobs)
        publish = re.search(r"(?m)^  publish:\n((?: {4}[^\n]*\n|\n)*)", jobs)
        self.assertIsNotNone(artifact)
        self.assertIsNotNone(publish)
        self.assertRegex(publish[1], r"(?m)^    needs: artifact$")
        self.assertNotRegex(publish[1], r"\b(?:always|failure|cancelled)\s*\(")
        self.assertNotIn("continue-on-error:", artifact[1])
        for arch in ("amd64", "arm64"):
            self.assertIn(f"platform: linux/{arch}", artifact[1])
        self.assertIn("tools/check_container_phasepack_zstd.py", artifact[1])
        self.assertIn("tools/check_container_image_sbom.py", artifact[1])


if __name__ == "__main__":
    unittest.main()
