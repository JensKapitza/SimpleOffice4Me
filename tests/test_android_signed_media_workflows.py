"""Static integration contracts for producer and both release collectors."""
from pathlib import Path
import hashlib
import os
import subprocess
import tempfile
import unittest


WORKFLOWS = Path(".github/workflows")
SIGNED = (WORKFLOWS / "android-apk-release.yml").read_text()
PREVIEW = (WORKFLOWS / "project-preview-release.yml").read_text()
STABLE = (WORKFLOWS / "project-release.yml").read_text()
SOURCE_FILES = ("SimpleOffice4Me-Android-FFmpeg-source.tar",
                "SimpleOffice4Me-Android-FFmpeg-source.SHA256SUMS",
                "SimpleOffice4Me-Android-Piper-source.tar.gz",
                "SimpleOffice4Me-Android-Piper-source.json",
                "SimpleOffice4Me-Android-native-media.cdx.json")


class SignedMediaWorkflowsTests(unittest.TestCase):
    def test_native_stage_before_key_and_evidence_after_scrub_and_signature(self):
        names = ["Install pinned Android OCR native build tools",
                 "Stage ordinary release media before restoring the signing key",
                 "Run debug unit tests before signing", "Restore release keystore from secrets",
                 "Build signed release APK", "Scrub release keystore from the runner",
                 "Verify release signature, fingerprint and ABI",
                 "Bind ordinary signed APK to native media and corresponding sources",
                 "Upload signed release APK"]
        positions = [SIGNED.index("- name: " + name) for name in names]
        self.assertEqual(sorted(positions), positions)
        stage = SIGNED[positions[1]:positions[2]]
        receipt = SIGNED[positions[-2]:positions[-1]]
        for step in (stage, receipt):
            self.assertIn("env.SIMPLEOFFICE_ANDROID_DEVICE_SMS == '0'", step)
            self.assertNotIn("secrets.", step)
            self.assertNotIn("stage_android_piper_test_voice", step)
        self.assertIn("cmp --silent", SIGNED[positions[-3]:positions[-2]])
        self.assertIn("android_signed_media_evidence.sh stage", receipt)
        self.assertLess(SIGNED.index("android_signed_media_evidence.sh stage"),
                        SIGNED.index("tools.android_apk_python_audit receipt"))
        self.assertLess(SIGNED.index("tools.android_apk_python_audit receipt"), positions[-1])

    def test_both_collectors_verify_only_after_regular_signer_check(self):
        for workflow in (PREVIEW, STABLE):
            with self.subTest(workflow="preview" if workflow is PREVIEW else "stable"):
                self.assertLess(workflow.index("tools.verify_project_release_apk"),
                                workflow.index("android_signed_media_evidence.sh verify "))
                self.assertLess(workflow.index("android_signed_media_evidence.sh verify "),
                                workflow.index("tools/generate_sbom.py"))
                self.assertIn("dump permissions", workflow)
                self.assertNotIn("android_signed_media_evidence.sh verify-staged", workflow)
                self.assertLess(workflow.index("android_signed_media_evidence.sh verify "),
                                workflow.index("android_apk_python_audit verify"))
        collect, publish = PREVIEW.split("\n  publish:\n", 1)
        for artifact in SOURCE_FILES:
            self.assertIn(artifact, collect)
            self.assertIn(artifact, publish)
        self.assertIn('cmp --silent "$signed_dir/$source" "release-files/$source"', collect)
        self.assertIn("sha256sum --strict --check SHA256SUMS", publish)
        self.assertIn('validate --input-file release-files/SimpleOffice4Me-Android-native-media.cdx.json', collect)
        self.assertIn('test -s "$signed_dir/SimpleOffice4Me-Android-native-media.cdx.json"', STABLE)
        self.assertIn("-name '*.cdx.json'", STABLE)
        self.assertIn("--draft=false --prerelease --latest=false", publish)

    def test_disposable_rehearsal_validates_actual_media_source_and_sbom_after_key_scrub(self):
        rehearsal = Path("tools/run_android_release_media_rehearsal.sh").read_text()
        self.assertLess(rehearsal.index('rm -- "$key"'), rehearsal.index("android_signed_media_evidence.sh stage"))
        self.assertLess(rehearsal.index("run_android_piper_acceptance.sh"), rehearsal.index("android_signed_media_evidence.sh stage"))
        self.assertLess(rehearsal.index("android_signed_media_evidence.sh stage"), rehearsal.index("android_signed_media_evidence.sh verify-staged"))
        self.assertIn('cmp --silent "$apk" "$evidence_apk"', rehearsal)
        self.assertIn('SIMPLEOFFICE_ANDROID_FFMPEG_SOURCE="$ffmpeg_source"', rehearsal)
        self.assertIn("trap 'rm -rf -- \"$stage\"' EXIT", rehearsal)
        self.assertNotIn("upload-artifact", rehearsal)
        ci = (WORKFLOWS / "ci.yml").read_text()
        for module in ("test_android_signed_media_stage", "test_android_signed_media_evidence",
                       "test_android_signed_media_workflows", "test_android_piper_release_sources",
                       "test_android_native_media_sbom", "test_project_preview_release",
                       "test_project_release_android_payload"):
            self.assertIn("tests." + module, ci)

    def test_rehearsal_evidence_copy_fails_closed_on_receipt_error_or_byte_change(self):
        rehearsal = Path("tools/run_android_release_media_rehearsal.sh").read_text()
        block = rehearsal.split("# Exercise the exact pre-audit native evidence contract", 1)[1]
        block = block[block.index('evidence_dir='):block.index("printf 'Android native-media source")]
        prologue = """set -euo pipefail
stage="$FIXTURE/stage"
root="$FIXTURE"
apk="$stage/ordinary.apk"
ffmpeg_source="$FIXTURE/source"
digest=$(sha256sum -- "$apk" | cut -d' ' -f1)
mkdir -p "$ffmpeg_source"
printf 'synthetic permissions' > "$stage/permissions.txt"
bash() {
    [[ "$1" == tools/android_signed_media_evidence.sh ]]
    [[ -s "$3" && -d "$4" && -s "$6" ]]
    printf '%s\\n' "$2" >> "$FIXTURE/trace"
    [[ "$CASE" != "stage failure" || "$2" != stage ]]
    [[ "$CASE" != "verify failure" || "$2" != verify-staged ]]
    if [[ "$CASE" == "changed copy" && "$2" == verify-staged ]]; then
        printf altered > "$3"
    fi
}
"""
        data = b"synthetic immutable APK bytes"
        for case in ("success", "stage failure", "verify failure", "changed copy"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as work:
                root = Path(work)
                stage = root / "stage"
                stage.mkdir()
                apk = stage / "ordinary.apk"
                apk.write_bytes(data)
                result = subprocess.run(["bash", "-c", prologue + block],
                    env={**os.environ, "FIXTURE": work, "CASE": case, "GITHUB_RUN_ID": "123"},
                    capture_output=True, timeout=10)
                self.assertEqual(case == "success", result.returncode == 0, result.stderr)
                self.assertEqual(data, apk.read_bytes())
                trace = (root / "trace").read_text().splitlines()
                self.assertEqual(["stage"] if case == "stage failure" else ["stage", "verify-staged"], trace)
                if case == "success":
                    copy = next((stage / "release-evidence").glob("*.apk"))
                    self.assertEqual(data, copy.read_bytes())
                    self.assertEqual(hashlib.sha256(data).hexdigest() + "  " + copy.name + "\n",
                                     Path(str(copy) + ".sha256").read_text())

    def test_staged_piper_libraries_are_not_rewritten_by_gradle(self):
        gradle = Path("android/apk/app/piper-native.gradle").read_text()
        staged = gradle.split("if (piperStageDirectory) {", 1)[1].split(
            "if (project.findProperty", 1)[0]
        self.assertIn("android.packaging.jniLibs.keepDebugSymbols += "
                      "['**/libsimpleoffice_piper.so', '**/libonnxruntime.so']", staged)
        self.assertNotIn("keepDebugSymbols += ['**/*.so']", staged)
        evidence = Path("tools/android_signed_media_evidence.sh").read_text()
        self.assertIn('tools.check_android_piper_apk "$apk" '
                      '"${SIMPLEOFFICE_ANDROID_PIPER_STAGE:?}" --release-inventory', evidence)

    def test_manual_sms_variant_still_separate_and_no_new_release_trigger(self):
        self.assertIn("SIMPLEOFFICE_ANDROID_DEVICE_SMS == '1' && 'simpleoffice4me-android-release-signed-sms-import'", SIGNED)
        self.assertIn("if: env.SIMPLEOFFICE_ANDROID_DEVICE_SMS == '0'", SIGNED)
        self.assertIn("on:\n  create:\n  workflow_dispatch:", PREVIEW)
        self.assertNotIn("stage_android_piper_test_voice", SIGNED)
        self.assertIn("workflow_dispatch:", SIGNED)
        self.assertNotIn("schedule:", PREVIEW)


if __name__ == "__main__":
    unittest.main()
