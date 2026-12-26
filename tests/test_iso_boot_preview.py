"""Small synthetic ISO9660 fixtures; no base images or VM are required."""
from io import BytesIO
import unittest

from app.iso_boot_preview import UnsupportedIso, inspect_iso

BLOCK = 2048


def dual(number, width):
    return number.to_bytes(width, "little") + number.to_bytes(width, "big")


def record(name, sector, size, flags=0):
    length = 33 + len(name) + (len(name) % 2 == 0)
    result = bytearray(length)
    result[0] = length
    result[2:10] = dual(sector, 4)
    result[10:18] = dual(size, 4)
    result[25] = flags
    result[28:32] = dual(1, 2)
    result[32] = len(name)
    result[33:33 + len(name)] = name
    return bytes(result)


def fixture(*, label=b"CLONEZILLA", boot_config=None, squash=24, duplicate=False, kernel=b"VMLINUZ;1", dotted_duplicate=False):
    image = bytearray(BLOCK * 28)

    def put(sector, data, displacement=0):
        pos = sector * BLOCK + displacement
        image[pos:pos + len(data)] = data

    put(16, b"\x01CD001\x01")
    put(16, label.ljust(32), 40)
    put(16, dual(28, 4), 80)
    for offset, value in ((120, 1), (124, 1), (128, BLOCK)):
        put(16, dual(value, 2), offset)
    put(16, record(b"\0", 18, BLOCK, 2), 156)
    put(17, b"\xffCD001\x01")
    root = [record(b"LIVE", 19, BLOCK, 2), record(b"EMPTY.;1", 0, 0)]
    if boot_config:
        root.append(record(b"BOOT", 20, BLOCK, 2))
        put(20, record(b"GRUB", 21, BLOCK, 2))
        put(21, record(b"GRUB.CFG;1", 25, len(boot_config)))
        put(25, boot_config)
    put(18, b"".join(root))
    live = [record(kernel, 22, 10), record(b"INITRD.IMG;1", 23, 10)]
    if squash is not None:
        live.append(record(b"FILESYSTEM.SQUASHFS;1", squash, 10))
    if duplicate:
        live.append(record(b"INITRD.IMG;2", 23, 10))
    if dotted_duplicate:
        live.append(record(b"VMLINUZ.;1", 22, 10))
    put(19, b"".join(live))
    return bytes(image)


class IsoBootPreviewTests(unittest.TestCase):
    def preview(self, **kwargs):
        data = fixture(**kwargs)
        return inspect_iso(BytesIO(data), len(data))

    def test_known_paths_and_fixed_hints_only(self):
        found = self.preview(boot_config=b"# sample Clonezilla\nlinux toram nomodeset video=TEST some-lit\n")
        self.assertTrue(found.clonezilla_hint)
        self.assertEqual(("/live/vmlinuz", 10), found.files[0])
        self.assertEqual(3, len(found.files))
        self.assertEqual(("nomodeset", "toram", "video"), found.boot_hints)
        self.assertNotIn("TEST", str(found))

    def test_unknown_label_or_missing_squashfs_do_not_claim_layout(self):
        self.assertFalse(self.preview(label=b"OTHER").clonezilla_hint)
        self.assertFalse(self.preview(squash=None).clonezilla_hint)
        self.assertTrue(self.preview(label=b"OTHER", boot_config=b"# Clonezilla").clonezilla_hint)

    def test_rejects_truncation_ambiguous_names_and_out_of_bounds_extents(self):
        for data in (fixture()[:-1], fixture(duplicate=True), fixture(squash=90)):
            with self.subTest(length=len(data)), self.assertRaises(UnsupportedIso):
                inspect_iso(BytesIO(data), len(data))

    def test_invalid_dual_offset_and_directory_limit(self):
        for offset, patch in ((16 * BLOCK + 83, b"\x01"),
                              (16 * BLOCK + 156 + 10, dual(512 * 1024, 4))):
            data = bytearray(fixture())
            data[offset:offset + len(patch)] = patch
            with self.subTest(offset=offset), self.assertRaises(UnsupportedIso):
                inspect_iso(BytesIO(data), len(data))

    def test_does_not_read_kernel_initrd_or_squashfs_contents(self):
        data = fixture(boot_config=b"# Clonezilla")
        class MetadataOnly(BytesIO):
            def read(self, size=-1):
                self.assert_safe(self.tell(), size)
                return super().read(size)

            @staticmethod
            def assert_safe(offset, size):
                assert size <= BLOCK, size
                assert not 22 * BLOCK <= offset < 25 * BLOCK, offset

        self.assertTrue(inspect_iso(MetadataOnly(data), len(data)).clonezilla_hint)

    def test_verifies_full_stream_but_retains_only_memory_window(self):
        from app.iso_boot_preview import IsoMetadataBuffer
        data = fixture(boot_config=b"# Clonezilla\nlinux toram")
        with BytesIO() as prefix:
            window = 25 * BLOCK
            target = IsoMetadataBuffer(len(data), prefix, window=window)
            for start in range(0, len(data), 1021):
                block = data[start:start + 1021]
                self.assertEqual(len(block), target.write(block))
            self.assertEqual(0, target.remaining)
            self.assertEqual(window, len(prefix.getbuffer()))
            result = inspect_iso(prefix, len(data))
            self.assertTrue(result.clonezilla_hint)
            self.assertEqual(3, len(result.files))
            self.assertTrue(result.more_config)
            self.assertEqual((), result.boot_hints)
            with self.assertRaises(OSError):
                target.write(b"unexpected extra byte")

    def test_isofs_empty_extension_and_ambiguous_alias(self):
        found = self.preview(kernel=b"VMLINUZ.;1")
        self.assertTrue(found.clonezilla_hint)
        self.assertIn(("/live/vmlinuz", 10), found.files)
        with self.assertRaises(UnsupportedIso):
            self.preview(dotted_duplicate=True)
