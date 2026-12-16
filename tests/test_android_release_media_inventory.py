import hashlib
from io import BytesIO
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest
import warnings
import zipfile

from tools.android_release_media_inventory import _MEDIA, inventory, main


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

    def test_release_permission_policy_checks_sms_mms_and_wap_push_before_inventory(self):
        with TemporaryDirectory() as root:
            permissions = Path(root) / "permissions.txt"
            fixture = Path(root) / "fixture.apk"
            self.make_apk(fixture)
            prefix = "uses-permission: name='android.permission."
            for permission in ("SEND_SMS", "RECEIVE_MMS", "RECEIVE_WAP_PUSH"):
                with self.subTest(permission=permission), self.assertRaises(SystemExit) as exc:
                    permissions.write_text(f"{prefix}{permission}'\n", encoding="utf-8")
                    main([str(fixture), "--permissions", str(permissions)])
                self.assertEqual(1, exc.exception.code)
            permissions.write_text(f"{prefix}CAMERA'\n", encoding="utf-8")
            from contextlib import redirect_stdout
            from io import StringIO
            stdout = StringIO()
            with redirect_stdout(stdout):
                main([str(fixture), "--permissions", str(permissions)])
            self.assertEqual(len(_MEDIA), len(stdout.getvalue().splitlines()))
