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


if __name__ == "__main__":
    unittest.main()
