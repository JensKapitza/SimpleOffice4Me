"""Fail closed if the release payload contains anything but the signed standard APK."""

import argparse
import hashlib
import hmac
import json
from pathlib import Path
import re
import subprocess


SIGNED_ARTIFACT = "simpleoffice4me-android-release-signed"
RELEASE_NAME = re.compile(r"SimpleOffice4Me-Android-arm64-RELEASE-[0-9]{8}-[0-9]+\.apk")
PACKAGE = "de.simpleoffice4me.android"
SIGNER_LINE = re.compile(r"(?:Signer #[0-9]+|V2 Signer:) certificate SHA-256 digest: ([0-9a-f]{64})", re.IGNORECASE)
BLOCKED_PERMISSION = re.compile(r"android\.permission\.[A-Z_]*(?:SMS|MMS|WAP_PUSH)\b")


def run_tool(args: list[str]) -> str:
    try:
        return subprocess.run(
            args, check=True, capture_output=True, text=True, timeout=120
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("Android SDK could not verify the release APK") from exc


def verify_signer_output(proof: str, expected_fingerprint: str) -> None:
    """Check both schemes and the sole signer across SDK 36/37 output formats."""
    lines = proof.splitlines()
    signer_counts = [line for line in lines if line.startswith("Number of signers:")]
    cert_lines = [line.strip() for line in lines if " certificate sha-256 digest:" in line.lower()]
    signer = SIGNER_LINE.fullmatch(cert_lines[0]) if len(cert_lines) == 1 else None
    if ("Verified using v1 scheme (JAR signing): true" not in lines
            or "Verified using v2 scheme (APK Signature Scheme v2): true" not in lines):
        raise ValueError("Prepared Android APK must verify using both v1 and v2 signatures")
    if signer_counts != ["Number of signers: 1"] or signer is None:
        raise ValueError("Android SDK did not report exactly one APK release signer")
    if not hmac.compare_digest(signer[1].lower(), expected_fingerprint):
        raise ValueError("Prepared Android APK is not signed with the approved update certificate")


def verify_release_abi(badging: str) -> None:
    """Require the actual APK architecture to match the standard ARM64 asset."""
    abis = [line.rstrip() for line in badging.splitlines() if line.startswith("native-code:")]
    if abis != ["native-code: 'arm64-v8a'"]:
        raise ValueError("Verified Android release does not declare exactly ARM64")


def _verified_release_apk(
    root: Path, run_id: str, apksigner: str, aapt: str, signer: str,
) -> tuple[Path, str, str]:
    expected_fingerprint = signer.replace(":", "").lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected_fingerprint):
        raise ValueError("Invalid trusted Android release certificate fingerprint")
    if not re.fullmatch(r"[1-9][0-9]{0,20}", run_id):
        raise ValueError("Invalid signed Android release run ID")
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Missing or invalid prepared release directory")
    root = root.resolve()
    approved = root / f"run-{run_id}" / SIGNED_ARTIFACT
    if approved.resolve() != approved or not approved.is_dir():
        raise ValueError("Missing or invalid standard Android release artifact")
    candidates = []
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError("Prepared release must not contain symlinks")
        if path.suffix.casefold() == ".apk":
            candidates.append(path)
    if len(candidates) != 1:
        raise ValueError("Prepared release must contain exactly one Android APK")
    apk, = candidates
    if apk.parent != approved or not apk.is_file() or not RELEASE_NAME.fullmatch(apk.name):
        raise ValueError("Prepared Android APK is not the standard signed release variant")
    checksum = apk.with_name(apk.name + ".sha256")
    if not checksum.is_file() or checksum.stat().st_size > 512:
        raise ValueError("Missing or invalid Android APK SHA-256 sidecar")
    # The signing workflow writes the path relative to its checkout; the
    # artifact download flattens that directory. Accept only the known literal
    # prefix or the basename, never resolve a filename from the sidecar.
    digest = re.fullmatch(
        r"([0-9a-f]{64})  (?:artifacts/android/)?" + re.escape(apk.name) + r"\n?",
        checksum.read_text(encoding="ascii"),
    )
    with apk.open("rb") as file:
        actual_digest = hashlib.file_digest(file, "sha256").hexdigest()
    if not digest or not hmac.compare_digest(digest[1], actual_digest):
        raise ValueError("Prepared Android APK checksum does not match signed artifact")

    # Match the producer's v1/v2 verification contract, including API 23
    # so apksigner actually exercises the v1 signature of this minSdk 24 APK.
    proof = run_tool([apksigner, "verify", "--verbose", "--print-certs", "--min-sdk-version", "23", str(apk)])
    verify_signer_output(proof, expected_fingerprint)
    badging = run_tool([aapt, "dump", "badging", str(apk)])
    identity = re.findall(r"^package: name='([^']+)'", badging, re.MULTILINE)
    if identity != [PACKAGE] or re.search(r"^application-debuggable\b", badging, re.MULTILINE):
        raise ValueError("Unexpected package ID or debuggable APK in prepared release")
    verify_release_abi(badging)
    permissions = run_tool([aapt, "dump", "permissions", str(apk)])
    if BLOCKED_PERMISSION.search(permissions):
        raise ValueError("Standard release APK must not request SMS or MMS permissions")
    # All SDK checks must describe the same bytes as the checked sidecar.
    with apk.open("rb") as file:
        final_digest = hashlib.file_digest(file, "sha256").hexdigest()
    if not hmac.compare_digest(actual_digest, final_digest):
        raise ValueError("Prepared Android APK changed during verification")
    return apk, badging, actual_digest


def check_release_apk(root: Path, run_id: str, apksigner: str, aapt: str, signer: str) -> Path:
    """Verify the release payload and retain the existing path-only interface."""
    return _verified_release_apk(root, run_id, apksigner, aapt, signer)[0]


def release_version_code(badging: str) -> int:
    """Read the Android updater's numeric version from the verified APK."""
    package_lines = re.findall(r"^package: [^\r\n]+", badging, re.MULTILINE)
    if len(package_lines) != 1:
        raise ValueError("Missing or ambiguous Android package information")
    versions = re.findall(r"\bversionCode='([1-9][0-9]{0,9})'", package_lines[0])
    if len(versions) != 1 or int(versions[0]) > 2_100_000_000:
        raise ValueError("Missing or unsupported Android APK versionCode")
    return int(versions[0])


def preview_metadata(
    apk: Path, badging: str, commit: str, *, verified_digest: str | None = None,
) -> dict[str, int | str]:
    """Describe the exact verified preview APK; this does not publish an update."""
    if not re.fullmatch(r"[a-f0-9]{40}", commit) or not RELEASE_NAME.fullmatch(apk.name):
        raise ValueError("Invalid Android preview source or asset")
    verify_release_abi(badging)
    with apk.open("rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()
    if verified_digest is not None and not hmac.compare_digest(verified_digest, digest):
        raise ValueError("Prepared Android APK changed during metadata generation")
    return {
        "schema": 1,
        "channel": "preview",
        "version_code": release_version_code(badging),
        "app_id": PACKAGE,
        "abi": "arm64-v8a",
        "asset": apk.name,
        "sha256": digest,
        "commit": commit,
        "tag": "preview-" + commit[:12],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--apksigner", required=True)
    parser.add_argument("--aapt", required=True)
    parser.add_argument("--fingerprint", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--version-code-only", action="store_true")
    mode.add_argument("--preview-source", metavar="COMMIT")
    args = parser.parse_args()
    try:
        apk, badging, digest = _verified_release_apk(
            args.root, args.run_id, args.apksigner, args.aapt, args.fingerprint,
        )
        if args.version_code_only or args.preview_source is not None:
            if args.preview_source is None:
                print(release_version_code(badging))
            else:
                metadata = preview_metadata(apk, badging, args.preview_source, verified_digest=digest)
                print(json.dumps(metadata, sort_keys=True))
            return
    except (ValueError, OSError) as exc:
        parser.exit(1, f"Android release validation failed: {exc}\n")
    print("Verified exactly one standard Android APK signed with the approved update certificate.")


if __name__ == "__main__":
    main()
