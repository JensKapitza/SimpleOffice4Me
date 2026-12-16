import hashlib
from io import BytesIO
import struct
import unittest
import warnings
import zipfile

from tools.android_release_media_inventory import _MEDIA, inventory


class NativeMediaInventoryTest(unittest.TestCase):
    def make_apk(self, path, *, missing=False, extra_abi=False, duplicate=False, wrong_machine=False):
        data = bytearray(64)
        data[:7] = b"\x7fELF\x02\x01\x01"
        struct.pack_into("<H", data, 18, 62 if wrong_machine else 183)
        with zipfile.ZipFile(path, "w") as archive:
            for name in _MEDIA[int(missing):]:
                archive.writestr(f"lib/arm64-v8a/{name}", data)
            if extra_abi:
                archive.writestr("lib/x86_64/libextra.so", data)
            if duplicate:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", UserWarning)
                    archive.writestr(f"lib/arm64-v8a/{_MEDIA[0]}", data)
        return hashlib.sha256(data).hexdigest()

    def test_exact_hashes_for_all_media_libraries(self):
        fixture = BytesIO()
        digest = self.make_apk(fixture)
        self.assertEqual(inventory(fixture), dict.fromkeys(_MEDIA, digest))

    def test_rejects_missing_duplicate_wrong_abi_or_disguised_machine(self):
        for problem, error in [
            ("missing", KeyError), ("duplicate", ValueError),
            ("extra_abi", ValueError), ("wrong_machine", ValueError),
        ]:
            with self.subTest(problem=problem), self.assertRaises(error):
                fixture = BytesIO()
                self.make_apk(fixture, **{problem: True})
                inventory(fixture)
