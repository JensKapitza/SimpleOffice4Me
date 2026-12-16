"""Run the real Piper acceptance result gate against disposable adb output."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


_RUNNER = Path(__file__).resolve().parents[1] / "tools/run_android_piper_acceptance.sh"
_MARKER = "INSTRUMENTATION_RESULT: stream=PIPER_NATIVE_OFFLINE_ACCEPTANCE_OK"


@unittest.skipUnless(os.name == "posix" and shutil.which("bash") and shutil.which("timeout"),
                     "POSIX command fixtures required")
class AndroidPiperAcceptanceRunnerTests(unittest.TestCase):
    def _gate(self, lines, status=0):
        script = _RUNNER.read_text(encoding="utf-8")
        footer = script[script.index("# -r is required:"):]
        with tempfile.TemporaryDirectory() as name:
            stub = Path(name) / "adb"
            stub.write_text(
                '#!/bin/sh\n'
                'test "$*" = "-s fixture shell am instrument -w -r fixture/Runner" || exit 52\n'
                'printf "%s" "$ADB_OUTPUT"\n'
                'exit "$ADB_STATUS"\n',
                encoding="utf-8",
            )
            stub.chmod(0o700)
            return subprocess.run(
                ["bash", "-c", 'set -euo pipefail\n'
                 'adb="$ANDROID_USER_HOME/adb"\nserial=fixture\ncomponent=fixture/Runner\n'
                 'ffmpeg_test_apk=\npdf_test_apk=\n' + footer],
                env={**os.environ, "ANDROID_USER_HOME": name, "ADB_OUTPUT": lines, "ADB_STATUS": str(status)},
                capture_output=True, text=True, timeout=5, check=False,
            )

    def test_exact_raw_marker_and_single_final_success_code_pass(self):
        result = self._gate(f"{_MARKER}\r\nINSTRUMENTATION_CODE: -1\r\n")
        self.assertEqual(0, result.returncode, result.stderr)

    def test_only_marker_or_false_success_code_do_not_pass(self):
        for suffix in ("", "INSTRUMENTATION_CODE: 0\n", "INSTRUMENTATION_CODE: -1\nINSTRUMENTATION_CODE: 0\n"):
            with self.subTest(suffix=suffix):
                result = self._gate(f"{_MARKER}\n{suffix}")
                self.assertNotEqual(0, result.returncode)
                self.assertIn("single success code", result.stderr)

    def test_payload_and_transport_failure_are_both_rejected(self):
        self.assertNotEqual(0, self._gate("INSTRUMENTATION_CODE: -1\n").returncode)
        self.assertNotEqual(0, self._gate(f"{_MARKER}\nINSTRUMENTATION_CODE: -1\n", status=2).returncode)

    def test_pinned_onnx_download_retries_both_files_and_rejects_changed_bytes(self):
        recipe = (_RUNNER.parent / "fetch_android_piper_onnx.sh").read_text(encoding="utf-8")
        artifact = b"synthetic AAR fixture"
        import re
        recipe, pins = re.subn(r"^ort_sha=[0-9a-f]{64}$", "ort_sha=" + hashlib.sha256(artifact).hexdigest(),
                               recipe, flags=re.MULTILINE)
        self.assertEqual(1, pins)
        with tempfile.TemporaryDirectory() as name:
            stub = Path(name) / "curl"
            stub.write_text(
                '#!/bin/sh\n'
                'case " $* " in *" --retry 4 --retry-delay 15 --retry-max-time 120 "*) ;; *) exit 52;; esac\n'
                'for arg do case "$arg" in -o) output_next=1;; https://*) url=$arg;; *) '
                'if [ "${output_next:-0}" = 1 ]; then output=$arg; output_next=0; fi;; esac; done\n'
                'case "$url" in '
                'https://repo.maven.apache.org/maven2/com/microsoft/onnxruntime/onnxruntime-android/*.aar) '
                'printf "%s" "$PAYLOAD" > "$output";; '
                'https://repo.maven.apache.org/maven2/com/microsoft/onnxruntime/onnxruntime-android/*.aar.sha1) '
                'printf "%s" "$PUBLISHER" > "$output";; *) exit 53;; esac\n',
                encoding="utf-8",
            )
            stub.chmod(0o700)
            digest = hashlib.sha1(artifact).hexdigest()
            base = Path(name)
            recipe_path = base / "recipe.sh"
            recipe_path.write_text(recipe, encoding="utf-8")
            output = base / "output"
            output.mkdir()
            env = {**os.environ, "PATH": name + os.pathsep + os.environ["PATH"],
                   "SIMPLEOFFICE_ANDROID_PIPER_ONNX_TEST_CACHE": ""}

            def fetch(**values):
                return subprocess.run(
                    ["bash", str(recipe_path), str(output)],
                    env={**env, **values}, capture_output=True, text=True, timeout=5, check=False,
                )

            for payload, publisher, valid in (
                (artifact.decode(), digest, True),
                ("changed artifact", digest, False),
                (artifact.decode(), "0" * 40, False),
            ):
                with self.subTest(payload=payload, publisher=publisher):
                    result = fetch(PAYLOAD=payload, PUBLISHER=publisher)
                    self.assertEqual(valid, result.returncode == 0, result.stderr)

            cache = base / "cache"
            env["SIMPLEOFFICE_ANDROID_PIPER_ONNX_TEST_CACHE"] = str(cache)
            rejected = fetch(PAYLOAD="changed artifact", PUBLISHER=digest)
            self.assertNotEqual(0, rejected.returncode)
            self.assertFalse(cache.exists(), "must not cache a failed validation")
            cold = fetch(PAYLOAD=artifact.decode(), PUBLISHER=digest)
            self.assertEqual(0, cold.returncode, cold.stderr)
            archive, = cache.glob("*.aar")
            self.assertEqual(artifact, archive.read_bytes())
            self.assertEqual(digest, (cache / "ort.sha1").read_text(encoding="ascii"))

            stub.write_text('#!/bin/sh\nexit 52\n', encoding="utf-8")
            for file in output.iterdir():
                file.unlink()
            warm = fetch()
            self.assertEqual(0, warm.returncode, warm.stderr)
            self.assertIn("Verified cached ONNX Runtime", warm.stdout)
            self.assertEqual(artifact, (output / archive.name).read_bytes())
            for path, invalid in ((archive, b"tampered"), (cache / "ort.sha1", b"0" * 40)):
                with self.subTest(path=path.name):
                    saved = path.read_bytes()
                    path.write_bytes(invalid)
                    checked = fetch()
                    self.assertNotEqual(0, checked.returncode, checked.stderr)
                    self.assertNotIn("Fetching", checked.stdout)
                    path.write_bytes(saved)
            (cache / "ort.sha1").unlink()
            self.assertNotEqual(0, fetch().returncode, "partial cache must fail closed")
