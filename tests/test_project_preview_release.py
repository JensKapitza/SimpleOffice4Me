"""Contracts for opt-in project previews (no actual publishing in tests)."""
import subprocess
import unittest
from pathlib import Path

from tools.verify_project_release_apk import release_version_code

WORKFLOWS = Path(".github/workflows")
PREVIEW = (WORKFLOWS / "project-preview-release.yml").read_text(encoding="utf-8")
SIGNED = (WORKFLOWS / "android-apk-release.yml").read_text(encoding="utf-8")


class ProjectPreviewReleaseTests(unittest.TestCase):
    def test_android_version_code_is_from_verified_artifact(self):
        actual = "package: name='de.simpleoffice4me.android' versionCode='25390020' versionName='1.20261214.20'"
        self.assertEqual(25390020, release_version_code(actual + "\n"))
        for bad in (
            actual.replace("25390020", "0"),
            actual.replace("25390020", "2100000001"),
            actual + "\n" + actual,
            actual.replace("versionCode", "other"),
            actual + " versionCode='25390021'",
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                release_version_code(bad)
        self.assertIn("--version-code-only", PREVIEW)
        self.assertIn('Android versionCode (aus signiertem APK-Manifest): %s', PREVIEW)

    def test_create_requires_pinned_preview_ref_and_main_ancestry(self):
        self.assertIn("on:\n  create:", PREVIEW)
        self.assertIn('github.event.ref_type == \'branch\'', PREVIEW)
        self.assertIn('[[ "$GITHUB_REF" == "refs/heads/preview-release/$GITHUB_SHA" ]]', PREVIEW)
        self.assertIn('git merge-base --is-ancestor "$GITHUB_SHA" refs/remotes/origin/main', PREVIEW)
        self.assertIn("needs: verify-source\n    uses: ./.github/workflows/android-apk-release.yml", PREVIEW)
        self.assertIn('"$GITHUB_WORKFLOW" == "Project preview release"', SIGNED)
        self.assertIn('"$GITHUB_REF_NAME" != "v$version"', SIGNED)

    def test_all_platform_builds_must_succeed_on_same_sha(self):
        self.assertIn("desktop-build android-apk-build server-deb-build docker-build", PREVIEW)
        self.assertIn('.headSha == $sha and .status == "completed" and .conclusion == "success"', PREVIEW)
        for platform in ("windows-installer", "linux-appimage-installable",
                         "desktop-macos-x64", "desktop-macos-arm64", "server-deb-ci"):
            self.assertIn(platform, PREVIEW)
        self.assertIn("for arch in amd64 arm64", PREVIEW)
        self.assertIn("tools.verify_project_release_apk", PREVIEW)
        self.assertNotIn("simpleoffice4me-android-installable", PREVIEW)
        self.assertNotIn("SMS-IMPORT.apk", PREVIEW)

    def test_validated_sbom_is_included_before_the_release_checksums(self):
        sbom = PREVIEW.index("Generate and validate the preview SBOM")
        checksums = PREVIEW.index("Record the immutable container digest")
        section = PREVIEW[sbom:checksums]
        self.assertIn("tools/generate_sbom.py", section)
        self.assertIn("for kind in json xml", section)
        self.assertIn("sha256sum --check --status", section)
        self.assertIn("--fail-on-errors", section)
        self.assertIn("release-files/SimpleOffice4Me-Preview-sbom.cdx.", section)

    def test_publishing_is_separate_and_requires_complete_preview(self):
        collect, publish = PREVIEW.split("  publish:\n", 1)
        self.assertNotIn("contents: write", collect)
        self.assertIn("contents: write", publish)
        self.assertIn("group: simpleoffice4me-preview-publication", publish)
        self.assertIn("cancel-in-progress: false", publish)
        self.assertNotIn("github.sha", publish.split("permissions:", 1)[0])
        self.assertNotIn("secrets.", publish)
        self.assertIn("sha256sum --strict --check SHA256SUMS", publish)
        self.assertIn("--verify-tag --draft --prerelease --latest=false", publish)
        self.assertLess(publish.index("gh release upload"), publish.index('[[ "$wanted" == "$actual" ]]'))
        self.assertLess(publish.index('[[ "$wanted" == "$actual" ]]'), publish.index("gh release edit"))
        self.assertIn("--draft=false --prerelease --latest=false", publish)

    def test_main_guard_rejects_mismatched_ref(self):
        guard = PREVIEW.split("      - name: Require an exact main commit", 1)[1]
        import re
        import textwrap
        inline = textwrap.dedent(guard.split("run: |\n", 1)[1].split("\n\n  signed-android:", 1)[0])
        code = inline[: inline.index("git fetch")]
        self.assertTrue(re.search(r"GITHUB_SHA", code))
        sha = "a" * 40
        for ref, expected in (("refs/heads/preview-release/" + sha, True),
                              ("refs/heads/preview-release/" + "b" * 40, False),
                              ("refs/tags/v3.0.0", False)):
            with self.subTest(ref=ref):
                result = subprocess.run(["bash", "-c", code], env={"GITHUB_SHA": sha, "GITHUB_REF": ref},
                                        capture_output=True, timeout=5, check=False)
                self.assertEqual(expected, result.returncode == 0)
