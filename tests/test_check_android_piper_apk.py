import hashlib
import re
import struct
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import warnings
import zipfile

from tools.check_android_piper_apk import _PINNED_FIXTURE_BYTES, verify, verify_release


class AndroidPiperApkTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.stage = self.root / "stage"
        self.data = "android-piper/espeak-data-v1.bundle"
        self.voice = "de_DE-thorsten_scratch-medium.onnx"
        self.assets = {
            f"assets/{self.data}": b"synthetic phonemes",
            f"fixture/{self.voice}": b"synthetic test voice",
            f"fixture/{self.voice}.json": b'{"test": true}',
        }
        for path, data in self.assets.items():
            f = self.stage / path
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(data)
        self.main_assets = {
            f"assets/{self.data}": self.assets[f"assets/{self.data}"],
            "lib/arm64-v8a/libsimpleoffice_piper.so": b"synthetic native entry",
            "lib/arm64-v8a/libonnxruntime.so": b"synthetic native entry",
        }
        self.voice_assets = {
            name.replace("fixture/", "assets/", 1): data
            for name, data in self.assets.items() if name.startswith("fixture/")
        }

    def _zip(self, entries, *, name="app.apk", duplicate=None):
        path = self.root / name
        with zipfile.ZipFile(path, "w") as archive:
            for entry, data in entries.items():
                archive.writestr(entry, data)
            if duplicate:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", UserWarning)
                    archive.writestr(duplicate, entries[duplicate])
        return path

    def test_smoke_and_ordinary_require_the_exact_bytes(self):
        verify(self._zip(self.main_assets | self.voice_assets), self.stage, smoke=True, test_apk=None)
        test_apk = self._zip(self.voice_assets, name="test.apk")
        verify(self._zip(self.main_assets), self.stage, smoke=False, test_apk=test_apk)

    def test_missing_espeak_fails_even_with_both_native_libraries(self):
        del self.main_assets[f"assets/{self.data}"]
        with self.assertRaisesRegex(ValueError, "expected exactly one APK entry, found 0"):
            verify(self._zip(self.main_assets | self.voice_assets), self.stage, smoke=True, test_apk=None)

    def test_gzip_rewrite_path_is_diagnostic_and_not_a_fallback(self):
        data = self.main_assets.pop(f"assets/{self.data}")
        self.main_assets["assets/android-piper/espeak-data-v1.tar"] = data
        with self.assertRaisesRegex(ValueError, "Piper asset entries:.*espeak-data-v1[.]tar"):
            verify(self._zip(self.main_assets | self.voice_assets), self.stage, smoke=True, test_apk=None)

    def test_modified_or_duplicate_espeak_fails(self):
        data = f"assets/{self.data}"
        with self.assertRaisesRegex(ValueError, "does not contain the staged bytes"):
            verify(self._zip(self.main_assets | self.voice_assets | {data: b"synthetic phonemeS"}),
                   self.stage, smoke=True, test_apk=None)
        with self.assertRaisesRegex(ValueError, "expected exactly one APK entry, found 2"):
            verify(self._zip(self.main_assets | self.voice_assets, duplicate=data),
                   self.stage, smoke=True, test_apk=None)

    def test_voice_cannot_leak_into_ordinary_app(self):
        test_apk = self._zip(self.voice_assets, name="test.apk")
        with self.assertRaisesRegex(ValueError, "must not be in the ordinary APK"):
            verify(self._zip(self.main_assets | self.voice_assets), self.stage, smoke=False, test_apk=test_apk)

    def _release_files(self):
        names = ("Piper-COPYING", "eSpeak-NG-COPYING", "ONNX-LICENSE",
                 "ONNX-ThirdPartyNotices.txt", "versions.txt")
        contents = {f"assets/{self.data}": self.main_assets[f"assets/{self.data}"]}
        for name in names:
            contents[f"assets/android-piper/licenses/{name}"] = f"Synthetic: {name}".encode()
        elf = bytearray(64)
        elf[:7] = b"\x7fELF\x02\x01\x01"
        struct.pack_into("<H", elf, 18, 183)
        for key in self.main_assets:
            if key.startswith("lib/"):
                contents[key] = bytes(elf) + key.encode()
        for key, value in contents.items():
            dest = self.stage / (key.replace("lib/", "jni/", 1) if key.startswith("lib/") else key)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(value)
        # Release inventory must not require a separate voice or fixture.
        for file in (self.stage / "fixture").iterdir():
            file.unlink()
        (self.stage / "fixture").rmdir()
        return contents

    def _release_cli(self, apk):
        return subprocess.run(
            [sys.executable, "-m", "tools.check_android_piper_apk", str(apk),
             str(self.stage), "--release-inventory"],
            capture_output=True, text=True, check=False,
        )

    def test_release_inventory_is_independent_of_smoke_and_instrumentation(self):
        process = self._release_cli(self._zip(self._release_files()))
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertIn("release payload", process.stdout)
        self.assertIn("canonical fixture names absent", process.stdout)
        self.assertIn("checked for copies of 2 pinned fixture files", process.stdout)

    def test_release_inventory_rejects_missing_staged_or_packaged_members(self):
        files = self._release_files()
        notice = "assets/android-piper/licenses/Piper-COPYING"
        original = files.pop(notice)
        p = self._release_cli(self._zip(files))
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("Piper-COPYING", p.stderr)
        stage_notice = self.stage / notice
        stage_notice.unlink()
        p = self._release_cli(self._zip(files | {notice: original}))
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("missing or invalid staged file", p.stderr)

    def test_release_inventory_rejects_duplicate_and_tampered_bytes(self):
        files = self._release_files()
        notice = "assets/android-piper/licenses/versions.txt"
        native = "lib/arm64-v8a/libsimpleoffice_piper.so"
        for apk, message in (
            (self._zip(files, name="duplicate.apk", duplicate=native), "found 2"),
            (self._zip(files | {notice: b"bad"}, name="notice.apk"), "staged bytes"),
            (self._zip(files | {native: files[native][:-1] + b"!"}, name="native.apk"), "staged bytes"),
        ):
            with self.subTest(apk=apk.name):
                p = self._release_cli(apk)
                self.assertNotEqual(p.returncode, 0)
                self.assertIn(message, p.stderr)

    def test_release_inventory_rejects_wrong_abi_even_with_matching_staged_bytes(self):
        files = self._release_files()
        native = "lib/arm64-v8a/libonnxruntime.so"
        elf = bytearray(files[native])
        struct.pack_into("<H", elf, 18, 62)  # x86_64 in a mislabeled ARM64 ZIP path
        (self.stage / native.replace("lib/", "jni/", 1)).write_bytes(elf)
        p = self._release_cli(self._zip(files | {native: bytes(elf)}))
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("not AArch64 ELF64", p.stderr)
        p = self._release_cli(self._zip(files | {native.replace("arm64-v8a", "x86_64"): bytes(elf)}))
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("Unexpected native ABI", p.stderr)

    def test_release_inventory_rejects_fixture_and_unexpected_piper_assets(self):
        files = self._release_files()
        for name, message in (
            (f"assets/{self.voice}.json", "fixture"),
            ("assets/android-piper/other-voice.onnx", "Unexpected Piper asset"),
        ):
            with self.subTest(name=name):
                p = self._release_cli(self._zip(files | {name: b"not for public packaging"}))
                self.assertNotEqual(p.returncode, 0)
                self.assertIn(message, p.stderr)

    def test_release_inventory_rejects_case_aliases_and_unsafe_paths(self):
        files = self._release_files()
        for name, message in (
            (f"assets/{self.voice.upper()}", "fixture"),
            ("ASSETS/ANDROID-PIPER/ALTERNATE.ONNX", "Unexpected Piper asset"),
            ("LIB/arm64-v8a/libjni.so", "Unexpected native ABI"),
            ("assets/safe/../other", "Unsafe APK member path"),
        ):
            with self.subTest(name=name):
                p = self._release_cli(self._zip(files | {name: b"test"}))
                self.assertNotEqual(p.returncode, 0)
                self.assertIn(message, p.stderr)

    def test_release_inventory_detects_fixture_bytes_even_at_an_alternate_path(self):
        files = self._release_files()
        fixture = self.stage / "fixture"
        fixture.mkdir()
        known = b"trusted synthetic reference voice bytes"
        config = b'{"voice": "fixture"}'
        (fixture / self.voice).write_bytes(known)
        (fixture / (self.voice + ".json")).write_bytes(config)
        for alias, data in (("assets/alternate.onnx", known), ("assets/alias.dat", config)):
            with self.subTest(alias=alias):
                p = self._release_cli(self._zip(files | {alias: data}))
                self.assertNotEqual(p.returncode, 0)
                self.assertIn("known fixture bytes", p.stderr)
        p = self._release_cli(self._zip(files | {"assets/unrelated.onnx": b"!" * len(known)}))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("checked for copies of 2 pinned fixture files; 2 staged reference file(s) also checked", p.stdout)

    def test_release_inventory_pins_match_the_fixture_builder(self):
        script = Path("tools/stage_android_piper_test_voice.sh").read_text(encoding="utf-8")
        pins = {name: (int(size), digest) for digest, size, name in re.findall(
            r"^([0-9a-f]{64}) ([0-9]+) (de_DE-thorsten_scratch-medium[.]onnx(?:[.]json)?)$",
            script, re.MULTILINE)}
        self.assertEqual(2, len(pins))
        self.assertEqual(pins, _PINNED_FIXTURE_BYTES)

    def test_release_inventory_checks_pinned_bytes_without_staging_the_voice(self):
        files = self._release_files()
        known = b"synthetic pinned reference data"
        pins = {self.voice: (len(known), hashlib.sha256(known).hexdigest())}
        with patch("tools.check_android_piper_apk._PINNED_FIXTURE_BYTES", pins):
            self.assertFalse((self.stage / "fixture").exists())
            with self.assertRaisesRegex(ValueError, "known fixture bytes"):
                verify_release(self._zip(files | {"assets/alternate.dat": known}), self.stage)
            self.assertEqual(0, verify_release(self._zip(files | {
                "assets/unrelated.dat": b"!" * len(known)}), self.stage))
            others = {f"assets/neutral{i}": b"!" * len(known) for i in range(129)}
            with self.assertRaisesRegex(ValueError, "fixture scan budget"):
                verify_release(self._zip(files | others), self.stage)

    def test_release_inventory_bounds_fixture_candidate_hashing(self):
        files = self._release_files()
        fixture = self.stage / "fixture"
        fixture.mkdir()
        known = b"trusted synthetic reference voice bytes"
        (fixture / self.voice).write_bytes(known)
        others = {f"assets/neutral{i}": b"!" * len(known) for i in range(129)}
        p = self._release_cli(self._zip(files | others))
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("fixture scan budget", p.stderr)

    def test_release_inventory_does_not_claim_coverage_of_missing_fixture(self):
        files = self._release_files()
        fixture = self.stage / "fixture"
        fixture.mkdir()
        (fixture / self.voice).write_bytes(b"trusted synthetic reference voice bytes")
        p = self._release_cli(self._zip(files))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("checked for copies of 2 pinned fixture files; 1 staged reference file(s) also checked", p.stdout)
