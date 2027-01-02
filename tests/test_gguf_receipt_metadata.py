import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from tools.gguf_inference_receipt import (
    ASSET, APK_LIB, APK_PRODUCT_LIB, LIB, PRODUCT_LIB, build_receipt, check_apk, finish, small_text,
)


class ReceiptMetadataTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.stage = self.root / "stage"
        for path, data in ((ASSET, b"model"), (LIB, b"fixture ELF"), (PRODUCT_LIB, b"product ELF"),
                           ("receipt/host-output.txt", b"tokens=1,20;hex=6162\n")):
            file = self.stage / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(data)
        host = self.root / "host"
        host.write_bytes(b"host")
        model = hashlib.sha256((self.stage / ASSET).read_bytes()).hexdigest()
        self.receipt = build_receipt(self.stage, host, host, "a" * 40, model, model)
        self.file = self.stage / "receipt/build.json"
        self.apk = self.root / "fixture.apk"
        with zipfile.ZipFile(self.apk, "w") as archive:
            for source, target in ((ASSET, ASSET), (LIB, APK_LIB), (PRODUCT_LIB, APK_PRODUCT_LIB)):
                archive.writestr(target, (self.stage / source).read_bytes())
        self.before = check_apk(self.stage, self.apk)
        self.instrument = self.root / "instrument.txt"
        self.instrument.write_text(
            "INSTRUMENTATION_RESULT: stream=GGUF_NATIVE_OFFLINE_ACCEPTANCE_OK\n"
            f"INSTRUMENTATION_RESULT: gguf_tokens={self.receipt['host_generated']}\n"
            f"INSTRUMENTATION_RESULT: gguf_model_sha256={model}\n"
            "INSTRUMENTATION_CODE: -1\n", encoding="ascii")

    def reject(self, raw):
        self.file.write_text(raw, encoding="ascii")
        with self.assertRaises(ValueError):
            check_apk(self.stage, self.apk)
        with self.assertRaises(ValueError):
            finish(self.stage, self.apk, self.before, self.instrument)
        self.assertFalse((self.stage / "receipt/final.json").exists())

    def test_exact_metadata_only(self):
        for key, value in (("source_tree", "not-a-tree"), ("source_license", "wrong"),
                           ("source_license_git_blob", "b" * 40), ("fixture_origin", "wrong"),
                           ("fixture_license_metadata", "wrong"), ("ndk", "wrong"), ("cmake", "wrong"),
                           ("android_ndk_min_api", 28.0), ("host_binary_sha256", None),
                           ("converter_binary_sha256", "A" * 64), ("extra", "unexpected")):
            with self.subTest(key=key):
                self.reject(json.dumps({**self.receipt, key: value}))
        for key in ("source_tree", "source_license", "host_binary_sha256", "converter_binary_sha256"):
            with self.subTest(missing=key):
                self.reject(json.dumps({k: v for k, v in self.receipt.items() if k != key}))

    def test_duplicate_keys_and_non_object(self):
        raw = json.dumps(self.receipt)
        for invalid in ('{"schema":"wrong",' + raw[1:],
                        raw.replace('"stories260K.bin":', '"stories260K.bin":"wrong","stories260K.bin":'),
                        "[]", "null"):
            with self.subTest(raw=invalid[:80]):
                self.reject(invalid)

    def test_valid_receipt(self):
        finish(self.stage, self.apk, self.before, self.instrument)
        result = json.loads((self.stage / "receipt/final.json").read_text())
        self.assertEqual(self.receipt["source_tree"], result["source_tree"])
        self.assertEqual("pass", result["android_offline_instrumentation"])

    def test_generated_text_must_match_native_utf8_contract(self):
        output = self.stage / "receipt/host-output.txt"
        original = self.receipt["host_generated"]
        instrumentation = self.instrument.read_text(encoding="ascii")
        for marker in ("tokens=1;hex=00", "tokens=1;hex=610062", "tokens=1;hex=ff",
                       "tokens=1;hex=c080", "tokens=1;hex=eda080", "tokens=1;hex=f4908080",
                       "tokens=1;hex=f09f", "tokens=001;hex=61", "tokens=0,0511;hex=61"):
            with self.subTest(marker=marker):
                output.write_text(marker + "\n", encoding="ascii")
                self.instrument.write_text(instrumentation.replace(original, marker), encoding="ascii")
                self.reject(json.dumps({**self.receipt, "host_generated": marker}))
                with self.assertRaises(ValueError):
                    build_receipt(self.stage, self.root / "host", self.root / "host", "a" * 40,
                                  self.receipt["fixture_gguf_sha256"], self.receipt["fixture_gguf_sha256"])

    def test_generated_multibyte_text_and_token_limits(self):
        marker = "tokens=0,511,2,3,4,5,6,7;hex=61c3a4f09f9880"
        output = self.stage / "receipt/host-output.txt"
        output.write_text(marker + "\n", encoding="ascii")
        self.file.write_text(json.dumps({**self.receipt, "host_generated": marker}), encoding="ascii")
        self.instrument.write_text(self.instrument.read_text(encoding="ascii").replace(
            self.receipt["host_generated"], marker), encoding="ascii")
        finish(self.stage, self.apk, self.before, self.instrument)
        final = json.loads((self.stage / "receipt/final.json").read_text())
        self.assertEqual(marker, final["android_generated"])

    @unittest.skipUnless(hasattr(os, "mkfifo"), "POSIX named pipe required")
    def test_receipt_fifo_rejected_without_waiting(self):
        path = self.root / "receipt.fifo"
        os.mkfifo(path)
        # A subprocess bounds the regression even if the old parser hangs.
        result = subprocess.run(
            [sys.executable, "-c",
             "from tools.gguf_inference_receipt import small_text; "
             "from pathlib import Path; import sys; small_text(Path(sys.argv[1]))",
             str(path)], cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=5,
        )
        self.assertNotEqual(0, result.returncode)
        self.assertIn(b"ValueError", result.stderr)

    def test_receipt_text_size_is_enforced_after_open(self):
        path = self.root / "receipt.txt"
        path.write_bytes(b"a")
        original = os.fstat

        def grow(fd):
            info = original(fd)
            path.write_bytes(b"abcdefgh")
            return info

        with patch.object(os, "fstat", grow), self.assertRaises(ValueError):
            small_text(path, 4)

    def test_receipt_text_preserves_ascii_newline_and_size_contract(self):
        path = self.root / "receipt.txt"
        path.write_bytes(b"a\r\nb\rc\n")
        self.assertEqual("a\nb\nc\n", small_text(path, 7))
        with self.assertRaises(ValueError):
            small_text(path, 6)
        path.write_bytes(b"\xff")
        with self.assertRaises(UnicodeDecodeError):
            small_text(path)
