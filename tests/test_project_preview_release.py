"""Contracts for opt-in project previews (no actual publishing in tests)."""
import subprocess
import unittest
from pathlib import Path

from tools.verify_project_release_apk import VerifiedReleaseApk, preview_metadata, release_version_code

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
        self.assertIn('--preview-source "$GITHUB_SHA"', PREVIEW)
        self.assertIn('Android versionCode (aus signiertem APK-Manifest): %s', PREVIEW)

    def test_preview_descriptor_names_the_exact_verified_apk(self):
        import hashlib
        import tempfile

        source = "e" * 40
        apk_bytes = b"synthetic APK, never published"
        badging = ("package: name='de.simpleoffice4me.android' versionCode='25390020'\n"
                   "native-code: 'arm64-v8a'\n")
        with tempfile.TemporaryDirectory() as work:
            apk = Path(work, "SimpleOffice4Me-Android-arm64-RELEASE-20261216-1.apk")
            apk.write_bytes(apk_bytes)
            digest = hashlib.sha256(apk_bytes).hexdigest()
            self.assertEqual(preview_metadata(VerifiedReleaseApk(apk, digest, badging), source), {
                "schema": 1, "channel": "preview", "version_code": 25390020,
                "app_id": "de.simpleoffice4me.android", "abi": "arm64-v8a",
                "asset": apk.name, "sha256": hashlib.sha256(apk_bytes).hexdigest(),
                "commit": source, "tag": "preview-eeeeeeeeeeee",
            })
            for manifest, commit in ((badging, source[:12]), (badging.replace("arm64-v8a", "x86_64"), source),
                                     (badging.replace("arm64-v8a'", "arm64-v8a' 'x86_64'"), source),
                                     (badging.replace("25390020", "0"), source)):
                with self.subTest(manifest=manifest, commit=commit), self.assertRaises(ValueError):
                    preview_metadata(VerifiedReleaseApk(apk, digest, manifest), commit)

    def test_preview_cli_does_not_emit_metadata_for_unapproved_signer_or_bytes(self):
        import hashlib
        import io
        import json
        import tempfile
        from contextlib import redirect_stderr, redirect_stdout
        from unittest.mock import patch

        from tools.verify_project_release_apk import main

        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            artifact = root / "run-42" / "simpleoffice4me-android-release-signed"
            artifact.mkdir(parents=True)
            apk = artifact / "SimpleOffice4Me-Android-arm64-RELEASE-20261216-42.apk"
            apk.write_bytes(b"synthetic APK input")
            digest = hashlib.sha256(apk.read_bytes()).hexdigest()
            receipt = apk.with_name(apk.name + ".sha256")
            argv = ["verify_project_release_apk", "--root", str(root), "--run-id", "42",
                    "--apksigner", "apksigner", "--aapt", "aapt", "--fingerprint", "a" * 64,
                    "--preview-source", "e" * 40]
            badging = ("package: name='de.simpleoffice4me.android' versionCode='25390020'\n"
                       "native-code: 'arm64-v8a' \n")

            def sdk(argv):
                if argv[0] == "apksigner":
                    return ("Verified using v1 scheme (JAR signing): true\n"
                            "Verified using v2 scheme (APK Signature Scheme v2): true\n"
                            f"Number of signers: 1\nSigner #1 certificate SHA-256 digest: {signer}")
                if argv[:3] == ["aapt", "dump", "badging"]:
                    return badging
                if argv[:3] == ["aapt", "dump", "permissions"]:
                    if name == "staging changed during inspection":
                        apk.write_bytes(b"synthetic staging file changed")
                    return permissions
                self.fail(f"unexpected synthetic SDK call: {argv[:3]}")

            for name, apk_hash, signer, permissions, accepted in (
                ("verified", digest, "a" * 64, "", True),
                ("changed bytes", "c" * 64, "a" * 64, "", False),
                ("wrong signer", digest, "b" * 64, "", False),
                ("sensitive permission", digest, "a" * 64, "android.permission.READ_SMS", False),
                ("staging changed during inspection", digest, "a" * 64, "", False),
            ):
                with self.subTest(case=name):
                    apk.write_bytes(b"synthetic APK input")
                    receipt.write_text(f"{apk_hash}  {apk.name}\n", encoding="ascii")
                    out = io.StringIO()
                    with (patch("sys.argv", argv), redirect_stdout(out), redirect_stderr(io.StringIO()),
                          patch("tools.verify_project_release_apk.run_tool", side_effect=sdk) as calls):
                        if accepted:
                            main()
                            result = json.loads(out.getvalue())
                            self.assertEqual((25390020, digest, apk.name),
                                             (result["version_code"], result["sha256"], result["asset"]))
                            self.assertEqual(1, sum(call.args[0][:3] == ["aapt", "dump", "badging"]
                                                    for call in calls.call_args_list))
                        else:
                            with self.assertRaises(SystemExit) as result:
                                main()
                            self.assertEqual(1, result.exception.code)
                            self.assertEqual("", out.getvalue())
                            if name == "changed bytes":
                                calls.assert_not_called()

    def test_descriptor_is_bound_to_the_copy_before_the_publish_gate(self):
        collect, publish = PREVIEW.split("\n  publish:\n", 1)
        self.assertIn('metadata="release-files/Android-Preview.json"', collect)
        self.assertLess(collect.index("--preview-source"), collect.index("cp -- \"staged/android"))
        self.assertLess(collect.index("$(jq -er '.sha256 | strings'"), collect.index("sha256sum -- * > SHA256SUMS"))
        self.assertLess(publish.index("test -s Android-Preview.json"), publish.index("gh release create"))

    def test_android_collector_rejects_changed_staging_or_copied_bytes(self):
        import hashlib
        import json
        import os
        import shutil
        import sys
        import tempfile
        import textwrap

        if shutil.which("jq") is None:
            self.skipTest("jq required to exercise the exact release shell")
        section = PREVIEW.split("          artifact=simpleoffice4me-android-release-signed\n", 1)[1]
        shell = textwrap.dedent("          artifact=simpleoffice4me-android-release-signed\n"
                                + section.split("\n\n      - uses:", 1)[0])
        prologue = """set -euo pipefail
gh() {
  [[ "$1 $2" == "run download" && "$6" == "--dir" ]]
  mkdir -p "$7"
  command cp -- "$FIXTURE" "$FIXTURE.sha256" "$7/"
  for source in SimpleOffice4Me-Android-FFmpeg-source.tar SimpleOffice4Me-Android-FFmpeg-source.SHA256SUMS \
                SimpleOffice4Me-Android-Piper-source.tar.gz SimpleOffice4Me-Android-Piper-source.json \
                SimpleOffice4Me-Android-native-media.cdx.json; do
    printf 'synthetic %s' "$source" > "$7/$source"
  done
}
bash() {
  [[ "$1" == tools/android_signed_media_evidence.sh && "$2" == verify ]]
  [[ "$3" == "$4/"* && -s "$3" && -d "$5" && -s "$6" ]]
  [[ "$CASE" != "source failure" ]]
  printf verified > "$RUNNER_TEMP/source-verification"
}
cp() {
  command cp "$@"
  if [[ "$CASE" == "changed copy" || ( "$CASE" == "changed source copy" && "${@: -1}" == *source.tar ) ||
        ( "$CASE" == "changed sbom copy" && "${@: -1}" == *native-media.cdx.json ) ]]; then
    printf changed > "${@: -1}"
  fi
}
"""
        fixture_bytes = b"synthetic release bytes"
        digest = hashlib.sha256(fixture_bytes).hexdigest()
        name = "SimpleOffice4Me-Android-arm64-RELEASE-20261216-42.apk"
        repo = str(Path.cwd())
        for case in ("unchanged", "changed staging", "changed copy", "source failure", "changed source copy", "changed sbom copy"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as work:
                root = Path(work)
                (root / "release-files").mkdir()
                sdk = root / "sdk" / "build-tools" / "36.0.0"
                sdk.mkdir(parents=True)
                fixture = root / name
                fixture.write_bytes(fixture_bytes)
                Path(str(fixture) + ".sha256").write_text(f"{digest}  {name}\n")
                signer = sdk / "apksigner"
                signer.write_text("#!/bin/sh\n"
                    "printf '%s\\n' 'Verified using v1 scheme (JAR signing): true' "
                    "'Verified using v2 scheme (APK Signature Scheme v2): true' "
                    "'Number of signers: 1' "
                    f"'Signer #1 certificate SHA-256 digest: {'a' * 64}'\n")
                aapt = sdk / "aapt"
                aapt.write_text("#!/bin/sh\n"
                    'case "$2" in\n'
                    "badging) printf \"%s\\n\" \"package: name='de.simpleoffice4me.android' versionCode='25390020'\" "
                    "\"native-code: 'arm64-v8a'\" ;;\n"
                    'permissions) if [ "$CASE" = "changed staging" ]; then printf changed > "$3"; fi; printf "synthetic ordinary permissions\\n" ;;\n'
                    "*) exit 1 ;; esac\n")
                signer.chmod(0o700)
                aapt.chmod(0o700)
                env = {**os.environ, "PYTHONPATH": repo, "PATH": str(Path(sys.executable).parent)
                       + os.pathsep + os.environ["PATH"], "FIXTURE": str(fixture), "CASE": case,
                       "GITHUB_RUN_ID": "42", "GITHUB_SHA": "e" * 40, "GITHUB_ENV": str(root / "env"),
                       "ANDROID_HOME": str(root / "sdk"), "SIMPLEOFFICE_RELEASE_FINGERPRINT_SHA256": "a" * 64,
                       "GITHUB_WORKSPACE": repo, "RUNNER_TEMP": str(root)}
                result = subprocess.run(["bash", "-c", prologue + shell], cwd=root, env=env,
                                        capture_output=True, timeout=10)
                if case == "unchanged":
                    self.assertEqual(0, result.returncode, result.stderr)
                    descriptor = json.loads((root / "release-files/Android-Preview.json").read_text())
                    self.assertEqual(digest, descriptor["sha256"])
                    self.assertEqual(fixture_bytes, (root / "release-files" / name).read_bytes())
                    self.assertTrue((root / "source-verification").exists())
                    sources = list((root / "release-files").glob("SimpleOffice4Me-Android-*-source.*"))
                    self.assertEqual(4, len(sources))
                    for source in sources:
                        self.assertEqual("synthetic " + source.name, source.read_text())
                else:
                    self.assertNotEqual(0, result.returncode, result.stdout)
                    if case in {"changed staging", "changed copy", "source failure"}:
                        self.assertFalse((root / "source-verification").exists())
                    if case == "changed staging":
                        self.assertFalse((root / "release-files" / name).exists())
                        self.assertEqual(b"", (root / "release-files/Android-Preview.json").read_bytes())

    def test_linux_piper_seed_pair_collection_uses_the_same_desktop_run(self):
        import os
        import tempfile
        import textwrap

        collect, publish = PREVIEW.split("\n  publish:\n", 1)
        section = collect.split("          # Collect the paired seed inventory", 1)[1]
        shell = textwrap.dedent("          # Collect the paired seed inventory" + section.split(
            '          download_one "$desktop_build" simpleoffice4me-linux-deb-installable', 1)[0])
        prologue = """set -euo pipefail
        gh() {
          [[ "$1 $2 $3 $4 $5 $6" == "run download 43 --name simpleoffice4me-linux-piper-seed-sbom --dir" ]]
          mkdir -p "$7"
          printf json > "$7/linux-piper-seed.cdx.json"
          if [[ "$CASE" != missing ]]; then printf xml > "$7/linux-piper-seed.cdx.xml"; fi
          if [[ "$CASE" == extra ]]; then printf extra > "$7/extra"; fi
          if [[ "$CASE" == symlink ]]; then rm "$7/linux-piper-seed.cdx.xml"; ln -s linux-piper-seed.cdx.json "$7/linux-piper-seed.cdx.xml"; fi
        }
        cp() {
          command cp "$@"
          if [[ "$CASE" == changed ]]; then printf altered > "${@: -1}"; fi
        }
        mkdir -p release-files
        """
        for case in ("valid", "missing", "extra", "symlink", "changed"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as work:
                root = Path(work)
                env = {**os.environ, "desktop_build": "43", "CASE": case}
                result = subprocess.run(["bash", "-c", textwrap.dedent(prologue) + shell], cwd=root,
                                        env=env, capture_output=True, timeout=10)
                if case == "valid":
                    self.assertEqual(0, result.returncode, result.stderr)
                    for kind in ("json", "xml"):
                        path = root / "release-files" / f"SimpleOffice4Me-Linux-x86_64-piper-seed.cdx.{kind}"
                        self.assertEqual(kind, path.read_text())
                else:
                    self.assertNotEqual(0, result.returncode)
        self.assertIn('download_one "$desktop_build" simpleoffice4me-linux-appimage-installable', collect)
        self.assertIn('--artifact release-files/SimpleOffice4Me-Linux-x86_64.AppImage --revision "$GITHUB_SHA"', collect)
        self.assertLess(collect.index("tools.desktop_piper_seed_sbom --verify-pair"), collect.index("sha256sum -- * > SHA256SUMS"))
        self.assertLess(collect.index("tools.desktop_piper_seed_sbom --verify-pair"),
                        collect.index('seed_asset="release-files/SimpleOffice4Me-Linux-x86_64-piper-seed.cdx.$kind"'))
        self.assertLess(publish.index("# Both seed SBOMs"), publish.index("gh release create"))

    def test_linux_piper_seed_checksum_gate_rejects_missing_or_changed_assets(self):
        import os
        import tempfile
        import textwrap

        section = PREVIEW.split("          # Both seed SBOMs", 1)[1]
        shell = textwrap.dedent("          # Both seed SBOMs" + section.split("          require_current_audit()", 1)[0])
        for case in ("valid", "missing xml", "missing checksum", "changed json"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as work:
                root = Path(work)
                for kind in ("json", "xml"):
                    (root / f"SimpleOffice4Me-Linux-x86_64-piper-seed.cdx.{kind}").write_text(kind)
                result = subprocess.run(["bash", "-c", "sha256sum -- * > SHA256SUMS"], cwd=root,
                                        capture_output=True, timeout=10)
                self.assertEqual(0, result.returncode)
                if case == "missing xml":
                    (root / "SimpleOffice4Me-Linux-x86_64-piper-seed.cdx.xml").unlink()
                elif case == "missing checksum":
                    checksums = root / "SHA256SUMS"
                    checksums.write_text("\n".join(line for line in checksums.read_text().splitlines() if not line.endswith(".xml")) + "\n")
                elif case == "changed json":
                    (root / "SimpleOffice4Me-Linux-x86_64-piper-seed.cdx.json").write_text("changed")
                result = subprocess.run(["bash", "-c", "set -euo pipefail\n" + shell + "\nsha256sum --strict --check SHA256SUMS"],
                                        cwd=root, env=os.environ.copy(), capture_output=True, timeout=10)
                self.assertEqual(case == "valid", result.returncode == 0, result.stderr)

    def test_create_requires_pinned_preview_ref_and_main_ancestry(self):
        self.assertIn("on:\n  create:\n  workflow_dispatch:", PREVIEW)
        trigger = PREVIEW.split("permissions:", 1)[0]
        self.assertNotIn("inputs:", trigger)
        self.assertNotIn("inputs.publish", PREVIEW)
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

    def test_artifact_collection_handles_real_windows_installer_name(self):
        import os
        import tempfile
        import textwrap

        section = PREVIEW.split("      - name: Collect only known distribution artifacts", 1)[1]
        shell = section.split("run: |\n", 1)[1].split('          download_one "$desktop_build"', 1)[0]
        script = textwrap.dedent(shell) + '''
gh() {
  [[ "$1 $2" == "run download" && "$6" == "--dir" ]] || return 2
  mkdir -p -- "$7"
  printf sample > "$7/$TEST_FILENAME"
  if [[ "${TEST_DUPLICATE_SOURCE-}" == 1 ]]; then
    printf another > "$7/another.exe"
  fi
}
download_one 123 "$TEST_ARTIFACT" "*.exe" ""
'''
        cases = (
            ("simpleoffice4me-windows-installer", "SimpleOffice4Me Setup 3.0.0.exe", "",
             "SimpleOffice4Me-Setup-3.0.0.exe", False),
            ("simpleoffice4me-windows-portable", "SimpleOffice4Me 3.0.0.exe", "",
             "SimpleOffice4Me-3.0.0.exe", False),
            ("simpleoffice4me-linux-appimage-installable", "unexpected space.exe", "", "", False),
            ("simpleoffice4me-windows-installer", "unsafe; name.exe", "", "", False),
            ("simpleoffice4me-windows-installer", "unsafe\tname.exe", "", "", False),
            ("simpleoffice4me-windows-installer", "SimpleOffice4Me Setup 3.0.0.exe", "1", "", False),
            ("simpleoffice4me-windows-installer", "SimpleOffice4Me Setup 3.0.0.exe", "", "", True),
        )
        for artifact, filename, duplicates, expected, existing in cases:
            with self.subTest(artifact=artifact, filename=filename, duplicates=duplicates, existing=existing):
                with tempfile.TemporaryDirectory() as temp:
                    output = Path(temp, "release-files")
                    if existing:
                        output.mkdir()
                        Path(output, "SimpleOffice4Me-Setup-3.0.0.exe").write_bytes(b"keep")
                    env = {**os.environ, "TEST_ARTIFACT": artifact, "TEST_FILENAME": filename,
                           "TEST_DUPLICATE_SOURCE": duplicates}
                    run = subprocess.run(["bash", "-c", script], cwd=temp, env=env, timeout=5,
                                         capture_output=True, check=False)
                    self.assertEqual(bool(expected), run.returncode == 0, run.stderr)
                    if expected:
                        self.assertEqual(b"sample", Path(output, expected).read_bytes())
                    elif existing:
                        self.assertEqual(b"keep", Path(output, "SimpleOffice4Me-Setup-3.0.0.exe").read_bytes())
                    else:
                        self.assertEqual([], list(output.iterdir()))

    def test_container_digest_requires_both_exact_source_configs(self):
        import json
        import os
        import shutil
        import tempfile
        import textwrap

        if shutil.which("jq") is None:
            self.skipTest("jq required to exercise the exact release shell")
        section = PREVIEW.split("      - name: Record the immutable container digest", 1)[1]
        inline = textwrap.dedent(section.split("run: |\n", 1)[1].split("\n\n      - uses:", 1)[0])
        code = inline[: inline.index("{\n")] + 'printf "%s\\n" "$digest"'
        source = "e" * 40
        index_digest = "sha256:" + "1" * 64
        children = {"amd64": "sha256:" + "2" * 64, "arm64": "sha256:" + "3" * 64}
        registry = "ghcr.io/example/project"
        index = {"digest": index_digest, "manifests": [
            {"digest": digest, "platform": {"os": "linux", "architecture": arch}}
            for arch, digest in children.items()
        ]}
        expected = {
            registry + ":sha-" + source[:7]: index,
            **{registry + "@" + digest: {
                "os": "linux", "architecture": arch,
                "config": {"Labels": {"org.opencontainers.image.revision": source}},
            } for arch, digest in children.items()},
        }
        with tempfile.TemporaryDirectory() as temp:
            fake = Path(temp, "docker")
            fake.write_text(
                "#!/usr/bin/env python3\nimport json, os, sys\n"
                "print(json.dumps(json.loads(os.environ['FAKE_REGISTRY'])[sys.argv[-1]]))\n",
                encoding="utf-8",
            )
            fake.chmod(0o700)
            cases = (
                ("both exact", None, True),
                ("stale arm64", {"os": "linux", "architecture": "arm64", "config": {
                    "Labels": {"org.opencontainers.image.revision": source[:7] + "f" * 33},
                }}, False),
                ("missing amd64 revision", {"os": "linux", "architecture": "amd64", "config": {}}, False),
                ("ambiguous index", {"digest": index_digest, "manifests": [
                    *index["manifests"], index["manifests"][0],
                ]}, False),
            )
            for label, change, accepted in cases:
                with self.subTest(case=label):
                    responses = expected.copy()
                    if label == "stale arm64":
                        responses[registry + "@" + children["arm64"]] = change
                    elif label == "missing amd64 revision":
                        responses[registry + "@" + children["amd64"]] = change
                    elif label == "ambiguous index":
                        responses[registry + ":sha-" + source[:7]] = change
                    env = {**os.environ, "PATH": temp + os.pathsep + os.environ["PATH"],
                           "GH_REPO": "Example/Project", "GITHUB_SHA": source,
                           "FAKE_REGISTRY": json.dumps(responses)}
                    result = subprocess.run(["bash", "-c", code], env=env, timeout=10,
                                            capture_output=True, text=True, check=False)
                    self.assertEqual(accepted, result.returncode == 0, result.stderr)
                    self.assertEqual(index_digest if accepted else "", result.stdout.strip())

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
        collect, publish = PREVIEW.split("\n  publish:\n", 1)
        self.assertNotIn("contents: write", collect)
        self.assertIn("contents: write", publish)
        self.assertIn("if: github.event_name == 'create' && github.event.ref_type == 'branch'", publish)
        self.assertNotIn("workflow_dispatch", publish)
        self.assertIn("group: simpleoffice4me-preview-publication", publish)
        self.assertIn("cancel-in-progress: false", publish)
        self.assertNotIn("github.sha", publish.split("permissions:", 1)[0])
        self.assertNotIn("secrets.", publish)
        self.assertIn("sha256sum --strict --check SHA256SUMS", publish)
        self.assertIn("--verify-tag --draft --prerelease --latest=false", publish)
        self.assertLess(publish.index("gh release upload"), publish.index('[[ "$wanted" == "$actual" ]]'))
        self.assertLess(publish.index('[[ "$wanted" == "$actual" ]]'), publish.index("gh release edit"))
        self.assertIn("--draft=false --prerelease --latest=false", publish)

    def test_source_and_publish_guards(self):
        import textwrap

        source = PREVIEW.split("      - name: Require an exact main commit", 1)[1]
        source_code = textwrap.dedent(source.split("run: |\n", 1)[1].split("git fetch", 1)[0])
        publish = PREVIEW.split("      - name: Publish only a complete non-latest prerelease", 1)[1]
        publish_code = textwrap.dedent(publish.split("run: |\n", 1)[1].split('          tag="preview-', 1)[0])
        sha = "a" * 40
        main = "refs/heads/main"
        pinned = "refs/heads/preview-release/" + sha
        cases = (
            ("create", pinned, sha, "", True, True),
            ("create", "refs/heads/preview-release/" + "b" * 40, sha, "", False, False),
            ("create", main, sha, "", False, False),
            ("workflow_dispatch", main, sha, "false", True, False),
            ("workflow_dispatch", main, sha, "true", True, False),
            ("workflow_dispatch", main, sha, "", True, False),
            ("workflow_dispatch", pinned, sha, "true", False, False),
            ("workflow_dispatch", "refs/heads/feat/project-preview-release", sha, "true", False, False),
            ("workflow_dispatch", "refs/tags/v1", sha, "true", False, False),
            ("workflow_dispatch", main, "123", "true", False, False),
            ("push", main, sha, "true", False, False),
        )
        for event, ref, commit, flag, verify_ok, publish_ok in cases:
            env = {"GITHUB_EVENT_NAME": event, "GITHUB_REF": ref, "GITHUB_SHA": commit,
                   "PREVIEW_PUBLISH": flag}
            for code, expected in ((source_code, verify_ok), (publish_code, publish_ok)):
                with self.subTest(event=event, ref=ref, sha=commit, publish=flag, expected=expected):
                    result = subprocess.run(["bash", "-c", code], env=env, capture_output=True,
                                            timeout=5, check=False)
                    self.assertEqual(expected, result.returncode == 0, result.stderr)

    def test_preview_never_selects_sms_import(self):
        import textwrap

        self.assertIn(
            "SIMPLEOFFICE_ANDROID_DEVICE_SMS: ${{ github.workflow == 'Android APK release (signed)'"
            " && github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main'"
            " && '1' || '0' }}",
            SIGNED,
        )
        self.assertIn("env.SIMPLEOFFICE_ANDROID_DEVICE_SMS == '1' && 'simpleoffice4me-android-release-signed-sms-import'", SIGNED)
        guard = SIGNED.split('          if [[ "$SIMPLEOFFICE_ANDROID_DEVICE_SMS" == 1 &&', 1)[1]
        code = "set -euo pipefail\n" + textwrap.dedent(
            '          if [[ "$SIMPLEOFFICE_ANDROID_DEVICE_SMS" == 1 &&' + guard.split("          git fetch", 1)[0]
        )
        main = "refs/heads/main"
        pinned = "refs/heads/preview-release/" + "a" * 40
        cases = (
            ("workflow_dispatch", main, "Android APK release (signed)", "1", True),
            ("workflow_dispatch", main, "Project preview release", "1", False),
            ("workflow_dispatch", main, "Project preview release", "0", True),
            ("create", pinned, "Project preview release", "0", True),
            ("create", pinned, "Project preview release", "1", False),
            ("workflow_dispatch", "refs/heads/feature", "Android APK release (signed)", "1", False),
            ("push", main, "Android APK release (signed)", "1", False),
        )
        for event, ref, workflow, flag, expected in cases:
            with self.subTest(event=event, ref=ref, workflow=workflow, sms=flag):
                result = subprocess.run(
                    ["bash", "-c", code],
                    env={"GITHUB_EVENT_NAME": event, "GITHUB_REF": ref, "GITHUB_WORKFLOW": workflow,
                         "SIMPLEOFFICE_ANDROID_DEVICE_SMS": flag},
                    capture_output=True, timeout=5, check=False,
                )
                self.assertEqual(expected, result.returncode == 0, result.stderr)
