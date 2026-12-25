import hashlib
from io import BytesIO
from pathlib import Path
import os
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
import warnings
import zipfile

from tools.android_release_media_inventory import _MEDIA, inventory, main


class NativeMediaInventoryTest(unittest.TestCase):
    def make_apk(self, path, *, missing=False, extra_abi=False, duplicate=False, wrong_machine=False):
        data = bytearray(64)
        data[:7] = b"\x7fELF\x02\x01\x01"
        struct.pack_into("<H", data, 18, 62 if wrong_machine else 183)
        with zipfile.ZipFile(path, "w") as archive:
            for name in _MEDIA[int(missing):]:
                archive.writestr(f"lib/arm64-v8a/{name}", data)
            if extra_abi:
                archive.writestr("lib/x86_64/libextra.so", data)
            if duplicate:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", UserWarning)
                    archive.writestr(f"lib/arm64-v8a/{_MEDIA[0]}", data)
        return hashlib.sha256(data).hexdigest()

    def test_exact_hashes_for_all_media_libraries(self):
        fixture = BytesIO()
        digest = self.make_apk(fixture)
        self.assertEqual(inventory(fixture), dict.fromkeys(_MEDIA, digest))

    def test_rejects_missing_duplicate_wrong_abi_or_disguised_machine(self):
        for problem, error in [
            ("missing", KeyError), ("duplicate", ValueError),
            ("extra_abi", ValueError), ("wrong_machine", ValueError),
        ]:
            with self.subTest(problem=problem), self.assertRaises(error):
                fixture = BytesIO()
                self.make_apk(fixture, **{problem: True})
                inventory(fixture)

    def test_release_permission_policy_checks_sms_mms_and_wap_push_before_inventory(self):
        with TemporaryDirectory() as root:
            permissions = Path(root) / "permissions.txt"
            fixture = Path(root) / "fixture.apk"
            self.make_apk(fixture)
            prefix = "uses-permission: name='android.permission."
            for permission in ("SEND_SMS", "RECEIVE_MMS", "RECEIVE_WAP_PUSH"):
                with self.subTest(permission=permission), self.assertRaises(SystemExit) as exc:
                    permissions.write_text(f"{prefix}{permission}'\n", encoding="utf-8")
                    main([str(fixture), "--permissions", str(permissions)])
                self.assertEqual(1, exc.exception.code)
            permissions.write_text(f"{prefix}CAMERA'\n", encoding="utf-8")
            from contextlib import redirect_stdout
            from io import StringIO
            stdout = StringIO()
            with redirect_stdout(stdout):
                main([str(fixture), "--permissions", str(permissions)])
            self.assertEqual(len(_MEDIA), len(stdout.getvalue().splitlines()))


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("bash"), "requires Linux CI tools")
class MediaRehearsalSignatureTest(unittest.TestCase):
    def run_rehearsal_through_signature_check(self, report, *, verification_exit=0, extra_scheme="none"):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "tools").mkdir()
            (root / "android/apk").mkdir(parents=True)
            runner = root / "tools/run_android_release_media_rehearsal.sh"
            shutil.copyfile(Path(__file__).resolve().parents[1] / "tools" / runner.name, runner)
            fake_bin = root / "bin"
            build_tools = root / "sdk/build-tools/37"
            for directory in (fake_bin, build_tools, root / "temp", root / "stage"):
                directory.mkdir(parents=True, exist_ok=True)

            def tool(directory, name, script):
                executable = directory / name
                executable.write_text("#!/usr/bin/env bash\nset -eu\n" + script, encoding="utf-8")
                executable.chmod(0o700)

            tool(fake_bin, "gradle", """
case "$*" in
    *assembleDebugAndroidTest) output=app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk ;;
    *assembleRelease) output=app/build/outputs/apk/release/app-release.apk ;;
    *) exit 20 ;;
esac
mkdir -p "$(dirname "$output")"
touch "$output"
""")
            tool(fake_bin, "keytool", """
if [[ "$1" == -exportcert ]]; then
    printf fixture-certificate
else
    while [[ "$1" != -keystore ]]; do shift; done
    touch "$2"
fi
""")
            tool(build_tools, "apksigner", """
if [[ "$1" == verify ]]; then
    candidate="${!#}"
    name="$(basename "$candidate")"
    printf '%s\\n' "$name" >> "$TRACE"
    printf '%s\\n' "$CERTIFICATE_REPORT"
    if [[ "$name" == test-*.apk ]] &&
        { [[ "$EXTRA_SCHEME" == forced ]] ||
          { [[ "$EXTRA_SCHEME" == default ]] && ! grep -Fxq v2-only "$candidate"; }; }; then
        printf '%s\\n' 'Verified using v3 scheme (APK Signature Scheme v3): true' \
            'V3 Signer: certificate SHA-256 digest: 89ab89ab89ab89ab89ab89ab89ab89ab89ab89ab89ab89ab89ab89ab89ab89ab'
    fi
    exit "$VERIFICATION_EXIT"
fi
settings=" $* "
while [[ "$1" != --out ]]; do shift; done
if [[ "$settings" == *' --v2-signing-enabled true '* &&
      "$settings" == *' --v3-signing-enabled false '* &&
      "$settings" == *' --v4-signing-enabled false '* ]]; then
    printf '%s\\n' v2-only > "$2"
else
    touch "$2"
fi
""")
            tool(build_tools, "zipalign", "exit 21\n")
            tool(build_tools, "aapt", "exit 22\n")
            fixture_apks = [root / name for name in ("piper.apk", "ffmpeg.apk")]
            for apk in fixture_apks:
                apk.touch()
            disposable_stage = str(root / "stage")
            trace = root / "verify.txt"
            env = {
                "PATH": f"{fake_bin}:{os.environ['PATH']}",
                "GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "pull_request",
                "RUNNER_TEMP": str(root / "temp"), "ANDROID_HOME": str(root / "sdk"),
                "SIMPLEOFFICE_ANDROID_ABI": "arm64-v8a",
                "SIMPLEOFFICE_ANDROID_PIPER_STAGE": disposable_stage,
                "SIMPLEOFFICE_ANDROID_FFMPEG_JNILIBS": disposable_stage,
                "SIMPLEOFFICE_ANDROID_FFMPEG_NOTICE": disposable_stage,
                "CERTIFICATE_REPORT": report, "VERIFICATION_EXIT": str(verification_exit),
                "TRACE": str(trace), "EXTRA_SCHEME": extra_scheme,
            }
            result = subprocess.run(
                ["bash", str(runner), *(str(apk) for apk in fixture_apks)],
                check=False, capture_output=True, text=True, env=env, timeout=15,
            )
            return result, trace.read_text(encoding="utf-8").splitlines()

    def signer_report(self, label="V2 Signer:", *, digest=None, count=1, v2="true"):
        if digest is None:
            digest = hashlib.sha256(b"fixture-certificate").hexdigest()
        return (
            f"Verified using v2 scheme (APK Signature Scheme v2): {v2}\n"
            f"Number of signers: {count}\n"
            f"{label} certificate SHA-256 digest: {digest}"
        )

    def test_accepts_both_sdk_labels_and_checks_every_apk(self):
        for label in ("V2 Signer:", "Signer #1"):
            with self.subTest(label=label):
                result, checked = self.run_rehearsal_through_signature_check(self.signer_report(label))
                self.assertEqual(checked, [
                    "app-release-rehearsal.apk", "test-ffmpeg.apk", "test-pdf.apk", "test-piper.apk",
                ])
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("16 KiB package alignment check failed", result.stderr)

    def test_signing_profile_prevents_extra_schemes_in_disposable_test_apks(self):
        result, checked = self.run_rehearsal_through_signature_check(self.signer_report(), extra_scheme="default")
        self.assertEqual(checked, [
            "app-release-rehearsal.apk", "test-ffmpeg.apk", "test-pdf.apk", "test-piper.apk",
        ])
        self.assertIn("16 KiB package alignment check failed", result.stderr)

    def test_unexpected_scheme_is_rejected_with_sanitized_diagnostics(self):
        result, checked = self.run_rehearsal_through_signature_check(self.signer_report(), extra_scheme="forced")
        self.assertEqual(checked, ["app-release-rehearsal.apk", "test-ffmpeg.apk"])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unexpected additional instrumentation APK signature scheme", result.stderr)
        self.assertIn("count-fields=1 certificate-fields=2 schemes=v2,v3", result.stderr)
        self.assertNotIn("89ab" * 16, result.stderr)
        self.assertNotIn(hashlib.sha256(b"fixture-certificate").hexdigest(), result.stderr)

    def test_rejects_bad_signer_proof_before_reaching_alignment(self):
        for report, reason, status in (
            (self.signer_report(v2="false"), "v2 did not verify", 0),
            (self.signer_report(count=2), "exactly one APK signer", 0),
            (self.signer_report(digest="0" * 64), "does not match the rehearsal key", 0),
            (self.signer_report(digest="a" * 63), "one recognized APK signer", 0),
            (self.signer_report(label="Signer #2"), "one recognized APK signer", 0),
            (self.signer_report(label="Source Stamp Signer"), "one recognized APK signer", 0),
            (self.signer_report() + "\nV3 Signer: certificate SHA-256 digest: " + "0" * 64,
             "one recognized APK signer", 0),
            (self.signer_report(), "APK signature verification failed", 1),
        ):
            with self.subTest(reason=reason):
                result, checked = self.run_rehearsal_through_signature_check(report, verification_exit=status)
                self.assertEqual(checked, ["app-release-rehearsal.apk"])
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(reason, result.stderr)
