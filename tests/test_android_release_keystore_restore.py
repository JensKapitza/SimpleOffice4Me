"""Run the release keystore shell steps with synthetic bytes, not real secrets."""
import base64
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

WORKFLOW = Path(".github/workflows/android-apk-release.yml").read_text(encoding="utf-8")


def step(name):
    return WORKFLOW.split(f"- name: {name}\n", 1)[1].split("\n      - ", 1)[0]


def run_script(name):
    return textwrap.dedent(step(name).split("        run: |\n", 1)[1])


def shell(script, **env):
    return subprocess.run(
        ["bash", "-c", script], env={**os.environ, **env},
        capture_output=True, check=False, timeout=10,
    )


class ReleaseKeystoreWiringTests(unittest.TestCase):
    def test_build_and_always_cleanup_use_generated_directory(self):
        output = "$" + "{{ steps.release_keystore.outputs.directory }}"
        self.assertIn("id: release_keystore", step("Restore release keystore from secrets"))
        self.assertIn(
            f"SIMPLEOFFICE_RELEASE_KEYSTORE: {output}/release.jks",
            step("Build signed release APK"),
        )
        cleanup = step("Scrub release keystore from the runner")
        self.assertIn("if: always()", cleanup)
        self.assertIn(f"KEYSTORE_DIR: {output}", cleanup)


@unittest.skipUnless(
    sys.platform.startswith("linux") and all(shutil.which(x) for x in ("bash", "base64", "mktemp")),
    "requires the Linux shell utilities used by the signing job",
)
class ReleaseKeystoreShellTests(unittest.TestCase):
    def test_existing_path_is_untouched_and_generated_key_is_private(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            existing = root / "android-release"
            existing.mkdir()
            sentinel = root / "sentinel"
            sentinel.write_bytes(b"unchanged")
            (existing / "release.jks").symlink_to(sentinel)
            output = root / "output"
            output.touch()
            result = shell(
                run_script("Restore release keystore from secrets"),
                RUNNER_TEMP=temp, GITHUB_OUTPUT=str(output),
                ANDROID_RELEASE_KEYSTORE_BASE64=base64.b64encode(b"synthetic-key").decode(),
            )
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual(b"unchanged", sentinel.read_bytes())
            keydir = Path(output.read_text().strip().removeprefix("directory="))
            self.assertEqual(root, keydir.parent)
            self.assertEqual(0o700, keydir.stat().st_mode & 0o777)
            self.assertEqual(0o600, (keydir / "release.jks").stat().st_mode & 0o777)
            self.assertEqual(b"synthetic-key", (keydir / "release.jks").read_bytes())
            cleanup = shell(run_script("Scrub release keystore from the runner"), KEYSTORE_DIR=str(keydir))
            self.assertEqual(0, cleanup.returncode, cleanup.stderr)
            self.assertFalse(keydir.exists())
            self.assertEqual(b"unchanged", sentinel.read_bytes())

    def test_failed_restore_leaves_no_key_directory_or_output(self):
        for value in ("", "invalid!"):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                output = root / "output"
                output.touch()
                result = shell(
                    run_script("Restore release keystore from secrets"),
                    RUNNER_TEMP=temp, GITHUB_OUTPUT=str(output),
                    ANDROID_RELEASE_KEYSTORE_BASE64=value,
                )
                self.assertNotEqual(0, result.returncode)
                self.assertEqual("", output.read_text())
                self.assertEqual([output], list(root.iterdir()))
                cleanup = shell(run_script("Scrub release keystore from the runner"), KEYSTORE_DIR="")
                self.assertEqual(0, cleanup.returncode, cleanup.stderr)
                self.assertEqual([output], list(root.iterdir()))


if __name__ == "__main__":
    unittest.main()
