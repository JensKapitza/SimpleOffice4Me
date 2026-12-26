"""Check reliable setup and repair steps in the Android wheel workflow."""

from __future__ import annotations

from pathlib import Path
import unittest


class AndroidNativeWheelsWorkflowTests(unittest.TestCase):
    def test_patchelf_is_installed_before_the_cross_build(self) -> None:
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/android-native-wheels.yml").read_text(
            encoding="utf-8",
        )
        install_step = workflow.split(
            "- name: Install patchelf for cryptography wheel repair", 1,
        )[1].split("- name:", 1)[0]
        build_step = workflow.index("- name: Attempt Android ARM64 wheel build")
        link_step = workflow.split(
            "- name: Link cryptography extension to Android libpython", 1,
        )[1].split("- name:", 1)[0]

        self.assertIn("if: matrix.package == 'cryptography'", install_step)
        self.assertIn("timeout-minutes: 20", install_step)
        self.assertIn("Acquire::Retries=3", install_step)
        self.assertLess(workflow.index("Install patchelf for cryptography wheel repair"), build_step)
        self.assertIn("command -v patchelf", link_step)
        self.assertNotIn("apt-get", link_step)

    def test_android_target_reaches_maturin_and_is_verified(self) -> None:
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/android-native-wheels.yml").read_text(
            encoding="utf-8",
        )
        crypto = workflow.split('if [[ "$PACKAGE_NAME" == cryptography ]]; then', 1)[1].split("            fi", 1)[0]
        link = workflow.split("- name: Link cryptography extension to Android libpython", 1)[1].split("- name:", 1)[0]
        self.assertIn("CIBW_CONFIG_SETTINGS_ANDROID", crypto)
        self.assertIn("sys.executable", crypto)
        self.assertIn('--target aarch64-linux-android --interpreter $maturin_host_python', crypto)
        self.assertIn('platform.system() == "Linux"', crypto)
        self.assertIn('readelf -h "$extension"', link)
        self.assertIn("AArch64", link)
        self.assertLess(link.index("readelf -h"), link.index("patchelf --add-needed"))

    def test_native_host_import_is_hash_locked_and_scoped(self) -> None:
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/android-native-wheels.yml").read_text(encoding="utf-8")
        install = workflow.split("- name: Install checked host build helpers for cryptography", 1)[1].split("- name:", 1)[0]
        self.assertIn("if: matrix.package == 'cryptography'", install)
        self.assertIn("--require-hashes --only-binary=:all:", install)
        self.assertIn("from cffi import FFI; FFI()", install)
        lock = (root / "requirements-ci-android-cryptography-host.txt").read_text(encoding="utf-8")
        requirements = [line for line in lock.splitlines() if not line.startswith("#")]
        self.assertEqual(len(requirements), 2)
        for name, line in zip(("cffi", "pycparser"), requirements, strict=True):
            self.assertRegex(line, rf"^{name}==[0-9.]+ --hash=sha256:[0-9a-f]{{64}}$")

    def test_soname_normalization_preserves_standard_wheel_repair(self) -> None:
        root = Path(__file__).resolve().parents[1]
        helper = (root / "tools/repair_android_cryptography_wheel.sh").read_text(encoding="utf-8")
        workflow = (root / ".github/workflows/android-native-wheels.yml").read_text(encoding="utf-8")
        self.assertIn("CIBW_REPAIR_WHEEL_COMMAND_ANDROID", workflow)
        self.assertIn("patchelf --replace-needed libpython3.so libpython3.14.so", helper)
        self.assertIn('auditwheel repair --ldpaths "$ldpaths"', helper)
        self.assertLess(helper.index("patchelf --replace-needed"), helper.index("auditwheel repair --ldpaths"))
        self.assertNotIn("--exclude", helper)


if __name__ == "__main__":
    unittest.main()
