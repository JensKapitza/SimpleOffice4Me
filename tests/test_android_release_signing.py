"""Persistent Android release signing path (setup only, no credentials).

The release build loads four signing settings from user-level Gradle
properties or environment variables, assigns ``signingConfigs.release``
only when all are present, and fails closed on ``assembleRelease``
when signing is missing, partial, or unreadable. Local builds without
an explicit sequence use a deterministic UTC time slot so same-day
``versionCode`` values increase. Source and disposable keytool checks;
no real release credentials are used.
"""

import os
import shutil
import stat
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

GRADLE = Path("android/apk/app/build.gradle").read_text(encoding="utf-8")
README = Path("android/apk/README.md").read_text(encoding="utf-8")
REPO_PROPERTIES = Path("android/apk/gradle.properties").read_text(encoding="utf-8")
WORKFLOW = Path(".github/workflows/android-apk-build.yml").read_text(encoding="utf-8")
RELEASE_WORKFLOW = Path(".github/workflows/android-apk-release.yml").read_text(encoding="utf-8")
PROJECT_RELEASE_WORKFLOW = Path(".github/workflows/project-release.yml").read_text(encoding="utf-8")

ENV_KEYS = (
    "SIMPLEOFFICE_RELEASE_KEYSTORE",
    "SIMPLEOFFICE_RELEASE_KEYSTORE_PASSWORD",
    "SIMPLEOFFICE_RELEASE_KEY_ALIAS",
    "SIMPLEOFFICE_RELEASE_KEY_PASSWORD",
)
PROPERTY_KEYS = (
    "simpleofficeReleaseKeystore",
    "simpleofficeReleaseKeystorePassword",
    "simpleofficeReleaseKeyAlias",
    "simpleofficeReleaseKeyPassword",
)
VALUE_VARIABLES = (
    "releaseKeystorePath",
    "releaseKeystorePassword",
    "releaseKeyAlias",
    "releaseKeyPassword",
)


class AndroidReleaseSigningTest(unittest.TestCase):
    def test_four_settings_load_from_properties_or_env(self) -> None:
        for key in PROPERTY_KEYS:
            self.assertIn(f"findProperty('{key}')", GRADLE)
        for key in ENV_KEYS:
            self.assertIn(f"System.getenv('{key}')", GRADLE)
        self.assertIn("user-level Gradle properties", GRADLE)

    def test_release_signing_assigned_only_when_fully_configured(self) -> None:
        self.assertIn(
            "def releaseSigningConfigured = missingReleaseSigning.isEmpty()",
            GRADLE,
        )
        self.assertIn("signingConfigs {", GRADLE)
        self.assertIn("signingConfig signingConfigs.release", GRADLE)
        self.assertEqual(3, GRADLE.count("if (releaseSigningConfigured) {"))
        self.assertIn("storeFile file(releaseKeystorePath)", GRADLE)
        self.assertIn("storePassword releaseKeystorePassword", GRADLE)
        self.assertIn("keyAlias releaseKeyAlias", GRADLE)
        self.assertIn("keyPassword releaseKeyPassword", GRADLE)
        self.assertIn("enableV1Signing = true", GRADLE)
        self.assertIn("enableV2Signing = true", GRADLE)
        self.assertIn("onVariants(selector().withBuildType('release'))", GRADLE)
        self.assertIn("variant.signingConfig.enableV1Signing.set(true)", GRADLE)
        self.assertIn("variant.signingConfig.enableV2Signing.set(true)", GRADLE)
        for key in PROPERTY_KEYS:
            self.assertIn(key, GRADLE.split("def missingReleaseSigning")[1])

    def test_assemble_release_fails_closed_when_unsigned(self) -> None:
        self.assertIn("gradle.taskGraph.whenReady", GRADLE)
        self.assertIn("Release signing is not configured.", GRADLE)
        self.assertIn("Release signing is only partially configured", GRADLE)
        self.assertIn("Release keystore is not a readable file", GRADLE)
        self.assertIn("refusing to build an unsigned release APK", GRADLE)
        guard = GRADLE.split("gradle.taskGraph.whenReady", 1)[1]
        self.assertNotIn("assembleDebug", guard)

    def test_no_credential_values_logged_or_interpolated(self) -> None:
        for variable in VALUE_VARIABLES:
            self.assertNotIn("${" + variable + "}", GRADLE)
            self.assertNotIn("'" + variable + "'", GRADLE)
        for line in GRADLE.splitlines():
            if "println" in line or "logger." in line:
                for variable in VALUE_VARIABLES:
                    self.assertNotIn(variable, line)

    def test_repo_gradle_properties_holds_no_signing_material(self) -> None:
        for key in PROPERTY_KEYS + ENV_KEYS:
            self.assertNotIn(key, REPO_PROPERTIES)

    def test_debug_and_release_smoke_do_not_use_production_signing_secrets(self) -> None:
        self.assertIn("assembleDebug", WORKFLOW)
        self.assertIn("assembleRelease", WORKFLOW)
        for secret_name in (
            "ANDROID_RELEASE_KEYSTORE_BASE64",
            "ANDROID_RELEASE_KEYSTORE_PASSWORD",
            "ANDROID_RELEASE_KEY_PASSWORD",
        ):
            self.assertNotIn(secret_name, WORKFLOW)
        self.assertEqual(1, GRADLE.count("signingConfig signingConfigs.release"))

    def test_pr_ci_smokes_release_signing_without_production_secrets(self) -> None:
        self.assertIn("Create ephemeral key for release-signing smoke", WORKFLOW)
        self.assertIn("assembleDebug assembleRelease", WORKFLOW)
        self.assertIn("Verify ephemeral signed release smoke APK", WORKFLOW)
        self.assertIn("Remove ephemeral release signing key", WORKFLOW)
        for secret_name in (
            "ANDROID_RELEASE_KEYSTORE_BASE64",
            "ANDROID_RELEASE_KEYSTORE_PASSWORD",
            "ANDROID_RELEASE_KEY_PASSWORD",
        ):
            self.assertNotIn(f"secrets.{secret_name}", WORKFLOW)

    def test_pr_ci_masks_ephemeral_signing_passwords_before_output(self) -> None:
        create_step = WORKFLOW.split(
            "- name: Create ephemeral key for release-signing smoke", 1,
        )[1].split("- name:", 1)[0]
        store_mask = 'echo "::add-mask::$store_password"'
        key_mask = 'echo "::add-mask::$key_password"'
        self.assertIn(store_mask, create_step)
        self.assertIn(key_mask, create_step)
        self.assertLess(create_step.index(store_mask), create_step.index("GITHUB_OUTPUT"))
        self.assertLess(create_step.index(key_mask), create_step.index("GITHUB_OUTPUT"))

    @unittest.skipUnless(shutil.which("bash") and shutil.which("keytool"), "requires bash and keytool")
    def test_ephemeral_signing_accepts_password_with_java_option_prefix(self) -> None:
        create_step = WORKFLOW.split(
            "- name: Create ephemeral key for release-signing smoke", 1,
        )[1].split("- name:", 1)[0].split("run: |\n", 1)[1]
        # Synthetic URL-safe value exercises the rare leading prefix deterministically.
        generator = "python() { printf '%s\\n' '-JSimpleOfficeTestValue'; }\n"
        with tempfile.TemporaryDirectory() as work:
            output = Path(work, "step-output")
            result = subprocess.run(
                ["bash", "-c", generator + textwrap.dedent(create_step)],
                env={**os.environ, "RUNNER_TEMP": work, "GITHUB_OUTPUT": str(output)},
                capture_output=True, timeout=30, check=False,
            )
            self.assertEqual(0, result.returncode, "ephemeral key creation failed")
            keystore = Path(work, "android-release-smoke", "release-smoke.jks")
            self.assertTrue(keystore.is_file())
            if os.name == "posix":
                self.assertEqual(0o600, stat.S_IMODE(keystore.stat().st_mode))
            values = dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines())
            self.assertEqual("release-smoke", values["key_alias"])
            self.assertEqual("-JSimpleOfficeTestValue", values["store_password"])
            self.assertEqual("-JSimpleOfficeTestValue", values["key_password"])
            # Prove the private key is usable, not just that a file appeared.
            csr = Path(work, "request.csr")
            verified = subprocess.run(
                ["keytool", "-certreq", "-alias", "release-smoke", "-keystore", str(keystore),
                 "-storepass:env", "store_password", "-keypass:env", "key_password", "-file", str(csr)],
                env={**os.environ, "store_password": values["store_password"],
                     "key_password": values["key_password"]},
                capture_output=True, timeout=30, check=False,
            )
            self.assertEqual(0, verified.returncode, "disposable private key could not create CSR")
            self.assertIn("CERTIFICATE REQUEST", csr.read_text(encoding="ascii"))

    def test_pr_ci_verifies_both_release_schemes_below_minimum_sdk(self) -> None:
        verify_step = WORKFLOW.split(
            "- name: Verify ephemeral signed release smoke APK", 1,
        )[1].split("- name:", 1)[0]
        self.assertIn(
            "verify --verbose --print-certs --min-sdk-version 23",
            verify_step,
        )
        self.assertIn("Verified using v1 scheme (JAR signing): true", verify_step)
        self.assertIn("Verified using v2 scheme (APK Signature Scheme v2): true", verify_step)

    def test_local_sequence_defaults_to_utc_time_slot(self) -> None:
        self.assertIn("rawBuildSequenceEnv", GRADLE)
        self.assertIn("java.time.Instant.now().epochSecond % 86400", GRADLE)
        self.assertIn("intdiv(10) + 1", GRADLE)
        self.assertIn(
            "'SIMPLEOFFICE_BUILD_SEQUENCE must be 1..9999'", GRADLE
        )
        self.assertIn("daysSinceEpoch * 10000L + buildSequence", GRADLE)

    def test_time_slot_range_and_monotonicity(self) -> None:
        def slot(seconds_of_day: int) -> int:
            return seconds_of_day // 10 + 1

        self.assertEqual(1, slot(0))
        self.assertEqual(8640, slot(86399))
        for seconds in (0, 9, 10, 43200, 86390, 86399):
            self.assertGreaterEqual(slot(seconds), 1)
            self.assertLessEqual(slot(seconds), 9999)
        self.assertLess(slot(100), slot(200))
        self.assertEqual(slot(100), slot(109))
        epoch_days = 2123
        self.assertLess(
            epoch_days * 10000 + slot(100), epoch_days * 10000 + slot(200)
        )
        self.assertLess(
            epoch_days * 10000 + 8640, (epoch_days + 1) * 10000 + 1
        )

    def test_readme_documents_release_signing_path(self) -> None:
        self.assertIn("## Release signing", README)
        self.assertIn("outside the repository", README)
        self.assertIn("Back it up securely", README)
        self.assertIn("~/.gradle/gradle.properties", README)
        for key in PROPERTY_KEYS + ENV_KEYS:
            self.assertIn(key, README)
        self.assertIn("gradle assembleRelease", README)
        self.assertIn("apksigner verify --verbose --print-certs --min-sdk-version 23", README)
        self.assertIn("SHA-256", README)
        self.assertIn("uninstalling it once", README)
        self.assertIn("same release certificate plus a higher `versionCode`", README)
        self.assertIn("development-only", README)
        self.assertIn("Working copies of the signing material live in GitHub Secrets", README)
        self.assertIn("feature-branch dispatches are refused", README)
        self.assertIn("explicit sequence always wins", README)
        self.assertIn("without a complete release signing configuration", README)
        self.assertIn("skips v1 when v2 is present", README)

    def test_signed_release_is_restricted_to_main_or_main_ancestor_version_tags(self) -> None:
        self.assertIn(
            "if: github.ref == 'refs/heads/main' || (github.ref_type == 'tag'",
            RELEASE_WORKFLOW,
        )
        self.assertIn("git merge-base --is-ancestor", RELEASE_WORKFLOW)
        self.assertIn("refs/remotes/origin/main", RELEASE_WORKFLOW)
        self.assertIn('"$GITHUB_REF_NAME" != "v$version"', RELEASE_WORKFLOW)
        self.assertIn("fetch-depth: 0", RELEASE_WORKFLOW)

    def test_dispatch_has_no_user_inputs_and_only_main_builds_sms_variant(self) -> None:
        triggers = RELEASE_WORKFLOW.split("permissions:", 1)[0]
        self.assertIn("workflow_dispatch:", triggers)
        self.assertNotIn("inputs:", triggers)
        self.assertIn("github.ref == 'refs/heads/main'", RELEASE_WORKFLOW)
        self.assertIn("SIMPLEOFFICE_ANDROID_DEVICE_SMS", RELEASE_WORKFLOW)
        self.assertIn("-SMS-IMPORT.apk", RELEASE_WORKFLOW)
        self.assertIn("The SMS-read variant is not a tag or standard distribution artifact.", RELEASE_WORKFLOW)

    def test_release_secrets_are_scoped_and_not_written_to_github_env(self) -> None:
        self.assertIn(
            "ANDROID_RELEASE_KEYSTORE_BASE64: ${{ secrets.ANDROID_RELEASE_KEYSTORE_BASE64 }}",
            RELEASE_WORKFLOW,
        )
        self.assertIn(
            "SIMPLEOFFICE_RELEASE_KEYSTORE_PASSWORD: ${{ secrets.ANDROID_RELEASE_KEYSTORE_PASSWORD }}",
            RELEASE_WORKFLOW,
        )
        self.assertIn(
            "SIMPLEOFFICE_RELEASE_KEY_PASSWORD: ${{ secrets.ANDROID_RELEASE_KEY_PASSWORD }}",
            RELEASE_WORKFLOW,
        )
        build_step = RELEASE_WORKFLOW.split("- name: Build signed release APK", 1)[1].split(
            "- name:", 1,
        )[0]
        self.assertIn(
            "SIMPLEOFFICE_RELEASE_KEYSTORE_PASSWORD: ${{ secrets.ANDROID_RELEASE_KEYSTORE_PASSWORD }}",
            build_step,
        )
        self.assertIn(
            "SIMPLEOFFICE_RELEASE_KEY_PASSWORD: ${{ secrets.ANDROID_RELEASE_KEY_PASSWORD }}",
            build_step,
        )
        self.assertNotIn("SIMPLEOFFICE_RELEASE_KEYSTORE_PASSWORD=${{ secrets.", RELEASE_WORKFLOW)
        self.assertNotIn("SIMPLEOFFICE_RELEASE_KEY_PASSWORD=${{ secrets.", RELEASE_WORKFLOW)
        self.assertNotIn("ANDROID_RELEASE_KEYSTORE_BASE64 }}\" | base64", RELEASE_WORKFLOW)
        verify_step = RELEASE_WORKFLOW.split(
            "- name: Verify release signature, fingerprint and ABI", 1,
        )[1].split("- name:", 1)[0]
        self.assertIn(
            "verify --verbose --print-certs --min-sdk-version 23",
            verify_step,
        )

    def test_provisioning_precedes_keystore_and_validation_follows_cleanup(self) -> None:
        steps = [line.strip().removeprefix("- name: ") for line in RELEASE_WORKFLOW.splitlines()
                 if line.strip().startswith("- name: ")]
        restore = steps.index("Restore release keystore from secrets")
        self.assertLess(steps.index("Install pinned Android OCR native build tools"), restore)
        self.assertEqual(["Restore release keystore from secrets", "Build signed release APK",
                          "Scrub release keystore from the runner"], steps[restore:restore + 3])
        self.assertLess(restore + 2, steps.index("Verify release signature, fingerprint and ABI"))

    def test_debug_tests_run_without_release_signing_material(self) -> None:
        name = "- name: Run debug unit tests before signing"
        restore = "- name: Restore release keystore from secrets"
        self.assertIn(name, RELEASE_WORKFLOW)
        self.assertLess(RELEASE_WORKFLOW.index(name), RELEASE_WORKFLOW.index(restore))
        debug_step = RELEASE_WORKFLOW.split(name, 1)[1].split("- name:", 1)[0]
        self.assertIn("working-directory: android/apk", debug_step)
        self.assertIn("run: gradle --no-daemon testDebugUnitTest\n", debug_step)
        self.assertNotIn("continue-on-error:", debug_step)
        self.assertNotIn("if:", debug_step)
        self.assertNotIn("secrets.", debug_step)
        for key in ENV_KEYS + ("ANDROID_RELEASE_KEYSTORE_BASE64",):
            self.assertNotIn(key, debug_step)
        build_step = RELEASE_WORKFLOW.split("- name: Build signed release APK", 1)[1].split("- name:", 1)[0]
        self.assertIn("run: gradle --no-daemon --no-build-cache --no-configuration-cache assembleRelease\n", build_step)
        self.assertNotIn("testDebugUnitTest", build_step)

    def test_signed_build_does_not_share_gradle_cache_state(self) -> None:
        setup_step = RELEASE_WORKFLOW.split("gradle/actions/setup-gradle@", 1)[1].split(
            "\n      - ", 1,
        )[0]
        self.assertIn("cache-disabled: true", setup_step)
        self.assertNotIn("cache-encryption-key:", setup_step)

    def test_onnx_release_dependency_is_isolated_and_artifact_is_bound(self) -> None:
        workflow = Path(".github/workflows/android-piper-onnx-dependency.yml").read_text(encoding="utf-8")
        producer = RELEASE_WORKFLOW.split("  piper-onnx-dependency:", 1)[1].split("  release:", 1)[0]
        self.assertIn("uses: ./.github/workflows/android-piper-onnx-dependency.yml", producer)
        self.assertIn("contents: read", producer)
        self.assertNotIn("secrets:", producer)
        self.assertIn("publish_input: ${{ !(github.workflow == 'Android APK release (signed)'", producer)
        self.assertIn("github.event_name == 'workflow_dispatch'", producer)
        self.assertIn("github.ref == 'refs/heads/main'", producer)
        self.assertIn("needs: [native-wheels, android-ssh-wheels, piper-onnx-dependency]", RELEASE_WORKFLOW)
        self.assertNotIn("secrets.", workflow)
        self.assertNotIn("pull_request", workflow)
        self.assertNotIn("restore-keys", workflow)
        self.assertNotIn("piper-onnx-test-v1", workflow)
        self.assertNotIn("SIMPLEOFFICE_ANDROID_PIPER_ONNX_TEST_CACHE", workflow)
        self.assertIn("git merge-base --is-ancestor", workflow)
        self.assertIn('[[ "$(git rev-parse HEAD)" == "$GITHUB_SHA" ]]', workflow)
        self.assertIn("piper-onnx-release-v1-${{ runner.os }}-e7fb945e402205f6db858d65bb78d2bdb0812317b383976c9e3bceb4862c73f1-", workflow)
        self.assertIn("hashFiles('tools/fetch_android_piper_onnx.sh')", workflow)
        self.assertIn("branches: [main]", workflow)
        self.assertIn("'simpleoffice-piper-release-onnx-v1'", workflow)
        self.assertIn("cancel-in-progress: false", workflow)
        self.assertIn("simpleoffice-piper-onnx-noop-{0}", workflow)
        save = workflow.split("- name: Save verified default-branch dependency cache before job exit", 1)[1].split("- name:", 1)[0]
        self.assertIn("github.ref == 'refs/heads/main'", save)
        self.assertIn("steps.restore.outputs.cache-hit != 'true'", save)
        self.assertIn("steps.restore.outputs.cache-primary-key", save)
        self.assertIn("actions/cache/save@", save)
        self.assertIn('bash tools/fetch_android_piper_onnx.sh "$output" --release-cache "$cache"', workflow)
        self.assertLess(workflow.index("Acquire and verify the exact ONNX release input"),
                        workflow.index("Save verified default-branch dependency cache"))
        self.assertIn("artifact_id: ${{ steps.upload.outputs.artifact-id }}", workflow)
        self.assertIn("artifact_digest: ${{ steps.upload.outputs.artifact-digest }}", workflow)
        self.assertIn("name: android-piper-onnx-release-input-${{ github.sha }}-${{ github.run_attempt }}", workflow)
        self.assertIn("overwrite: false", workflow)
        self.assertIn("if-no-files-found: error", workflow)
        download = RELEASE_WORKFLOW.split("- name: Download exact current-run Piper input artifact before signing", 1)[1].split("- name:", 1)[0]
        self.assertIn("artifact-ids: ${{ needs.piper-onnx-dependency.outputs.artifact_id }}", download)
        self.assertIn("digest-mismatch: error", download)
        for option in ("github-token:", "run-id:", "repository:", "name:", "pattern:"):
            self.assertNotIn(option, download)
        self.assertIn("SIMPLEOFFICE_ANDROID_DEVICE_SMS == '0'", download)
        self.assertIn("PIPER_ARTIFACT_DIGEST: ${{ needs.piper-onnx-dependency.outputs.artifact_digest }}", RELEASE_WORKFLOW)
        stage = RELEASE_WORKFLOW.split("- name: Stage ordinary release media before restoring the signing key", 1)[1].split("- name:", 1)[0]
        self.assertIn("SIMPLEOFFICE_ANDROID_DEVICE_SMS == '0'", stage)
        self.assertIn("SIMPLEOFFICE_ANDROID_PIPER_ONNX_RELEASE_INPUT:", stage)
        self.assertNotIn("SIMPLEOFFICE_ANDROID_PIPER_ONNX_TEST_CACHE", RELEASE_WORKFLOW)
        self.assertLess(RELEASE_WORKFLOW.index("Download exact current-run Piper input artifact before signing"),
                        RELEASE_WORKFLOW.index("Stage ordinary release media before restoring the signing key"))
        self.assertLess(RELEASE_WORKFLOW.index("Stage ordinary release media before restoring the signing key"),
                        RELEASE_WORKFLOW.index("Restore release keystore from secrets"))

    @unittest.skipUnless(os.name == "posix" and shutil.which("bash"), "POSIX workflow shell fixture required")
    def test_release_onnx_cache_restore_hit_and_miss_agree_before_acquire(self) -> None:
        workflow = Path(".github/workflows/android-piper-onnx-dependency.yml").read_text(encoding="utf-8")
        step = workflow.split("- name: Acquire and verify the exact ONNX release input", 1)[1].split("- name:", 1)[0]
        block = textwrap.dedent(step.split("run: |\n", 1)[1])
        for hit, exists, expected in (("true", False, False), ("false", True, False),
                                      ("", True, False), ("true", True, True), ("false", False, True)):
            with self.subTest(hit=hit, exists=exists), tempfile.TemporaryDirectory() as name:
                root = Path(name)
                cache = root / "simpleoffice-piper-onnx-release-cache-v1"
                if exists:
                    cache.mkdir()
                tools = root / "tools"
                tools.mkdir()
                (tools / "fetch_android_piper_onnx.sh").write_text(
                    'set -eu\n[[ "$2" == --release-cache ]]\nprintf invoked > "$RUNNER_TEMP/trace"\n',
                    encoding="utf-8",
                )
                result = subprocess.run(
                    ["bash", "-c", block], cwd=root,
                    env={**os.environ, "RUNNER_TEMP": str(root), "ONNX_CACHE_HIT": hit},
                    capture_output=True, text=True, timeout=5,
                )
                self.assertEqual(expected, result.returncode == 0, result.stderr)
                self.assertEqual(expected, (root / "trace").exists())

    def test_project_release_collects_signed_android_artifact(self) -> None:
        self.assertIn("android-apk-release.yml", PROJECT_RELEASE_WORKFLOW)
        self.assertIn("steps.runs.outputs.android_apk_release", PROJECT_RELEASE_WORKFLOW)


if __name__ == "__main__":
    unittest.main()
