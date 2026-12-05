import hashlib
import io
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest

from debian_source import extract_archive, manifest_hash


NAME = "debian-13-raspi-arm64-daily.tar.xz"


class DebianImageTests(unittest.TestCase):
    def bundle(self, root, kind="regular"):
        archive = root / "base.tar.xz"
        blob = b"x" * 65536
        item = tarfile.TarInfo("disk.raw")
        if kind == "link":
            item.type = tarfile.SYMTYPE
            item.linkname = "/dev/sda"
        else:
            item.size = len(blob)
        with tarfile.open(archive, "w:xz") as out:
            out.addfile(item, io.BytesIO(blob) if item.isfile() else None)
        meta = root / "SHA512SUMS"
        digest = hashlib.sha512(archive.read_bytes()).hexdigest()
        meta.write_text(f"{digest}  {NAME}\n")
        return archive, meta, digest

    def test_good_archive_is_extracted_to_fixed_filename(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive, meta, digest = self.bundle(root)
            disk = root / "new-disk"
            self.assertEqual(digest, extract_archive(archive, meta, NAME, disk))
            self.assertEqual(b"x" * 65536, disk.read_bytes())
            with self.assertRaises(ValueError):
                extract_archive(archive, meta, NAME, disk)

    def test_command_used_by_image_build(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive, manifest, digest = self.bundle(root)
            disk = root / "board.img"
            command = [
                sys.executable, str(Path(__file__).with_name("debian_source.py")),
                str(archive), str(manifest), NAME, str(disk),
            ]
            result = subprocess.run(command, capture_output=True, text=True, check=True)
            self.assertEqual(digest, result.stdout.strip())
            self.assertEqual(b"x" * 65536, disk.read_bytes())

    def test_bad_checksum_and_archive_symlink_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive, meta, _ = self.bundle(root, "link")
            disk = root / "new-disk"
            with self.assertRaisesRegex(ValueError, "bounded"):
                extract_archive(archive, meta, NAME, disk)
            meta.write_text(f'{"a" * 128}  {NAME}\n')
            with self.assertRaisesRegex(ValueError, "mismatch"):
                extract_archive(archive, meta, NAME, disk)
            self.assertFalse(disk.exists())

    def test_manifest_requires_one_exact_filename(self):
        with tempfile.TemporaryDirectory() as temp:
            manifest = Path(temp) / "SHA512SUMS"
            other = NAME.replace("13", "14")
            valid = f'{"a" * 128}  {NAME}\n'
            competing = f'{"b" * 128} *{other}\n'
            manifest.write_text(valid + competing)
            self.assertEqual("a" * 128, manifest_hash(manifest, NAME))
            self.assertEqual("b" * 128, manifest_hash(manifest, other))
            for record in (competing, valid + valid, f"invalid  {NAME}\n"):
                manifest.write_text(record)
                with self.assertRaises(ValueError):
                    manifest_hash(manifest, NAME)

    def test_x64_generic_daily_name_accepted_without_broadening_other_sources(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive, manifest, digest = self.bundle(root)
            amd64 = "debian-13-generic-amd64-daily.tar.xz"
            manifest.write_text(f"{digest}  {amd64}\n")
            self.assertEqual(digest, extract_archive(archive, manifest, amd64, root / "x64.img"))
            for unsupported in ("debian-14-generic-amd64-daily.tar.xz",
                                "debian-13-genericcloud-amd64-daily.tar.xz"):
                with self.subTest(source=unsupported), self.assertRaises(ValueError):
                    manifest_hash(manifest, unsupported)
