from pathlib import Path
import tempfile
import unittest
import warnings
import zipfile

from tools.check_android_piper_apk import verify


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
