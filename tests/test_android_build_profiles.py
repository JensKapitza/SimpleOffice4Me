"""Regression tests for supported Android ABI profiles and security gates."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/android-apk-build.yml"
GRADLE = ROOT / "android/apk/app/build.gradle"
ROOT_GRADLE = ROOT / "android/apk/build.gradle"


class AndroidBuildProfilesTests(unittest.TestCase):
    def test_arm32_is_unavailable_without_a_verified_pillow_wheel(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        gradle = GRADLE.read_text(encoding="utf-8")
        self.assertNotIn("abi: armeabi-v7a", workflow)
        self.assertNotIn("ARM32", workflow)
        self.assertNotIn("'armeabi-v7a': '3.11'", gradle)
        self.assertIn("Unsupported Android ABI", gradle)

    def test_gradle_rejects_wrong_python_abi_combinations(self):
        gradle = GRADLE.read_text(encoding="utf-8")
        self.assertIn("'arm64-v8a': '3.14'", gradle)
        self.assertIn("pythonRuntimeVersion != expectedPythonVersion", gradle)
        self.assertIn("cffi-2.0.0-*.whl", gradle)
        self.assertIn("pillow-13.0.0-*.whl", gradle)
        self.assertIn("cryptography-50.0.2-*.whl", gradle)
        self.assertIn("argon2_cffi_bindings-21.2.0-*.whl", gradle)
        self.assertIn("localArgon2BindingsWheel.absolutePath", gradle)
        self.assertIn("Match counts: cffi=", gradle)
        self.assertIn("reportlab-4.2.5-py3-none-any.whl", gradle)
        self.assertIn("localReportlabWheel.absolutePath", gradle)

    def test_apk_job_consumes_hash_verified_native_wheel_artifacts(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("android-cp314-arm64-Pillow-wheel", workflow)
        self.assertIn("android-cp314-arm64-cryptography-wheel", workflow)
        self.assertIn("android-cp314-arm64-argon2-cffi-bindings-wheel", workflow)
        self.assertIn("android-cp314-arm64-cffi-wheel", workflow)
        self.assertIn("sha256sum --check Pillow-SHA256SUMS cryptography-SHA256SUMS cffi-SHA256SUMS argon2-cffi-bindings-SHA256SUMS", workflow)
        self.assertIn("--wheel-dir android/apk/app/wheelhouse", workflow)
        self.assertIn("--gradle android/apk/app/build.gradle", workflow)

    def test_android_gradle_sbom_resolves_runtime_graph_and_license_metadata(self):
        root_gradle = ROOT_GRADLE.read_text(encoding="utf-8")
        gradle = GRADLE.read_text(encoding="utf-8")
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("org.cyclonedx.bom' version '3.5.1' apply false", root_gradle)
        self.assertIn("id 'org.cyclonedx.bom'", gradle)
        self.assertIn("projectType = org.cyclonedx.model.Component.Type.APPLICATION", gradle)
        self.assertIn("componentVersion = appVersionName", gradle)
        self.assertIn("includeConfigs = ['debugRuntimeClasspath']", gradle)
        self.assertIn("includeMetadataResolution = true", gradle)
        self.assertIn(":app:cyclonedxDirectBom", workflow)
        self.assertIn("gradle-runtime.cdx.json", workflow)
        self.assertIn("gradle-runtime.cdx.xml", workflow)

    def test_ubuntu_26_android_job_uses_the_same_verified_wheel_artifacts(self):
        workflow = (ROOT / ".github/workflows/ubuntu-26-compat.yml").read_text(encoding="utf-8")
        self.assertIn("android-native-wheels:", workflow)
        self.assertIn("needs: [android-native-wheels, android-ssh-wheels]", workflow)
        self.assertIn("SIMPLEOFFICE_ANDROID_WHEEL_DIR:", workflow)
        self.assertIn("android-cp314-arm64-Pillow-wheel", workflow)
        self.assertIn("android-cp314-arm64-cryptography-wheel", workflow)
        self.assertIn("android-cp314-arm64-argon2-cffi-bindings-wheel", workflow)
        self.assertIn("android-cp314-arm64-cffi-wheel", workflow)
        self.assertIn("sha256sum --check Pillow-SHA256SUMS cryptography-SHA256SUMS cffi-SHA256SUMS argon2-cffi-bindings-SHA256SUMS", workflow)
        self.assertIn("--wheel-dir android/apk/app/wheelhouse", workflow)

    def test_android_builds_verify_the_same_exact_ssh_wheels(self):
        for filename, job, expected in (
            ("android-apk-build.yml", "apk", {"native-wheels", "android-ssh-wheels"}),
            ("android-apk-release.yml", "release", {"native-wheels", "android-ssh-wheels", "piper-onnx-dependency"}),
            ("ubuntu-26-compat.yml", "android-arm64", {"android-native-wheels", "android-ssh-wheels"}),
        ):
            with self.subTest(workflow=filename):
                workflow = (ROOT / ".github/workflows" / filename).read_text(encoding="utf-8")
                block = re.search(rf"(?m)^  {job}:\n((?:^ {{4,}}[^\n]*\n|^\n)*)", workflow)
                self.assertIsNotNone(block)
                needs = re.findall(r"(?m)^    needs: \[([^\n]*)\]$", block.group(1))
                self.assertEqual(len(needs), 1)
                self.assertCountEqual([value.strip() for value in needs[0].split(",")], expected)
                self.assertIn("uses: ./.github/workflows/android-ssh-wheel-probe.yml", workflow)
                for package in ("bcrypt", "pynacl"):
                    self.assertIn(f"name: android-ssh-arm64-{package}", workflow)
                self.assertIn("sha256sum --strict --check bcrypt-SHA256SUMS pynacl-SHA256SUMS", workflow)
                self.assertIn("bash tools/stage_android_ssh_pure_wheels.sh android/apk/app/wheelhouse", workflow)
        gradle = GRADLE.read_text(encoding="utf-8")
        for spec in ("bcrypt==5.1.0", "PyNaCl==1.6.2", "paramiko==5.1.0", "invoke==3.0.3"):
            self.assertIn(f"install '{spec}'", gradle)

    def test_optional_hand_install_carries_its_license_without_storage_permissions(self):
        gradle = GRADLE.read_text(encoding="utf-8")
        workflow = WORKFLOW.read_text(encoding="utf-8")
        manifest = (GRADLE.parent / "src/main/AndroidManifest.xml").read_text(encoding="utf-8")
        runtime = (GRADLE.parent / "src/main/python/android_runtime.py").read_text(encoding="utf-8")
        self.assertIn("include 'licenses/MEDIAPIPE-APACHE-2.0.txt'", gradle)
        self.assertIn("- 'licenses/MEDIAPIPE-APACHE-2.0.txt'", workflow)
        self.assertIn('unzip -p "$APK" "assets/simpleoffice/$HAND_LICENSE" | cmp - "$HAND_LICENSE"', workflow)
        self.assertIn('str(runtime_root / "database" / "documents")', runtime)
        self.assertIn("android.permission.CAMERA", manifest)
        for permission in ("MANAGE_EXTERNAL_STORAGE", "READ_EXTERNAL_STORAGE", "WRITE_EXTERNAL_STORAGE"):
            self.assertNotIn("android.permission." + permission, manifest)

    def test_security_gate_precedes_artifact_upload(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        sbom_upload = workflow.index("- name: Upload APK-bundled Python SBOM")
        gate = workflow.index("- name: Enforce Android Pillow security baseline")
        apk_upload = workflow.index("- name: Upload installable APK")
        self.assertLess(sbom_upload, gate)
        self.assertLess(gate, apk_upload)

if __name__ == "__main__":
    unittest.main()
