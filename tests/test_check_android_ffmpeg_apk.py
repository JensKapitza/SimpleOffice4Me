import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from tools.check_android_ffmpeg_apk import _NATIVE_NAMES, _NOTICES, validate


class AndroidFfmpegApkTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.abi = "arm64-v8a"
        self.native = self.root / "jni"
        self.notice = self.root / "notice"
        (self.native / self.abi).mkdir(parents=True)
        (self.notice / "android-ffmpeg").mkdir(parents=True)
        self.payload = {}
        for name in sorted(_NATIVE_NAMES):
            raw = b"\x7fELF" + name.encode()
            self.payload[f"lib/{self.abi}/{name}"] = raw
            (self.native / self.abi / name).write_bytes(raw)
        for name in _NOTICES:
            raw = f"synthetic notice {name}\n".encode()
            self.payload[f"assets/android-ffmpeg/{name}"] = raw
            (self.notice / "android-ffmpeg" / name).write_bytes(raw)

    def verify(self, entries):
        apk = self.root / "app.apk"
        with ZipFile(apk, "w") as archive:
            for name, body in entries.items():
                archive.writestr(name, body)
        validate(apk, self.native, self.notice, self.abi)

    def test_exact_native_and_notice_payload(self):
        self.verify(self.payload)

    def test_rejects_missing_wrong_abi_and_modified_binaries(self):
        entry = f"lib/{self.abi}/libffmpeg_tool.so"
        for variant in (
            {name: raw for name, raw in self.payload.items() if name != entry},
            {**self.payload, "lib/x86_64/libffmpeg_tool.so": self.payload[entry]},
            {**self.payload, entry: self.payload[entry][::-1]},
        ):
            with self.subTest(entries=len(variant)), self.assertRaises(ValueError):
                self.verify(variant)

    def test_rejects_missing_source_digest(self):
        broken = {name: raw for name, raw in self.payload.items() if not name.endswith("SHA256SUMS")}
        with self.assertRaises(ValueError):
            self.verify(broken)
