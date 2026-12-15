import struct
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from tools.check_android_ffmpeg_apk import _NATIVE_NAMES, _NOTICES, validate


def elf_payload(name, *, machine=183, elf_class=2):
    header = bytearray(64)
    header[:7] = b"\x7fELF" + bytes((elf_class, 1, 1))
    struct.pack_into("<H", header, 18, machine)
    return bytes(header) + name.encode()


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
            raw = elf_payload(name)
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

    def test_rejects_x86_ffprobe_disguised_as_arm_even_when_staged_hash_matches(self):
        name = "libffprobe_tool.so"
        body = elf_payload(name, machine=62)
        (self.native / self.abi / name).write_bytes(body)
        with self.assertRaisesRegex(ValueError, "ELF ABI mismatch for arm64-v8a"):
            self.verify({**self.payload, f"lib/{self.abi}/{name}": body})

    def test_rejects_32bit_and_non_elf_libraries_even_when_staging_matches(self):
        name = "libsoffmpeg_avcodec.so"
        for body in (elf_payload(name, machine=40, elf_class=1), b"invalid ELF" * 7):
            (self.native / self.abi / name).write_bytes(body)
            with self.subTest(header=body[:7]), self.assertRaisesRegex(ValueError, "ELF ABI mismatch"):
                self.verify({**self.payload, f"lib/{self.abi}/{name}": body})

    def test_accepts_correct_real_machine_tag_in_separate_x86_64_test_abi(self):
        self.abi = "x86_64"
        (self.native / self.abi).mkdir()
        entries = {name: raw for name, raw in self.payload.items() if not name.startswith("lib/")}
        for name in _NATIVE_NAMES:
            raw = elf_payload(name, machine=62)
            (self.native / self.abi / name).write_bytes(raw)
            entries[f"lib/{self.abi}/{name}"] = raw
        self.verify(entries)

    def test_rejects_missing_source_digest(self):
        broken = {name: raw for name, raw in self.payload.items() if not name.endswith("SHA256SUMS")}
        with self.assertRaises(ValueError):
            self.verify(broken)
