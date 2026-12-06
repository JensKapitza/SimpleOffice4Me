"""Exercise the MBR construction on files, never on a block device."""
from pathlib import Path
import struct
import tempfile
import unittest

from assemble_armel_sd import ALIGN, MBR_ENTRY, SECTOR, assemble


class AssembleArmelsdTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        self.boot, self.root, self.disk = (home / file for file in ("fat", "ext", "image"))
        with self.boot.open("xb") as target:
            target.truncate(65_537 * SECTOR)
            target.seek(82)
            target.write(b"FAT32   ")
            target.seek(510)
            target.write(b"\x55\xaa")
        with self.root.open("xb") as target:
            target.truncate(8192 * SECTOR)
            target.seek(1080)
            target.write(b"\x53\xef")

    def test_layout_uses_two_aligned_partitions_and_preserves_bytes(self):
        self.assertEqual("cafe0001", assemble(self.boot, self.root, self.disk, "cafe0001"))
        with self.disk.open("rb") as target:
            sector = target.read(SECTOR)
            self.assertEqual(b"\x55\xaa", sector[510:])
            self.assertEqual(0xCAFE0001, struct.unpack_from("<I", sector, 440)[0])
            first = MBR_ENTRY.unpack_from(sector, 446)
            second = MBR_ENTRY.unpack_from(sector, 462)
            self.assertEqual((0x0C, ALIGN, 65_537), (first[2], *first[4:]))
            self.assertEqual(0x83, second[2])
            self.assertGreaterEqual(second[4], first[4] + first[5])
            self.assertEqual(0, second[4] % ALIGN)
            target.seek(first[4] * SECTOR + 82)
            self.assertEqual(b"FAT32   ", target.read(8))
            target.seek(second[4] * SECTOR + 1080)
            self.assertEqual(b"\x53\xef", target.read(2))
        self.assertEqual((second[4] + second[5]) * SECTOR, self.disk.stat().st_size)

    def test_does_not_overwrite_existing_file(self):
        self.disk.write_bytes(b"untouched")
        with self.assertRaises(FileExistsError):
            assemble(self.boot, self.root, self.disk, "cafe0001")
        self.assertEqual(b"untouched", self.disk.read_bytes())

    def test_rejects_bad_signatures_and_symlinks_without_output(self):
        alias = self.root.with_suffix(".link")
        alias.symlink_to(self.root)
        with self.assertRaises(OSError):
            assemble(self.boot, alias, self.disk, "cafe0001")
        with self.root.open("r+b") as target:
            target.seek(1080)
            target.write(b"xx")
        with self.assertRaises(ValueError):
            assemble(self.boot, self.root, self.disk, "cafe0001")
        self.assertFalse(self.disk.exists())

    def test_invalid_disk_id_or_unaligned_volume_creates_no_output(self):
        for invalid in ("00000000", " cafe001", "001", "a" * 17):
            with self.subTest(disk_id=invalid), self.assertRaises(ValueError):
                assemble(self.boot, self.root, self.disk, invalid)
            self.assertFalse(self.disk.exists())
        with self.root.open("ab") as target:
            target.write(b"x")
        with self.assertRaises(ValueError):
            assemble(self.boot, self.root, self.disk, "cafe0001")
        self.assertFalse(self.disk.exists())

    def test_rejects_output_symlink_without_overwriting_target(self):
        protected = self.disk.with_suffix(".original")
        protected.write_bytes(b"untouched")
        self.disk.symlink_to(protected)
        with self.assertRaises(FileExistsError):
            assemble(self.boot, self.root, self.disk, "cafe0001")
        self.assertEqual(b"untouched", protected.read_bytes())
        self.assertTrue(self.disk.is_symlink())
