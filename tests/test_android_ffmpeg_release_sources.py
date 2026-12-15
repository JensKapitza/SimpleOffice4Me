from __future__ import annotations
import io
import shutil
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zipfile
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
        self.assertEqual(paths, verify(self.apk, self.out, trusted_checkout=self.checkout))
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
