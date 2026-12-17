"""Offline publication-path fixtures; does not dispatch workflows or use a signing key."""

import hashlib
import os
from pathlib import Path
import subprocess
import shutil
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from tools.verify_project_release_apk import PACKAGE, SIGNED_ARTIFACT, check_release_apk


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github/workflows/project-release.yml").read_text(encoding="utf-8")
SIGNER = "4a" * 32
GOOD_APK = "SimpleOffice4Me-Android-arm64-RELEASE-20261205-42.apk"
GOOD_PROOF = f"""Verified using v1 scheme (JAR signing): true
Verified using v2 scheme (APK Signature Scheme v2): true
Number of signers: 1
Signer #1 certificate SHA-256 digest: {SIGNER}
"""
APK_BADGING = (f"package: name='{PACKAGE}' versionCode='42' versionName='20261205-42'\n"
               "native-code: 'arm64-v8a'\n")


class AndroidReleasePayloadTests(unittest.TestCase):
    def setUp(self):
        fixture = tempfile.TemporaryDirectory()
        self.addCleanup(fixture.cleanup)
        self.root = Path(fixture.name)
        self.approved = self.root / "run-22" / SIGNED_ARTIFACT
        self.approved.mkdir(parents=True)
        self.apk = self.approved / GOOD_APK
        self.apk.write_bytes(b"synthetic release APK fixture")
        self.checksum = self.apk.with_name(self.apk.name + ".sha256")
        self.checksum.write_text(f"{hashlib.sha256(self.apk.read_bytes()).hexdigest()}  {self.apk.name}\n")

    def verify(self, proof=GOOD_PROOF, badging=APK_BADGING, permissions=""):
        with patch("tools.verify_project_release_apk.run_tool", side_effect=[proof, badging, permissions]):
            return check_release_apk(self.root, "22", "apksigner", "aapt", SIGNER)

    def test_one_standard_apk_and_desktop_assets_can_be_packaged(self):
        (self.root / "desktop.AppImage").touch()
        self.assertEqual(self.apk, self.verify())

    def test_debug_apk_anywhere_in_the_release_is_rejected(self):
        for name in ("debug.apk", "debug.APK"):
            with self.subTest(name=name):
                other = self.root / name
                other.touch()
                with self.assertRaisesRegex(ValueError, "exactly one"):
                    self.verify()
                other.unlink()

    def test_optional_sms_apk_name_is_rejected_even_in_signed_source(self):
        sms = self.apk.with_name(self.apk.stem + "-SMS-IMPORT.apk")
        self.apk.rename(sms)
        with self.assertRaisesRegex(ValueError, "standard signed release variant"):
            self.verify()

    def test_renamed_sms_apk_is_rejected_by_permissions(self):
        with self.assertRaisesRegex(ValueError, "must not request"):
            self.verify(permissions="uses-permission: name='android.permission.READ_SMS'")

    def test_wrong_signer_and_multiple_signers_are_rejected(self):
        bad_proofs = [
            (GOOD_PROOF.replace(SIGNER, "5b" * 32), "approved update certificate"),
            (GOOD_PROOF.replace("Number of signers: 1", "Number of signers: 2"), "exactly one"),
            (GOOD_PROOF + f"Signer #2 certificate SHA-256 digest: {SIGNER}\n", "exactly one"),
        ]
        for proof, error in bad_proofs:
            with self.subTest(proof=proof), self.assertRaisesRegex(ValueError, error):
                self.verify(proof=proof)

    def test_wrong_app_or_debuggable_apk_is_rejected(self):
        for badging in [APK_BADGING.replace(PACKAGE, "example.other"), APK_BADGING + "application-debuggable\n"]:
            with self.subTest(badging=badging), self.assertRaisesRegex(ValueError, "package ID or debuggable"):
                self.verify(badging=badging)

    def test_correct_name_in_another_runs_artifact_is_rejected(self):
        destination = self.root / "run-21" / SIGNED_ARTIFACT
        destination.parent.mkdir()
        self.approved.rename(destination)
        with self.assertRaisesRegex(ValueError, "invalid standard Android release artifact"):
            self.verify()

    @unittest.skipUnless(shutil.which("sha256sum"), "GNU checksum tool required")
    def test_signing_workflow_sidecar_survives_flattened_artifact_download(self):
        # Execute the producer's actual checksum command, then model the
        # artifact download by copying only the sidecar into the flat folder.
        with tempfile.TemporaryDirectory() as checkout:
            producer = Path(checkout) / "artifacts" / "android"
            producer.mkdir(parents=True)
            shutil.copyfile(self.apk, producer / self.apk.name)
            output = subprocess.check_output(
                ["sha256sum", f"artifacts/android/{self.apk.name}"], cwd=checkout,
            )
        self.checksum.write_bytes(output)
        self.assertEqual(self.apk, self.verify())

    def test_sidecar_accepts_only_the_expected_literal_paths(self):
        digest = hashlib.sha256(self.apk.read_bytes()).hexdigest()
        for path in (f"../{self.apk.name}", f"/artifacts/android/{self.apk.name}",
                     f"artifacts/android/../{self.apk.name}", "artifacts/android/other.apk"):
            with self.subTest(path=path):
                self.checksum.write_text(f"{digest}  {path}\n")
                with self.assertRaisesRegex(ValueError, "checksum does not match"):
                    self.verify()

    def test_both_signature_schemes_are_verified_at_publication(self):
        for proof in (GOOD_PROOF.replace("Verified using v1 scheme (JAR signing): true\n", ""),
                      GOOD_PROOF.replace("v1 scheme (JAR signing): true", "v1 scheme (JAR signing): false"),
                      GOOD_PROOF.replace("v2 scheme (APK Signature Scheme v2): true",
                                         "v2 scheme (APK Signature Scheme v2): false")):
            with self.subTest(proof=proof), self.assertRaisesRegex(ValueError, "both v1 and v2 signatures"):
                self.verify(proof=proof)
        with patch("tools.verify_project_release_apk.run_tool", side_effect=[GOOD_PROOF, APK_BADGING, ""]) as run:
            self.assertEqual(self.apk, check_release_apk(self.root, "22", "apksigner", "aapt", SIGNER))
        self.assertEqual(["apksigner", "verify", "--verbose", "--print-certs", "--min-sdk-version", "23", str(self.apk)],
                         run.call_args_list[0].args[0])

    def test_tampering_is_rejected(self):
        self.apk.write_bytes(b"other bytes")
        with self.assertRaisesRegex(ValueError, "checksum does not match"):
            self.verify()
    @unittest.skipUnless(os.name == "posix", "POSIX symlink fixture")
    def test_artifact_symlinks_are_rejected(self):
        self.checksum.rename(self.root / "original-checksum")
        self.checksum.symlink_to(self.root / "original-checksum")
        with self.assertRaisesRegex(ValueError, "symlinks"):
            self.verify()

    def test_verify_uses_existing_public_certificate_pin(self):
        release_workflow = (ROOT / ".github/workflows/android-apk-release.yml").read_text()
        pin = next(line.strip() for line in release_workflow.splitlines()
                   if line.strip().startswith("SIMPLEOFFICE_RELEASE_FINGERPRINT_SHA256:"))
        guard = self._workflow_step("Verify the Android release payload before archiving")
        self.assertIn(pin, guard)
        self.assertLess(WORKFLOW.index("python -m tools.verify_project_release_apk"),
                        WORKFLOW.index('tar -czf "SimpleOffice4Me-'))

    @staticmethod
    def _workflow_step(name):
        return WORKFLOW.split(f"      - name: {name}\n", 1)[1].split("\n      - ", 1)[0]

    @unittest.skipUnless(os.name == "posix" and all(shutil.which(command) for command in ("bash", "sha256sum", "tar")),
                         "POSIX Bash and packaging tools required")
    def test_real_bash_collector_and_tar_never_read_debug_workflow(self):
        fake_gh = self.root / "gh"
        fake_gh.write_text("""#!/bin/bash
set -euo pipefail
case "$1 $2" in
  'api --paginate')
    case "$3" in
      */runs/21/artifacts|*/runs/22/artifacts) exit 88 ;;
      */runs/11/artifacts) echo desktop ;;
      */runs/33/artifacts) echo deb ;;
      */runs/44/artifacts) echo docker ;;
      *) exit 89 ;;
    esac ;;
  'run download')
    run="$3"; name="$5"; dir="$7"
    case "$run:$name" in
      11:desktop|33:deb|44:docker) file="$name.bin" ;;
      22:simpleoffice4me-android-release-signed)
        file=SimpleOffice4Me-Android-arm64-RELEASE-20261205-42.apk ;;
      *) exit 90 ;;
    esac
    mkdir -p "$dir"
    printf 'synthetic artifact' > "$dir/$file"
    if [[ "$file" == *.apk ]]; then
      (cd "$dir"; sha256sum "$file" > "$file.sha256")
    fi ;;
  *) exit 91 ;;
esac
""")
        fake_gh.chmod(0o700)
        collection = self._workflow_step("Download platform build artifacts")
        body = collection.split("        run: |\n", 1)[1]
        script = "\n".join(line.removeprefix("          ") for line in body.splitlines())
        for part, run_id in {"desktop_build": 11, "android_apk_build": 21, "android_apk_release": 22,
                             "server_deb_build": 33, "docker_build": 44}.items():
            script = script.replace("${{ steps.runs.outputs." + part + " }}", str(run_id))
        env = os.environ | {"PATH": f"{self.root}:{os.environ['PATH']}", "GH_REPO": "fixture/repo",
                            "ANDROID_RELEASE_RUN_ID": "22", "VERSION": "3.0.0"}
        subprocess.run(["bash", "-c", script], cwd=self.root, env=env, check=True, capture_output=True)
        payload = self.root / "release-downloads"
        with patch("tools.verify_project_release_apk.run_tool", side_effect=[GOOD_PROOF, APK_BADGING, ""]):
            check_release_apk(payload, "22", "apksigner", "aapt", SIGNER)
        packaging = self._workflow_step("Create checksums and release archive").split("        run: |\n", 1)[1]
        script = "\n".join(line.removeprefix("          ") for line in packaging.splitlines())
        subprocess.run(["bash", "-c", script], cwd=self.root, env=env, check=True, capture_output=True)
        with tarfile.open(self.root / "SimpleOffice4Me-3.0.0-Downloads.tar.gz") as archive:
            members = [member.name for member in archive.getmembers() if member.isfile()]
        self.assertEqual([f"./run-22/{SIGNED_ARTIFACT}/{GOOD_APK}"],
                         [name for name in members if name.casefold().endswith(".apk")])
        self.assertEqual({"desktop.bin", "deb.bin", "docker.bin"},
                         {Path(name).name for name in members if name.endswith(".bin")})


if __name__ == "__main__":
    unittest.main()
