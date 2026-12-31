"""Synthetic receipt tests, never a substitute for real hosted inference."""
from pathlib import Path
import hashlib
import json
import subprocess
import tempfile
import unittest
import warnings
import zipfile

from tools.gguf_inference_receipt import (
    ASSET, APK_LIB, APK_PRODUCT_LIB, LIB, PRODUCT_LIB, SOURCE,
    android_output, build_receipt, check_apk, finish, host_output, token_output,
)


class GgufInferenceReceiptTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.stage = self.root / "stage"
        for path, data in ((ASSET, b"synthetic-model-not-valid"), (LIB, b"synthetic-elf-not-valid"),
                           (PRODUCT_LIB, b"synthetic-product-elf-not-valid"),
                           ("receipt/host-output.txt", b"tokens=1,20;hex=6162\n")):
            file = self.stage / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(data)
        self.host = self.root / "host"
        self.converter = self.root / "converter"
        self.host.write_bytes(b"not a binary")
        self.converter.write_bytes(b"not a binary")
        self.model = hashlib.sha256((self.stage / ASSET).read_bytes()).hexdigest()
        self.receipt = build_receipt(self.stage, self.host, self.converter, "a" * 40, self.model, self.model)
        self.apk = self.root / "fixture.apk"
        self.instrument = self.root / "instrument.txt"
        self.make_apk()
        self.make_instrument()

    def make_apk(self, *, lib=APK_LIB, model=None, duplicate=False, product=True):
        with zipfile.ZipFile(self.apk, "w") as archive:
            archive.writestr(ASSET, model if model is not None else (self.stage / ASSET).read_bytes())
            archive.writestr(lib, (self.stage / LIB).read_bytes())
            if product:
                archive.writestr(APK_PRODUCT_LIB, (self.stage / PRODUCT_LIB).read_bytes())
            if duplicate:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", UserWarning)
                    archive.writestr(ASSET, b"duplicate")

    def make_instrument(self, *, model=None, tokens=None, code=-1, extra=""):
        self.instrument.write_text(
            "INSTRUMENTATION_RESULT: stream=GGUF_NATIVE_OFFLINE_ACCEPTANCE_OK\n"
            f"INSTRUMENTATION_RESULT: gguf_tokens={tokens or self.receipt['host_generated']}\n"
            f"INSTRUMENTATION_RESULT: gguf_model_sha256={model or self.receipt['fixture_gguf_sha256']}\n"
            f"INSTRUMENTATION_CODE: {code}\n{extra}", encoding="ascii")

    def test_exact_metadata_only_receipt(self):
        expected = check_apk(self.stage, self.apk)
        self.assertEqual(hashlib.sha256(self.apk.read_bytes()).hexdigest(), expected)
        finish(self.stage, self.apk, expected, self.instrument)
        result = json.loads((self.stage / "receipt/final.json").read_text())
        self.assertEqual(SOURCE, result["source_commit"])
        self.assertEqual("x86_64-emulator-arm64-native-bridge", result["android_runtime"])
        self.assertEqual(result["host_generated"], result["android_generated"])
        self.assertEqual(expected, result["acceptance_apk_sha256"])
        self.assertEqual(self.model, result["fixture_gguf_sha256"])
        self.assertEqual(self.model, result["host_model_before_sha256"])
        self.assertEqual(self.model, result["host_model_after_sha256"])
        self.assertEqual(hashlib.sha256((self.stage / PRODUCT_LIB).read_bytes()).hexdigest(),
                         result["android_product_elf_sha256"])

    def test_product_library_is_mandatory_and_hash_bound(self):
        self.make_apk(product=False)
        with self.assertRaises(ValueError):
            check_apk(self.stage, self.apk)
        self.make_apk()
        product = self.stage / PRODUCT_LIB
        original = product.read_bytes()
        product.write_bytes(b"changed product ELF")
        with self.assertRaises(ValueError):
            check_apk(self.stage, self.apk)
        self.make_apk()
        product.write_bytes(original)
        with self.assertRaises(ValueError):
            check_apk(self.stage, self.apk)
        self.make_apk()
        receipt_file = self.stage / "receipt/build.json"
        receipt_file.write_text(json.dumps({k: v for k, v in self.receipt.items()
                                            if k != "android_product_elf_sha256"}))
        with self.assertRaises(ValueError):
            check_apk(self.stage, self.apk)

    def test_host_model_drift_before_after_or_later_refused(self):
        for before, after in ((self.model, "a" * 64), ("a" * 64, "a" * 64), ("bad", "bad")):
            with self.subTest(before=before, after=after), self.assertRaises(ValueError):
                build_receipt(self.stage, self.host, self.converter, "a" * 40, before, after)
        receipt_file = self.stage / "receipt/build.json"
        for key in ("host_model_before_sha256", "host_model_after_sha256", "fixture_gguf_sha256"):
            with self.subTest(key=key):
                receipt_file.write_text(json.dumps({**self.receipt, key: "a" * 64}))
                with self.assertRaises(ValueError):
                    check_apk(self.stage, self.apk)
        receipt_file.write_text(json.dumps(self.receipt))
        (self.stage / ASSET).write_bytes(b"replacement model")
        with self.assertRaises(ValueError):
            build_receipt(self.stage, self.host, self.converter, "a" * 40, self.model, self.model)
        with self.assertRaises(ValueError):
            finish(self.stage, self.apk, "b" * 64, self.instrument)
        self.assertFalse((self.stage / "receipt/final.json").exists())

    def test_no_echoed_prompt_or_empty_tokens(self):
        for value in ("One day, Lily", "tokens=;hex=ff", "tokens=1;hex=", "tokens=512;hex=ff",
                      "tokens=1;hex=0", "tokens=1,2,3,4,5,6,7,8,9;hex=ff"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                token_output(value)
        output = self.stage / "receipt/host-output.txt"
        output.write_text("tokens=1;hex=ff\nextra\n")
        with self.assertRaises(ValueError):
            host_output(output)

    def test_android_exit_digest_tokens_and_duplicate_markers_required(self):
        for changes in ({"model": "0" * 64}, {"tokens": "tokens=2;hex=ff"}, {"code": 0},
                        {"extra": "INSTRUMENTATION_CODE: -1\n"},
                        {"extra": "INSTRUMENTATION_RESULT: stream=GGUF_NATIVE_OFFLINE_ACCEPTANCE_OK\n"}):
            with self.subTest(changes=changes):
                self.make_instrument(**changes)
                with self.assertRaises(ValueError):
                    android_output(self.instrument, self.receipt["host_generated"], self.receipt["fixture_gguf_sha256"])

    def test_wrong_abi_model_and_duplicate_asset_refuse(self):
        for changes in ({"lib": "lib/x86_64/libgguf_smoke.so"}, {"model": b"wrong model"}, {"duplicate": True}):
            with self.subTest(changes=changes):
                self.make_apk(**changes)
                with self.assertRaises(ValueError):
                    check_apk(self.stage, self.apk)
        self.make_apk()
        (self.stage / LIB).write_bytes(b"changed ELF")
        with self.assertRaises(ValueError):
            check_apk(self.stage, self.apk)

    def test_source_pins_host_and_apk_identity_refuse_drift(self):
        with self.assertRaises(ValueError):
            finish(self.stage, self.apk, "b" * 64, self.instrument)
        receipt_file = self.stage / "receipt/build.json"
        receipt_file.write_text(json.dumps({**self.receipt, "source_commit": "b" * 40}))
        with self.assertRaises(ValueError):
            check_apk(self.stage, self.apk)
        receipt_file.write_text(json.dumps(self.receipt))
        (self.stage / "receipt/host-output.txt").write_text("tokens=2;hex=aa\n")
        with self.assertRaises(ValueError):
            check_apk(self.stage, self.apk)

    def test_workflow_resolves_runner_stage_inside_job_steps(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/android-gguf-acceptance.yml").read_text()
        job_header, steps = workflow.split("    steps:\n", 1)
        self.assertNotIn("runner.temp", job_header)
        self.assertNotIn("SIMPLEOFFICE_ANDROID_GGUF_STAGE", job_header)
        initializer = (
            '      - name: Set isolated runner staging path\n'
            "        run: printf 'SIMPLEOFFICE_ANDROID_GGUF_STAGE=%s/simpleoffice-gguf-acceptance\\n' "
            '"$RUNNER_TEMP" >> "$GITHUB_ENV"\n'
        )
        self.assertTrue(steps.startswith(initializer))
        self.assertEqual(1, steps.count("SIMPLEOFFICE_ANDROID_GGUF_STAGE="))
        host = steps.index('bash tools/build_gguf_native_acceptance.sh "$SIMPLEOFFICE_ANDROID_GGUF_STAGE"')
        gradle = steps.index("gradle -p tests/android-gguf-smoke --no-daemon assembleDebug")
        android = steps.index('bash tools/run_gguf_android_acceptance.sh "$SIMPLEOFFICE_ANDROID_GGUF_STAGE"')
        receipt = steps.index("path: ${{ runner.temp }}/simpleoffice-gguf-acceptance/receipt/")
        self.assertLess(len(initializer), host)
        self.assertLess(host, gradle)
        self.assertLess(gradle, android)
        self.assertLess(android, receipt)
        self.assertIn("System.getenv('SIMPLEOFFICE_ANDROID_GGUF_STAGE')",
                      (root / "tests/android-gguf-smoke/build.gradle").read_text())

    def test_workflow_native_smoke_is_separate_and_offline(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/android-gguf-acceptance.yml").read_text()
        native = (root / "tests/android-gguf-smoke/native/inference.cpp").read_text()
        decoder = (root / "android/apk/app/src/main/cpp/gguf/gguf_text_decode.hpp").read_text()
        loader = (root / "android/apk/app/src/main/cpp/gguf/gguf_cpu_model.hpp").read_text()
        host_preflight = (root / "tools/gguf_preflight_host_acceptance.py").read_text()
        manifest = (root / "tests/android-gguf-smoke/src/main/AndroidManifest.xml").read_text()
        stage = (root / "tools/build_gguf_native_acceptance.sh").read_text()
        runner = (root / "tools/run_gguf_android_acceptance.sh").read_text()
        for expected in ("workflow_dispatch:", "pull_request:", "contents: read", "receipt/", "cache-disabled: true"):
            self.assertIn(expected, workflow)
        self.assertNotIn("android/apk/build", workflow)
        self.assertNotIn("continue-on-error", workflow)
        self.assertIn(SOURCE, stage)
        self.assertIn("--max-filesize 1200000", stage)
        self.assertIn("unshare --net", stage)
        self.assertIn("-DANDROID_PLATFORM=android-28", stage)
        before = stage.index("host_model_before=$(python3")
        inference = stage.index('offline 120 "$work/host/bin/gguf_host_acceptance"')
        after = stage.index("host_model_after=$(python3")
        self.assertLess(before, inference)
        self.assertLess(inference, after)
        self.assertIn('[[ "$host_model_before" == "$host_model_after" ]]', stage)
        self.assertIn('"$host_model_before" "$host_model_after"', stage)
        self.assertIn("#if !defined(__aarch64__)", native)
        self.assertIn("llama_process", native)  # real cancellation probe
        self.assertIn('/gguf/gguf_text_decode.hpp"', native)
        self.assertIn("simpleoffice::gguf::tokenize_text(vocab, prompt, request, stop)", native)
        self.assertIn('minimum_reserve, "One day, Lily"', native)
        self.assertIn("simpleoffice::gguf::read_jni_prompt", native)
        self.assertIn("simpleoffice::gguf::write_jni_text", native)
        self.assertNotIn("NewStringUTF", native)
        self.assertIn("GgufJniTextAcceptance", workflow)
        self.assertIn("simpleoffice::gguf::decode_text(model.get(), prompt_tokens, request, stop)", native)
        self.assertIn("simpleoffice::gguf::decode_text(model.get(), long_prompt, request, stop)", native)
        for expected in ("llama_process", "llama_sampler_sample", "llama_token_to_piece",
                         "request.admits_token_count", "TextRequest::admits_piece"):
            self.assertIn(expected, decoder)
        self.assertIn("gguf_text_request_acceptance.cpp", host_preflight)
        self.assertIn("gguf_model_input_acceptance.cpp", host_preflight)
        self.assertIn("simpleoffice::gguf::CpuTextModel::load", native)
        for expected in ("open_model_input", "llama_model_load_from_file_ptr",
                         "params.n_gpu_layers = 0", "LLAMA_LOAD_MODE_NONE"):
            self.assertIn(expected, loader)
        self.assertNotIn("android.permission.INTERNET", manifest)
        self.assertIn("ro.dalvik.vm.native.bridge", runner)
        self.assertIn("Active default network", runner)
        self.assertIn("fixture_sha256", runner)

    def test_product_native_target_is_separate_from_fixture(self):
        root = Path(__file__).resolve().parents[1]
        product = root / "android/apk/app/src/main/cpp/gguf"
        cmake = (product / "CMakeLists.txt").read_text()
        options = (product / "gguf_cpu_options.cmake").read_text()
        smoke = (root / "tests/android-gguf-smoke/native/CMakeLists.txt").read_text()
        service = (root / "tests/android-gguf-smoke/src/main/java/de/simpleoffice4me/ggufsmoke/GgufIsolatedService.java").read_text()
        self.assertIn("add_library(simpleoffice_gguf SHARED gguf_native_inference.cpp)", cmake)
        self.assertIn('ANDROID_ABI STREQUAL "arm64-v8a"', cmake)
        self.assertIn("FETCHCONTENT_FULLY_DISCONNECTED ON", options)
        self.assertIn("GGML_RPC", options)
        self.assertIn("LLAMA_BUILD_SERVER", options)
        self.assertIn("gguf_cpu_options.cmake", smoke)
        self.assertIn("add_library(gguf_smoke SHARED inference.cpp)", smoke)
        self.assertNotIn("gguf_native_inference.cpp", smoke)
        self.assertIn('System.loadLibrary("simpleoffice_gguf")', service)

    def test_native_symbol_gate(self):
        stage = (Path(__file__).resolve().parents[1] / "tools/build_gguf_native_acceptance.sh").read_text()
        # Exercise the actual shell checks without an NDK or model download.
        block = stage.split('smoke_symbols=$(', 1)[1].split("\n", 1)[1]
        block = block.rsplit('\ninstall -m 0644 "$source/LICENSE"', 1)[0]
        prefix = "Java_de_simpleoffice4me_android_gguf_GgufNativeInference_"
        infer, cancel = prefix + "infer", prefix + "cancel"
        fixture = "Java_de_simpleoffice4me_ggufsmoke_fixture"

        def table(*names):
            return "\n".join("  1: 0000000000001100  16 FUNC GLOBAL DEFAULT  9 " + name for name in names)

        cases = (
            (table(infer, cancel), table(fixture), 0),
            (table(cancel), table(fixture), 1),
            (table(infer), table(fixture), 1),
            (table(infer + "_extra", cancel), table(fixture), 1),
            (table(infer, cancel).replace("DEFAULT  9 " + infer, "DEFAULT UND " + infer), table(fixture), 1),
            (table(infer, cancel).replace("FUNC GLOBAL DEFAULT  9 " + infer,
                                          "OBJECT GLOBAL DEFAULT  9 " + infer), table(fixture), 1),
            (table(infer, cancel).replace("FUNC GLOBAL DEFAULT  9 " + infer,
                                          "FUNC WEAK DEFAULT  9 " + infer), table(fixture), 1),
            (table(infer, cancel).replace("DEFAULT  9 " + infer, "HIDDEN  9 " + infer), table(fixture), 1),
            (table(infer, cancel).replace("DEFAULT  9 " + infer, "PROTECTED  9 " + infer), table(fixture), 0),
            (table(infer, infer, cancel), table(fixture), 1),
            (table(infer, cancel, fixture), table(fixture), 1),
            (table(infer, cancel), table(fixture, infer), 1),
        )
        for product_symbols, smoke_symbols, expected in cases:
            with self.subTest(product=product_symbols, fixture=smoke_symbols):
                result = subprocess.run(
                    ["bash", "-eu", "-o", "pipefail", "-c",
                     "product_symbols=$1; smoke_symbols=$2\n" + block,
                     "jni-test", product_symbols, smoke_symbols],
                    capture_output=True, text=True, timeout=5,
                )
                self.assertEqual(expected, result.returncode, result.stderr)
