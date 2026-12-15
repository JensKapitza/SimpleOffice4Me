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
