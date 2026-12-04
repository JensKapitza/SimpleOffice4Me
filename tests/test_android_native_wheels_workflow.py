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


if __name__ == "__main__":
    unittest.main()
