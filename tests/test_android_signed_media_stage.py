"""Exercise the pre-key staging helper using disposable files and stub builders."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "stage_android_signed_media.sh"


class SignedMediaStageTests(unittest.TestCase):
    def stage(self, **overrides):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            tools = root / "tools"
            tools.mkdir()
            shutil.copyfile(SCRIPT, tools / SCRIPT.name)
            runner = root / "runner"
            runner.mkdir()
            sdk = root / "sdk"
            cmake = sdk / "ndk/30.0.16248370/build/cmake"
            cmake.mkdir(parents=True)
            (cmake / "android.toolchain.cmake").touch()
            envfile = root / "env"
            envfile.write_text("")
            onnx_input = root / "onnx-input"
            onnx_input.mkdir()
            trace = root / "trace"
            stub = {
                "install_android_ffmpeg_patchelf.sh": 'printf "patchelf\\n" >> "$TRACE"\n',
                "build_android_ffmpeg.sh": '''
test "$2" = arm64-v8a
printf "ffmpeg\\n" >> "$TRACE"
mkdir -p "$3/source"
cd "$3/source"
printf source > archive
printf license > COPYING.LGPLv2.1
printf license > LICENSE.md
sha256sum archive COPYING.LGPLv2.1 LICENSE.md > SHA256SUMS
''',
                "stage_android_ffmpeg_jnilibs.sh": '''
printf "jni\\n" >> "$TRACE"
mkdir -p "$2"
printf fixture > "$2/libffmpeg_tool.so"
printf fixture > "$2/libffprobe_tool.so"
''',
                "build_android_piper.sh": '''
test "$2" = arm64-v8a
printf "piper\\n" >> "$TRACE"
if [[ "${FAIL_PIPER:-}" == 1 ]]; then exit 7; fi
mkdir -p "$1/jni/arm64-v8a" "$1/assets/android-piper"
printf fixture > "$1/jni/arm64-v8a/libsimpleoffice_piper.so"
printf fixture > "$1/jni/arm64-v8a/libonnxruntime.so"
printf fixture > "$1/assets/android-piper/espeak-data-v1.bundle"
printf fixture > "$1/piper-corresponding-source.tar.gz"
if [[ "${EXTRA_FIXTURE:-}" == 1 ]]; then mkdir -p "$1/fixture"; fi
''',
            }
            for name, script in stub.items():
                (tools / name).write_text("set -euo pipefail\n" + script)
            env = {**os.environ, "GITHUB_ACTIONS": "true", "RUNNER_TEMP": str(runner),
                   "GITHUB_ENV": str(envfile), "ANDROID_HOME": str(sdk),
                   "SIMPLEOFFICE_ANDROID_ABI": "arm64-v8a", "SIMPLEOFFICE_ANDROID_DEVICE_SMS": "0",
                   "SIMPLEOFFICE_ANDROID_PIPER_ONNX_RELEASE_INPUT": str(onnx_input),
                   "SIMPLEOFFICE_ANDROID_PIPER_ONNX_TEST_CACHE": "", "TRACE": str(trace)}
            for key in ("SIMPLEOFFICE_RELEASE_KEYSTORE", "SIMPLEOFFICE_RELEASE_KEYSTORE_PASSWORD",
                        "SIMPLEOFFICE_RELEASE_KEY_ALIAS", "SIMPLEOFFICE_RELEASE_KEY_PASSWORD",
                        "ANDROID_RELEASE_KEYSTORE_BASE64", "ANDROID_RELEASE_KEYSTORE_PASSWORD",
                        "ANDROID_RELEASE_KEY_PASSWORD"):
                env.pop(key, None)
            env.update(overrides)
            result = subprocess.run(["bash", str(tools / SCRIPT.name)], env=env, cwd=root,
                                    capture_output=True, timeout=10)
            paths = [line.partition("=")[2] for line in envfile.read_text().splitlines()]
            return result.returncode, trace.read_text().splitlines() if trace.exists() else [], [
                Path(path).exists() for path in paths], len(list(runner.iterdir()))

    def test_builds_both_media_stages_before_exporting(self):
        self.assertEqual((0, ["patchelf", "ffmpeg", "jni", "piper"], [True] * 4, 1), self.stage())

    def test_failure_leaves_no_stage_or_export(self):
        for env in ({"FAIL_PIPER": "1"}, {"EXTRA_FIXTURE": "1"}):
            with self.subTest(env=env):
                code, trace, paths, dirs = self.stage(**env)
                self.assertNotEqual(0, code)
                self.assertEqual(["patchelf", "ffmpeg", "jni", "piper"], trace)
                self.assertEqual(([], 0), (paths, dirs))

    def test_signed_staging_rejects_missing_input_and_debug_cache_before_any_build(self):
        for env in (
            {"SIMPLEOFFICE_ANDROID_PIPER_ONNX_RELEASE_INPUT": ""},
            {"SIMPLEOFFICE_ANDROID_PIPER_ONNX_RELEASE_INPUT": "/not-the-run-artifact"},
            {"SIMPLEOFFICE_ANDROID_PIPER_ONNX_TEST_CACHE": "/debug-cache"},
        ):
            with self.subTest(env=env):
                self.assertEqual((64, [], [], 0), self.stage(**env))

    def test_wrong_variant_or_key_material_aborts_before_any_build(self):
        for env in ({"SIMPLEOFFICE_ANDROID_DEVICE_SMS": "1"},
                    {"SIMPLEOFFICE_ANDROID_ABI": "x86_64"}, {"GITHUB_ACTIONS": "false"},
                    {"ANDROID_RELEASE_KEYSTORE_BASE64": "synthetic-only"},
                    {"SIMPLEOFFICE_RELEASE_KEYSTORE": "/synthetic/path"}):
            with self.subTest(env=env):
                self.assertEqual((64, [], [], 0), self.stage(**env))
