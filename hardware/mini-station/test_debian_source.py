import hashlib
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest

from debian_source import extract_archive, metadata_hash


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
        meta = root / "base.json"
        digest = hashlib.sha512(archive.read_bytes()).hexdigest()
        meta.write_text(json.dumps({"download": {"sha512": digest}}))
        return archive, meta, digest

    def test_good_archive_is_extracted_to_fixed_filename(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive, meta, digest = self.bundle(root)
            disk = root / "new-disk"
            self.assertEqual(digest, extract_archive(archive, meta, disk))
            self.assertEqual(b"x" * 65536, disk.read_bytes())
            with self.assertRaises(ValueError):
                extract_archive(archive, meta, disk)

    def test_bad_checksum_and_archive_symlink_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive, meta, _ = self.bundle(root, "link")
            disk = root / "new-disk"
            with self.assertRaisesRegex(ValueError, "bounded"):
                extract_archive(archive, meta, disk)
            meta.write_text(json.dumps({"download": {"sha512": "a" * 128}}))
            with self.assertRaisesRegex(ValueError, "mismatch"):
                extract_archive(archive, meta, disk)
            self.assertFalse(disk.exists())

    def test_metadata_does_not_guess_between_multiple_hashes(self):
        for record in ({"hash": "a" * 128}, [{"sha512": "a" * 128}, {"sha512sum": "b" * 128}]):
            with self.assertRaises(ValueError):
                metadata_hash(record)
