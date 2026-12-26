"""Synthetic source evidence tests. No signing keys, emulator, or real voice files."""
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile

from tools.android_piper_release_sources import (
    APK_MEMBERS, BUNDLE, NOTICES, RECEIPT, RECIPES, UPSTREAM_REQUIRED, evidence,
)


class PiperSourceReceiptTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.checkout = self.root / "checkout"
        self.checkout.mkdir()
        self.apk = self.root / "SimpleOffice4Me-Android-arm64-RELEASE-20261225-1.apk"
        self.bundle = self.root / BUNDLE
        self.commit = "a" * 40
        self.apk_members = {name: ("synthetic " + name).encode() for name in APK_MEMBERS}
        self.tar_members = {}
        for name in RECIPES:
            recipe = self.checkout / name
            recipe.parent.mkdir(parents=True, exist_ok=True)
            data = ("recipe " + name).encode()
            recipe.write_bytes(data)
            self.tar_members["python-app/" + name] = data
        for name in NOTICES:
            self.tar_members["python-app/licenses/" + name] = self.apk_members["assets/android-piper/licenses/" + name]
        self.tar_members["python-app/upstream/piper1-gpl/COPYING"] = self.tar_members["python-app/licenses/Piper-COPYING"]
        self.tar_members["python-app/upstream/espeak-ng/COPYING"] = self.tar_members["python-app/licenses/eSpeak-NG-COPYING"]
        for name in UPSTREAM_REQUIRED:
            self.tar_members[name] = b"synthetic upstream source"
        self.write_apk()
        self.write_bundle()
        def git(*args):
            return subprocess.run(["git", "-C", str(self.checkout), *args], check=True,
                                  capture_output=True, text=True, timeout=10).stdout.strip()
        git("init", "--quiet")
        git("add", ".")
        git("-c", "user.name=Test fixture", "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "synthetic recipe")
        self.commit = git("rev-parse", "HEAD")

    def write_apk(self):
        with zipfile.ZipFile(self.apk, "w") as archive:
            for name, data in self.apk_members.items():
                archive.writestr(name, data)

    def write_bundle(self, extra=None):
        with tarfile.open(self.bundle, "w:gz") as archive:
            for name, data in self.tar_members.items():
                entry = tarfile.TarInfo(name)
                entry.size = len(data)
                archive.addfile(entry, io.BytesIO(data))
            if extra is not None:
                archive.addfile(extra)

    def run_cli(self, mode):
        return subprocess.run([sys.executable, "-m", "tools.android_piper_release_sources",
                               mode, str(self.apk), str(self.root),
                               "--trusted-checkout", str(self.checkout), "--commit", self.commit],
                              capture_output=True, text=True, timeout=10)

    def test_receipt_binds_apk_archive_native_members_and_trusted_recipes(self):
        stage = self.run_cli("stage")
        self.assertEqual(0, stage.returncode, stage.stderr)
        receipt = self.root / RECEIPT
        value = json.loads(receipt.read_text())
        self.assertEqual(self.commit, value["commit"])
        self.assertEqual(self.apk.name, value["apk"])
        self.assertEqual(BUNDLE, value["source"])
        self.assertEqual(set(APK_MEMBERS), set(value["piper_members"]))
        self.assertEqual(0, self.run_cli("verify").returncode)
        self.assertNotEqual(0, self.run_cli("stage").returncode)
        self.assertEqual(value, json.loads(receipt.read_text()))

    @unittest.skipUnless(shutil.which("tar") and shutil.which("gzip") and sys.platform.startswith("linux"),
                         "GNU tar/gzip used by the Linux Android build")
    def test_builder_tar_layout_and_relative_source_link_without_extraction(self):
        tree = self.root / "source-tree"
        for name, data in self.tar_members.items():
            path = tree / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        link = tree / "python-app/upstream/espeak-ng/cmake-link"
        link.symlink_to("CMakeLists.txt")
        tar = subprocess.run(
            ["tar", "--exclude=.git", "--sort=name", "--mtime=@0", "--owner=0", "--group=0",
             "--numeric-owner", "-C", str(tree), "-cf", "-", "python-app"],
            check=True, capture_output=True, timeout=10,
        )
        with self.bundle.open("wb") as target:
            # Match the builder's reproducible gzip command.
            subprocess.run(["gzip", "-n"], input=tar.stdout, stdout=target, check=True, timeout=10)
        before = sorted(path.relative_to(self.root).as_posix() for path in self.root.rglob("*"))
        result = evidence(self.apk, self.bundle, self.checkout, self.commit)
        self.assertEqual(self.commit, result["commit"])
        self.assertEqual(before, sorted(path.relative_to(self.root).as_posix() for path in self.root.rglob("*")))

    def test_wrong_trusted_checkout_revision_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "not the expected build commit"):
            evidence(self.apk, self.bundle, self.checkout, "b" * 40)

    def test_unrelated_changed_apk_or_source_cannot_match_existing_receipt(self):
        self.assertEqual(0, self.run_cli("stage").returncode)
        original = self.apk.read_bytes()
        self.apk_members["lib/arm64-v8a/libsimpleoffice_piper.so"] = b"changed synthetic library"
        self.write_apk()
        self.assertNotEqual(0, self.run_cli("verify").returncode)
        self.apk.write_bytes(original)
        self.tar_members[UPSTREAM_REQUIRED[0]] = b"changed source bytes"
        self.write_bundle()
        self.assertNotEqual(0, self.run_cli("verify").returncode)

    def test_recipe_notice_and_required_source_must_match(self):
        for name in ("python-app/" + RECIPES[0], "python-app/licenses/Piper-COPYING"):
            with self.subTest(name=name):
                original = self.tar_members[name]
                self.tar_members[name] = b"incorrect synthetic content"
                self.write_bundle()
                with self.assertRaisesRegex(ValueError, "differs"):
                    evidence(self.apk, self.bundle, self.checkout, self.commit)
                self.tar_members[name] = original
        del self.tar_members[UPSTREAM_REQUIRED[0]]
        self.write_bundle()
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            evidence(self.apk, self.bundle, self.checkout, self.commit)

    def test_duplicate_and_unsafe_source_archive_members_are_rejected(self):
        for name in (UPSTREAM_REQUIRED[0], "../unexpected", "python-app/../outside"):
            with self.subTest(name=name):
                self.write_bundle(extra=tarfile.TarInfo(name))
                with self.assertRaisesRegex(ValueError, "Unsafe or duplicate"):
                    evidence(self.apk, self.bundle, self.checkout, self.commit)
        link = tarfile.TarInfo("python-app/link")
        link.type = tarfile.SYMTYPE
        link.linkname = "../../outside"
        self.write_bundle(extra=link)
        with self.assertRaisesRegex(ValueError, "Unsafe Piper source link"):
            evidence(self.apk, self.bundle, self.checkout, self.commit)


if __name__ == "__main__":
    unittest.main()
