from __future__ import annotations
import io
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zipfile
from tools import android_ffmpeg_release_sources as release_sources
from tools.android_ffmpeg_release_sources import BUNDLE, FIXED_FILES, RECEIPT, ZIP_NOTICE, digest, stage, verify


class Tests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.apk = self.root / "fake-fixture.apk"
        self.upstream = self.source / "ffmpeg-8.0.1.tar.xz"
        self.upstream.write_bytes(b"fixture of a pinned source tar")
        for name in (*FIXED_FILES, self.upstream.name + ".asc"):
            (self.source / name).write_bytes(b"fixture notice")
        (self.source / "SHA256SUMS").write_text(f"{digest(self.upstream)}  {self.upstream.name}\n", encoding="ascii")
        with zipfile.ZipFile(self.apk, "w") as archive:
            for name in ("SHA256SUMS", "COPYING.LGPLv2.1", "LICENSE.md"):
                archive.writestr(ZIP_NOTICE + name, (self.source / name).read_bytes())
        self.out = self.root / "dist"
        self.out.mkdir()
        self.checkout = self.root / "trusted-checkout"
        (self.checkout / "tools").mkdir(parents=True)
        for name in ("build_android_ffmpeg.sh", "stage_android_ffmpeg_jnilibs.sh"):
            shutil.copyfile(self.source / name, self.checkout / "tools" / name)

    def test_packages_only_known_inputs_and_checks_both_files(self):
        (self.source / "not-for-release").write_bytes(b"not an input")
        paths = stage(self.apk, self.source, self.out)
        with patch("tools.android_ffmpeg_release_sources.verify_upstream_signature") as check:
            self.assertEqual(paths, verify(self.apk, self.out, trusted_checkout=self.checkout))
            check.assert_called_once()
        with tarfile.open(paths[0]) as archive:
            self.assertEqual(set(archive.getnames()), set((*FIXED_FILES, self.upstream.name, self.upstream.name + ".asc")))

    def test_missing_source_signature_fails_before_output(self):
        (self.source / (self.upstream.name + ".asc")).unlink()
        with self.assertRaises(ValueError):
            stage(self.apk, self.source, self.out)
        self.assertFalse(list(self.out.iterdir()))

    def test_different_source_bytes_fail_before_output(self):
        self.upstream.write_bytes(b"different package")
        with self.assertRaises(ValueError):
            stage(self.apk, self.source, self.out)
        self.assertFalse(list(self.out.iterdir()))

    def test_different_notice_from_apk_fails_before_output(self):
        (self.source / "LICENSE.md").write_bytes(b"different notice")
        with self.assertRaises(ValueError):
            stage(self.apk, self.source, self.out)
        self.assertFalse(list(self.out.iterdir()))

    def test_stage_rejects_source_changes_during_copy(self):
        addfile = tarfile.TarFile.addfile
        for name in (self.upstream.name, "SHA256SUMS", "COPYING.LGPLv2.1", "LICENSE.md"):
            with self.subTest(member=name):
                path = self.source / name
                original = path.read_bytes()

                def change_during_copy(archive, info, stream):
                    if info.name == name:
                        path.write_bytes(b"X" * len(original))
                    return addfile(archive, info, stream)

                try:
                    with patch.object(tarfile.TarFile, "addfile", change_during_copy):
                        with self.assertRaisesRegex(ValueError, "changed while preparing"):
                            stage(self.apk, self.source, self.out)
                    self.assertFalse(list(self.out.iterdir()))
                finally:
                    path.write_bytes(original)
                    for artifact in self.out.iterdir():
                        artifact.unlink()

    def test_stage_rechecks_member_size_when_opened(self):
        target = self.source / "signer.asc"
        original = target.read_bytes()
        open_archive = tarfile.open
        for size in (0, 1024**2, 1024**2 + 1):
            with self.subTest(size=size):
                def change_before_copy(path, mode, **kwargs):
                    if mode == "x":
                        with target.open("wb") as stream:
                            stream.truncate(size)
                    return open_archive(path, mode, **kwargs)

                try:
                    with patch.object(tarfile, "open", change_before_copy):
                        if size == 1024**2:
                            self.assertEqual((self.out / BUNDLE, self.out / RECEIPT),
                                             stage(self.apk, self.source, self.out))
                        else:
                            with self.assertRaisesRegex(ValueError, "invalid or oversized"):
                                stage(self.apk, self.source, self.out)
                            self.assertFalse(list(self.out.iterdir()))
                finally:
                    target.write_bytes(original)
                    for artifact in self.out.iterdir():
                        artifact.unlink()

    def test_stage_rejects_replaced_symlink(self):
        target = self.source / "signer.asc"
        outside = self.root / "outside"
        outside.write_bytes(b"not a staged file")
        replacement = self.source / "replacement"
        try:
            replacement.symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation unavailable")
        open_archive = tarfile.open

        def replace_before_copy(path, mode, **kwargs):
            if mode == "x":
                replacement.replace(target)
            return open_archive(path, mode, **kwargs)

        with patch.object(tarfile, "open", replace_before_copy):
            with self.assertRaises((OSError, ValueError)):
                stage(self.apk, self.source, self.out)
        self.assertFalse(list(self.out.iterdir()))
        self.assertEqual(outside.read_bytes(), b"not a staged file")

    @unittest.skipUnless(hasattr(os, "mkfifo") and hasattr(os, "O_NONBLOCK"), "POSIX FIFO required")
    def test_stage_rejects_replaced_fifo_without_writer(self):
        script = """
import os, sys, tarfile
from pathlib import Path
from unittest.mock import patch
from tools.android_ffmpeg_release_sources import stage
apk, source, output = map(Path, sys.argv[1:])
open_archive = tarfile.open

def replace_before_copy(path, mode, **kwargs):
    if mode == "x":
        target = source / "signer.asc"
        target.unlink()
        os.mkfifo(target)
    return open_archive(path, mode, **kwargs)

with patch.object(tarfile, "open", replace_before_copy):
    try:
        stage(apk, source, output)
    except (OSError, ValueError):
        sys.exit(0 if not list(output.iterdir()) else 2)
sys.exit(1)
"""
        result = subprocess.run([sys.executable, "-c", script, str(self.apk), str(self.source), str(self.out)],
                                capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))

    def test_staged_archive_tamper_is_rejected(self):
        stage(self.apk, self.source, self.out)
        (self.out / BUNDLE).write_bytes(b"not this archive")
        with self.assertRaises(ValueError):
            verify(self.apk, self.out, trusted_checkout=self.checkout)

    def test_different_apk_digest_is_rejected(self):
        stage(self.apk, self.source, self.out)
        other = self.root / self.apk.name
        with other.open("ab") as stream:
            stream.write(b"altered")
        with self.assertRaises(ValueError):
            verify(other, self.out, trusted_checkout=self.checkout)

    def test_collector_rejects_artifacts_changed_during_signature_check(self):
        bundle, receipt = stage(self.apk, self.source, self.out)
        for path in (self.apk, bundle, receipt):
            with self.subTest(artifact=path.name):
                original = path.read_bytes()

                def change_artifact(*args):
                    # Even a new matching receipt must not bless changed bytes.
                    with path.open("ab") as stream:
                        stream.write(b"changed during verification")
                    if path != receipt:
                        receipt.write_text(f"{digest(self.apk)}  {self.apk.name}\n{digest(bundle)}  {bundle.name}\n",
                                           encoding="ascii")

                original_receipt = receipt.read_bytes()
                try:
                    with patch("tools.android_ffmpeg_release_sources.verify_upstream_signature",
                               side_effect=change_artifact) as check:
                        with self.assertRaisesRegex(ValueError, "changed during verification"):
                            verify(self.apk, self.out, trusted_checkout=self.checkout)
                        check.assert_called_once()
                finally:
                    path.write_bytes(original)
                    receipt.write_bytes(original_receipt)

    def test_existing_receipt_is_not_overwritten(self):
        existing = self.out / RECEIPT
        existing.write_text("already exists")
        with self.assertRaises(ValueError):
            stage(self.apk, self.source, self.out)
        self.assertEqual(existing.read_text(), "already exists")
        self.assertFalse((self.out / BUNDLE).exists())

    def test_cleanup_if_second_attachment_cannot_be_committed(self):
        import os
        link = os.link

        def accept_only_bundle(src, dst):
            if dst.name == RECEIPT:
                raise PermissionError("test-only failure")
            return link(src, dst)

        with patch("tools.android_ffmpeg_release_sources.os.link", side_effect=accept_only_bundle):
            with self.assertRaises(PermissionError):
                stage(self.apk, self.source, self.out)
        self.assertFalse(list(self.out.iterdir()))

    def test_source_bundle_from_different_fixture_fails_even_with_current_file_hashes(self):
        bundle, receipt = stage(self.apk, self.source, self.out)
        with tarfile.open(bundle, "r:") as archive:
            contents = {m.name: archive.extractfile(m).read() for m in archive}
        contents[self.upstream.name] = b"corresponding source from another build fixture"
        with tarfile.open(bundle, "w", format=tarfile.USTAR_FORMAT) as archive:
            for name, raw in contents.items():
                member = tarfile.TarInfo(name)
                member.size = len(raw)
                archive.addfile(member, io.BytesIO(raw))
        receipt.write_text(f"{digest(self.apk)}  {self.apk.name}\n{digest(bundle)}  {bundle.name}\n", encoding="ascii")
        with self.assertRaisesRegex(ValueError, "Archived FFmpeg source differs"):
            verify(self.apk, self.out, trusted_checkout=self.checkout)

    def test_collector_requires_recipes_from_the_trusted_build(self):
        for name in ("build_android_ffmpeg.sh", "stage_android_ffmpeg_jnilibs.sh"):
            with self.subTest(recipe=name):
                output = self.root / name
                output.mkdir()
                source_recipe = self.source / name
                normal = source_recipe.read_bytes()
                source_recipe.write_bytes(b"recipe from a different build")
                try:
                    stage(self.apk, self.source, output)
                finally:
                    source_recipe.write_bytes(normal)
                with self.assertRaisesRegex(ValueError, "recipe differs from the trusted checkout"):
                    verify(self.apk, output, trusted_checkout=self.checkout)

    @unittest.skipUnless(shutil.which("gpg"), "local GnuPG required for signature integration test")
    def test_collector_checks_detached_signature_and_trusted_fingerprint(self):
        signing_home = self.root / "fixture-signing"
        signing_home.mkdir(mode=0o700)
        args = ["gpg", "--no-options", "--homedir", str(signing_home), "--batch", "--no-tty"]
        self.addCleanup(subprocess.run, ["gpgconf", "--homedir", str(signing_home), "--kill", "gpg-agent"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)

        def gpg(*options):
            try:
                return subprocess.run([*args, *options], check=True, capture_output=True, timeout=30).stdout
            except subprocess.CalledProcessError as exc:
                if b"agent_genkey failed: No agent running" in exc.stderr:
                    self.skipTest("test environment cannot start a disposable GnuPG signing agent")
                raise

        identity = "Synthetic source release fixture"
        gpg("--pinentry-mode", "loopback", "--passphrase", "",
            "--quick-generate-key", identity, "ed25519", "sign", "0")
        keys = gpg("--with-colons", "--fingerprint", identity)
        fingerprint = next(line.split(b":")[9] for line in keys.splitlines() if line.startswith(b"fpr:"))
        (self.source / "signer.asc").write_bytes(gpg("--armor", "--export", identity))
        detached = self.source / (self.upstream.name + ".asc")
        # setUp already created a dummy signature. Do not have batch GnuPG
        # try to overwrite it; only replace the fixture after signing succeeds.
        signature = gpg("--pinentry-mode", "loopback", "--passphrase", "", "--armor",
                        "--output", "-", "--detach-sign", str(self.upstream))
        self.assertTrue(signature.startswith(b"-----BEGIN PGP SIGNATURE-----"))
        detached.write_bytes(signature)
        builder = self.source / "build_android_ffmpeg.sh"
        trusted_builder = self.checkout / "tools" / builder.name

        def build(label, pin):
            output = self.root / label
            output.mkdir()
            builder.write_bytes(b"fingerprint=" + pin + b"\n")
            shutil.copyfile(builder, trusted_builder)
            return output, stage(self.apk, self.source, output)

        output, bundle = build("valid", fingerprint)
        self.assertEqual(bundle, verify(self.apk, output, trusted_checkout=self.checkout))
        output, _ = build("untrusted", b"F" * 40)
        with self.assertRaisesRegex(ValueError, "does not match the signing fingerprint"):
            verify(self.apk, output, trusted_checkout=self.checkout)
        detached.write_bytes(b"missing detached signature contents")
        output, _ = build("invalid", fingerprint)
        with self.assertRaisesRegex(ValueError, "detached signature could not be verified"):
            verify(self.apk, output, trusted_checkout=self.checkout)

    def test_collector_requires_one_validsig_from_the_pinned_key(self):
        pin = b"A" * 40
        recipe = self.source / "build_android_ffmpeg.sh"
        recipe.write_bytes(b"fingerprint=" + pin + b"\n")
        shutil.copyfile(recipe, self.checkout / "tools" / recipe.name)
        staged = stage(self.apk, self.source, self.out)
        for actual, expected in ((pin, True), (b"B" * 40, False)):
            with self.subTest(matches=expected), patch(
                "tools.android_ffmpeg_release_sources.subprocess.run",
                side_effect=[None, subprocess.CompletedProcess([], 0, stdout=b"[GNUPG:] VALIDSIG " + actual + b" 0\n")],
            ) as calls:
                if expected:
                    self.assertEqual(staged, verify(self.apk, self.out, trusted_checkout=self.checkout))
                else:
                    with self.assertRaisesRegex(ValueError, "does not match the signing fingerprint"):
                        verify(self.apk, self.out, trusted_checkout=self.checkout)
                self.assertIn("--no-auto-key-retrieve", calls.call_args.args[0])
                self.assertNotEqual(calls.call_args.args[0][3], str(Path.home() / ".gnupg"))

    @unittest.skipUnless(shutil.which("gpg"), "local GnuPG required for signature integration test")
    def test_collector_rejects_malformed_key_with_consistent_apk_and_receipt(self):
        recipe = self.source / "build_android_ffmpeg.sh"
        recipe.write_bytes(b"fingerprint=" + b"F" * 40 + b"\n")
        shutil.copyfile(recipe, self.checkout / "tools" / recipe.name)
        stage(self.apk, self.source, self.out)
        with self.assertRaisesRegex(ValueError, "detached signature could not be verified"):
            verify(self.apk, self.out, trusted_checkout=self.checkout)

    def test_stage_rejects_notice_growth_after_path_validation(self):
        original_regular = release_sources.regular
        for name, limit, read_call in (("SHA256SUMS", 256, 1), ("LICENSE.md", 1024**2, 2),
                                       ("COPYING.LGPLv2.1", 1024**2, 2)):
            with self.subTest(notice=name):
                target = self.source / name
                original = target.read_bytes()
                calls = 0

                def grow_after_check(path, maximum):
                    nonlocal calls
                    result = original_regular(path, maximum)
                    if path == target:
                        calls += 1
                        if calls == read_call:
                            with target.open("ab") as stream:
                                stream.truncate(limit + 1)
                    return result

                try:
                    with patch.object(release_sources, "regular", grow_after_check):
                        with self.assertRaisesRegex(ValueError, "invalid or oversized"):
                            stage(self.apk, self.source, self.out)
                    self.assertFalse(list(self.out.iterdir()))
                finally:
                    target.write_bytes(original)

    @unittest.skipUnless(hasattr(os, "mkfifo") and hasattr(os, "O_NONBLOCK"), "POSIX FIFO required")
    def test_stage_rejects_fifo_before_reading_checksum(self):
        script = """
import os, sys
from pathlib import Path
from unittest.mock import patch
from tools import android_ffmpeg_release_sources as sources
apk, source, output = map(Path, sys.argv[1:])
regular = sources.regular

def replace_after_check(path, limit):
    result = regular(path, limit)
    if path == source / "SHA256SUMS":
        path.unlink()
        os.mkfifo(path)
    return result

with patch.object(sources, "regular", replace_after_check):
    try:
        sources.stage(apk, source, output)
    except (OSError, ValueError):
        sys.exit(0 if not list(output.iterdir()) else 2)
sys.exit(1)
"""
        result = subprocess.run([sys.executable, "-c", script, str(self.apk), str(self.source), str(self.out)],
                                capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))

    def test_stage_regular_notice_at_size_limit(self):
        target = self.source / "LICENSE.md"
        target.write_bytes(b"x" * (1024**2))
        with zipfile.ZipFile(self.apk, "w") as archive:
            for name in ("SHA256SUMS", "COPYING.LGPLv2.1", "LICENSE.md"):
                archive.writestr(ZIP_NOTICE + name, (self.source / name).read_bytes())
        self.assertEqual((self.out / BUNDLE, self.out / RECEIPT), stage(self.apk, self.source, self.out))
        with tarfile.open(self.out / BUNDLE) as archive:
            self.assertEqual(target.read_bytes(), archive.extractfile("LICENSE.md").read())

    def test_collector_rejects_receipt_replaced_after_path_check(self):
        _, receipt = stage(self.apk, self.source, self.out)
        original = receipt.read_bytes()
        outside = self.root / "outside-receipt"
        outside.write_bytes(original)
        probe = self.root / "link-probe"
        try:
            probe.symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation unavailable")
        probe.unlink()
        regular = release_sources.regular
        for replace_at in (1, 2):
            with self.subTest(read=replace_at):
                calls = 0

                def replace_after_check(path, limit):
                    nonlocal calls
                    result = regular(path, limit)
                    if path == receipt:
                        calls += 1
                        if calls == replace_at:
                            receipt.unlink()
                            receipt.symlink_to(outside)
                    return result

                try:
                    with patch.object(release_sources, "regular", replace_after_check), patch.object(
                        release_sources, "verify_upstream_signature"
                    ) as signature:
                        with self.assertRaises((OSError, ValueError)):
                            verify(self.apk, self.out, trusted_checkout=self.checkout)
                        self.assertEqual(replace_at - 1, signature.call_count)
                    self.assertEqual(original, outside.read_bytes())
                finally:
                    receipt.unlink()
                    receipt.write_bytes(original)

    def test_collector_rechecks_receipt_size_after_path_check(self):
        _, receipt = stage(self.apk, self.source, self.out)
        original = receipt.read_bytes()
        regular = release_sources.regular
        for replace_at in (1, 2):
            with self.subTest(read=replace_at):
                calls = 0

                def grow_after_check(path, limit):
                    nonlocal calls
                    result = regular(path, limit)
                    if path == receipt:
                        calls += 1
                        if calls == replace_at:
                            with receipt.open("ab") as stream:
                                stream.truncate(513)
                    return result

                try:
                    with patch.object(release_sources, "regular", grow_after_check), patch.object(
                        release_sources, "verify_upstream_signature"
                    ) as signature:
                        with self.assertRaisesRegex(ValueError, "invalid or oversized"):
                            verify(self.apk, self.out, trusted_checkout=self.checkout)
                        self.assertEqual(replace_at - 1, signature.call_count)
                finally:
                    receipt.write_bytes(original)

    def test_collector_accepts_receipt_with_platform_newlines(self):
        paths = stage(self.apk, self.source, self.out)
        receipt = paths[1]
        receipt.write_bytes(receipt.read_text(encoding="ascii").replace("\n", "\r\n").encode("ascii"))
        with patch.object(release_sources, "verify_upstream_signature") as signature:
            self.assertEqual(paths, verify(self.apk, self.out, trusted_checkout=self.checkout))
            signature.assert_called_once()
