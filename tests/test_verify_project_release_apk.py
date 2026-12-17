"""Keep the APK update signature gate strict across Android Build Tools output."""
import unittest

from tools.verify_project_release_apk import verify_signer_output


CERT = "a" * 64
V1 = "Verified using v1 scheme (JAR signing): true"
V2 = "Verified using v2 scheme (APK Signature Scheme v2): true"
COUNT = "Number of signers: 1"


def proof(prefix="Signer #1", cert=CERT, headers=(V1, V2, COUNT), extra=()):
    return "\n".join((*headers, f"{prefix} certificate SHA-256 digest: {cert}", *extra))


class AndroidPreviewSignerTests(unittest.TestCase):
    def test_build_tools_36_and_37_report_same_update_signer(self):
        for prefix in ("Signer #1", "V2 Signer:"):
            with self.subTest(prefix=prefix):
                self.assertIsNone(verify_signer_output(proof(prefix), CERT))

    def test_wrong_cert_and_unknown_signer_labels_fail_for_both_schemes(self):
        for case in (
            proof("V2 Signer:", "b" * 64),
            proof("Source Stamp Signer"),
            proof("V3 Signer:"),
            proof("V2 Signer:", CERT + "e"),
        ):
            with self.subTest(case=case):
                with self.assertRaises(ValueError):
                    verify_signer_output(case, CERT)

    def test_missing_scheme_count_or_ambiguous_signer_fails(self):
        for case in (
            proof(headers=(V2, COUNT)),
            proof(headers=(V1, COUNT)),
            proof(headers=(V1, V2)),
            proof(headers=(V1, V2, "Number of signers: 2")),
            proof(extra=(f"V2 Signer: certificate SHA-256 digest: {CERT}",)),
            proof(extra=(f"V3 Signer: certificate SHA-256 digest: {CERT}",)),
        ):
            with self.subTest(case=case):
                with self.assertRaises(ValueError):
                    verify_signer_output(case, CERT)


class AndroidVerifiedMetadataTests(unittest.TestCase):
    def setUp(self):
        import hashlib
        import tempfile
        from pathlib import Path

        from tools.verify_project_release_apk import SIGNED_ARTIFACT

        fixture = tempfile.TemporaryDirectory()
        self.addCleanup(fixture.cleanup)
        self.root = Path(fixture.name)
        artifact = self.root / "run-42" / SIGNED_ARTIFACT
        artifact.mkdir(parents=True)
        self.apk = artifact / "SimpleOffice4Me-Android-arm64-RELEASE-20261217-42.apk"
        self.original = b"synthetic signed artifact"
        self.digest = hashlib.sha256(self.original).hexdigest()
        self.apk.write_bytes(self.original)
        self.apk.with_name(self.apk.name + ".sha256").write_text(
            f"{self.digest}  {self.apk.name}\n", encoding="ascii",
        )
        self.badging = ("package: name='de.simpleoffice4me.android' versionCode='42'\n"
                        "native-code: 'arm64-v8a'\n")
        self.argv = ["verify_project_release_apk", "--root", str(self.root), "--run-id", "42",
                     "--apksigner", "apksigner", "--aapt", "aapt", "--fingerprint", CERT]

    def test_every_cli_mode_rejects_bytes_changed_during_sdk_verification(self):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        from unittest.mock import patch

        from tools.verify_project_release_apk import main

        def sdk(args):
            if args[0] == "apksigner":
                return proof()
            if args[2] == "badging":
                return self.badging
            self.assertEqual("permissions", args[2])
            self.apk.write_bytes(b"different bytes after signature check")
            return ""

        for flags in ([], ["--version-code-only"], ["--preview-source", "e" * 40]):
            with self.subTest(flags=flags):
                self.apk.write_bytes(self.original)
                out, err = io.StringIO(), io.StringIO()
                with (patch("sys.argv", self.argv + flags), redirect_stdout(out), redirect_stderr(err),
                      patch("tools.verify_project_release_apk.run_tool", side_effect=sdk)):
                    with self.assertRaises(SystemExit) as result:
                        main()
                self.assertEqual(1, result.exception.code)
                self.assertEqual("", out.getvalue())
                self.assertIn("changed during verification", err.getvalue())
                self.assertEqual(b"different bytes after signature check", self.apk.read_bytes())

    def test_version_and_preview_use_the_already_validated_badging(self):
        import io
        import json
        from contextlib import redirect_stdout
        from unittest.mock import patch

        from tools.verify_project_release_apk import main

        for flags in (["--version-code-only"], ["--preview-source", "e" * 40]):
            with self.subTest(flags=flags):
                out = io.StringIO()
                other_badging = self.badging.replace("versionCode='42'", "versionCode='99'")
                with (patch("sys.argv", self.argv + flags), redirect_stdout(out),
                      patch("tools.verify_project_release_apk.run_tool",
                            side_effect=[proof(), self.badging, "", other_badging]) as calls):
                    main()
                if flags[0] == "--version-code-only":
                    self.assertEqual("42", out.getvalue().strip())
                else:
                    metadata = json.loads(out.getvalue())
                    self.assertEqual((42, self.digest), (metadata["version_code"], metadata["sha256"]))
                self.assertEqual(3, calls.call_count)

    def test_preview_descriptor_checks_digest_from_verification(self):
        from tools.verify_project_release_apk import preview_metadata

        self.assertEqual(self.digest, preview_metadata(
            self.apk, self.badging, "e" * 40, verified_digest=self.digest,
        )["sha256"])
        self.apk.write_bytes(b"changed after verification")
        with self.assertRaisesRegex(ValueError, "changed during metadata generation"):
            preview_metadata(self.apk, self.badging, "e" * 40, verified_digest=self.digest)

    def test_all_release_modes_require_exactly_arm64(self):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        from unittest.mock import patch

        from tools.verify_project_release_apk import main

        package = self.badging.splitlines()[0] + "\n"
        for abi in ("", "native-code: 'x86_64'\n",
                    "native-code: 'arm64-v8a' 'x86_64'\n",
                    "native-code: 'arm64-v8a'\nnative-code: 'arm64-v8a'\n"):
            for flags in ([], ["--version-code-only"], ["--preview-source", "e" * 40]):
                with self.subTest(abi=abi, flags=flags):
                    out, err = io.StringIO(), io.StringIO()
                    with (patch("sys.argv", self.argv + flags), redirect_stdout(out), redirect_stderr(err),
                          patch("tools.verify_project_release_apk.run_tool",
                                side_effect=[proof(), package + abi, ""])):
                        with self.assertRaises(SystemExit) as result:
                            main()
                    self.assertEqual(1, result.exception.code)
                    self.assertEqual("", out.getvalue())
                    self.assertIn("exactly ARM64", err.getvalue())
        with (patch("sys.argv", self.argv), redirect_stdout(io.StringIO()) as out,
              patch("tools.verify_project_release_apk.run_tool", side_effect=[proof(), self.badging, ""])):
            main()
        self.assertIn("Verified exactly one standard Android APK", out.getvalue())
