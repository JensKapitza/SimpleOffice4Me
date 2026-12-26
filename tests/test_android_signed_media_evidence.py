"""Exercise the common producer/collector shell wiring without APK signing."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "android_signed_media_evidence.sh"
FILES = ("SimpleOffice4Me-Android-FFmpeg-source.tar",
         "SimpleOffice4Me-Android-FFmpeg-source.SHA256SUMS",
         "SimpleOffice4Me-Android-Piper-source.tar.gz",
         "SimpleOffice4Me-Android-Piper-source.json",
         "SimpleOffice4Me-Android-native-media.cdx.json")


class SignedMediaEvidenceTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.checkout = self.root / "checkout"
        self.checkout.mkdir()
        (self.checkout / "tools").mkdir()
        shutil.copyfile(SCRIPT, self.checkout / "tools" / SCRIPT.name)
        def git(*args):
            return subprocess.run(["git", "-C", str(self.checkout), *args], check=True,
                                  text=True, capture_output=True, timeout=10).stdout.strip()
        git("init", "--quiet")
        git("add", ".")
        git("-c", "user.name=Test fixture", "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "synthetic checkout")
        self.commit = git("rev-parse", "HEAD")
        self.out = self.root / "artifacts"
        self.out.mkdir()
        self.piper = self.root / "piper"
        self.piper.mkdir()
        (self.piper / "piper-corresponding-source.tar.gz").write_bytes(b"synthetic archive")
        self.ffmpeg = self.root / "ffmpeg"
        self.ffmpeg.mkdir()
        self.apk = self.out / "SimpleOffice4Me-Android-arm64-RELEASE-20261225-1.apk"
        self.apk.write_bytes(b"synthetic APK input")
        self.sidecar = self.out / (self.apk.name + ".sha256")
        self.sidecar.write_text(f"{hashlib.sha256(self.apk.read_bytes()).hexdigest()}  {self.apk.name}\n")
        self.pem = self.root / "permissions"
        self.pem.write_text("synthetic permissions")
        self.trace = self.root / "trace"
        runner = self.root / "runner"
        runner.mkdir()
        binpath = self.root / "bin"
        binpath.mkdir()
        fake = binpath / "python"
        fake.write_text("""#!/bin/sh
set -eu
[ "$1" = -m ]
module=$2
printf '%s %s\n' "$module" "${3:-}" >> "$TRACE"
if [ "$module" = 'tools.android_ffmpeg_release_sources' ]; then
  if [ "$3" = stage ]; then
    printf fixture > "$5/SimpleOffice4Me-Android-FFmpeg-source.tar"
    printf fixture > "$5/SimpleOffice4Me-Android-FFmpeg-source.SHA256SUMS"
  else
    test -s "$5/SimpleOffice4Me-Android-FFmpeg-source.tar"
    test -s "$5/SimpleOffice4Me-Android-FFmpeg-source.SHA256SUMS"
  fi
elif [ "$module" = 'tools.android_piper_release_sources' ]; then
  if [ "$3" = stage ]; then
    [ "${FAIL_PIPER:-0}" != 1 ] || exit 7
    test -s "$5/SimpleOffice4Me-Android-Piper-source.tar.gz"
    printf fixture > "$5/SimpleOffice4Me-Android-Piper-source.json"
  else
    test -s "$5/SimpleOffice4Me-Android-Piper-source.tar.gz"
    test -s "$5/SimpleOffice4Me-Android-Piper-source.json"
  fi
elif [ "$module" = 'tools.android_native_media_sbom' ]; then
  if [ "$3" = stage ]; then
    [ "${FAIL_SBOM:-0}" != 1 ] || exit 8
    printf fixture > "$5/SimpleOffice4Me-Android-native-media.cdx.json"
  else
    test "$(cat "$5/SimpleOffice4Me-Android-native-media.cdx.json")" = fixture
  fi
fi
""")
        fake.chmod(0o700)
        self.runner = runner
        self.env = {**os.environ, "PATH": str(binpath) + os.pathsep + os.environ["PATH"],
                    "TRACE": str(self.trace), "GITHUB_ACTIONS": "true", "GITHUB_SHA": self.commit,
                    "RUNNER_TEMP": str(runner), "SIMPLEOFFICE_ANDROID_ABI": "arm64-v8a",
                    "SIMPLEOFFICE_ANDROID_DEVICE_SMS": "0", "SIMPLEOFFICE_ANDROID_PIPER_STAGE": str(self.piper),
                    "SIMPLEOFFICE_ANDROID_FFMPEG_SOURCE": str(self.ffmpeg)}
        for key in ("SIMPLEOFFICE_RELEASE_KEYSTORE", "SIMPLEOFFICE_RELEASE_KEYSTORE_PASSWORD",
                    "SIMPLEOFFICE_RELEASE_KEY_ALIAS", "SIMPLEOFFICE_RELEASE_KEY_PASSWORD",
                    "ANDROID_RELEASE_KEYSTORE_BASE64", "ANDROID_RELEASE_KEYSTORE_PASSWORD",
                    "ANDROID_RELEASE_KEY_PASSWORD"):
            self.env.pop(key, None)

    def invoke(self, mode, **environment):
        return subprocess.run(["bash", str(self.checkout / "tools" / SCRIPT.name), mode, str(self.apk),
                               str(self.out), str(self.checkout), str(self.pem)],
                              env=self.env | environment, capture_output=True, timeout=10)

    def test_stage_then_verify_exact_fixed_outputs(self):
        stage = self.invoke("stage")
        self.assertEqual(0, stage.returncode, stage.stderr)
        self.assertEqual(set(FILES) | {self.apk.name, self.sidecar.name}, {p.name for p in self.out.iterdir()})
        self.assertEqual([], list(self.runner.iterdir()))
        self.assertEqual(0, self.invoke("verify-staged").returncode)
        self.assertNotEqual(0, self.invoke("verify").returncode)
        (self.out / "Android-Python-Audit.json").write_text('{"schema":1,"synthetic":true}')
        self.assertEqual(0, self.invoke("verify").returncode)
        self.assertNotEqual(0, self.invoke("verify-staged").returncode)
        calls = self.trace.read_text().splitlines()
        self.assertTrue(any("tools.check_android_piper_apk" in line for line in calls))
        self.assertIn("tools.android_ffmpeg_release_sources stage", calls)
        self.assertIn("tools.android_piper_release_sources stage", calls)
        self.assertIn("tools.android_native_media_sbom stage", calls)
        self.assertIn("tools.android_native_media_sbom verify", calls)
        (self.out / FILES[-1]).write_text("wrong")
        self.assertNotEqual(0, self.invoke("verify").returncode)
        (self.out / FILES[-1]).unlink()
        self.assertNotEqual(0, self.invoke("verify").returncode)

    def test_receipt_is_for_collector_only_and_must_be_nonempty_regular_file(self):
        audit = self.out / "Android-Python-Audit.json"
        audit.write_text("synthetic receipt")
        result = self.invoke("stage")
        self.assertNotEqual(0, result.returncode)
        self.assertIn(b"unexpected asset", result.stderr)
        self.assertNotIn(str(self.root).encode(), result.stderr)
        self.assertFalse(self.trace.exists())
        audit.unlink()
        self.assertEqual(0, self.invoke("stage").returncode)
        result = self.invoke("verify")
        self.assertNotEqual(0, result.returncode)
        self.assertIn(b"Android-Python-Audit.json", result.stderr)
        for kind in ("empty", "directory", "symlink"):
            with self.subTest(kind=kind):
                if kind == "empty":
                    audit.touch()
                elif kind == "directory":
                    audit.mkdir()
                else:
                    audit.symlink_to(self.pem)
                result = self.invoke("verify")
                self.assertNotEqual(0, result.returncode)
                self.assertIn(b"Android-Python-Audit.json", result.stderr)
                if kind == "directory":
                    audit.rmdir()
                else:
                    audit.unlink()
        audit.write_text('{"schema":1,"synthetic":true}')
        self.assertEqual(0, self.invoke("verify").returncode)
        self.assertNotEqual(0, self.invoke("verify-staged").returncode)
        (self.out / ".unexpected").write_text("extra")
        result = self.invoke("verify")
        self.assertNotEqual(0, result.returncode)
        self.assertIn(b"unexpected asset", result.stderr)
        self.assertNotIn(b".unexpected", result.stderr)

    def test_staged_verifier_requires_ordinary_ci_context_and_sms_is_separate(self):
        self.assertEqual(0, self.invoke("stage").returncode)
        for env in ({"SIMPLEOFFICE_ANDROID_DEVICE_SMS": "1"}, {"GITHUB_ACTIONS": "false"}):
            self.assertNotEqual(0, self.invoke("verify-staged", **env).returncode)
        sms = self.apk.with_name(self.apk.stem + "-SMS-IMPORT.apk")
        self.apk.rename(sms)
        self.apk = sms
        for mode in ("stage", "verify-staged", "verify"):
            self.assertNotEqual(0, self.invoke(mode).returncode)

    def test_failure_leaves_no_source_files_in_artifacts(self):
        for env in ("FAIL_PIPER", "FAIL_SBOM"):
            with self.subTest(env=env):
                result = self.invoke("stage", **{env: "1"})
                self.assertNotEqual(0, result.returncode)
                self.assertEqual({self.apk.name, self.sidecar.name}, {p.name for p in self.out.iterdir()})
                self.assertEqual([], list(self.runner.iterdir()))

    def test_unexpected_artifact_is_not_part_of_the_public_payload(self):
        extra = self.out / ".unexpected"
        extra.write_text("synthetic unexpected file")
        self.assertNotEqual(0, self.invoke("stage").returncode)
        self.assertFalse(self.trace.exists())
        extra.unlink()
        self.assertEqual(0, self.invoke("stage").returncode)
        (self.out / "Android-Python-Audit.json").write_text("synthetic receipt")
        extra.write_text("synthetic unexpected file")
        self.assertNotEqual(0, self.invoke("verify").returncode)

    def test_checksum_sidecar_must_describe_the_exact_apk(self):
        self.sidecar.write_text(f"{'0' * 64}  {self.apk.name}\n")
        self.assertNotEqual(0, self.invoke("stage").returncode)
        self.assertFalse(self.trace.exists())

    def test_wrong_variant_or_credential_env_never_reaches_validation(self):
        for env in ({"SIMPLEOFFICE_ANDROID_DEVICE_SMS": "1"}, {"GITHUB_SHA": "b" * 40},
                    {"SIMPLEOFFICE_RELEASE_KEYSTORE": "/synthetic/path"}):
            self.assertNotEqual(0, self.invoke("stage", **env).returncode)
            self.assertFalse(self.trace.exists())


if __name__ == "__main__":
    unittest.main()
