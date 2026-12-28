"""Run the real Piper acceptance result gate against disposable adb output."""
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import tempfile
import threading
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

    def _release_offline_gate(self, reports, *, airplane="1", expected_avd=True, modem_status="OK", phase="pdf"):
        runner = _RUNNER.read_text(encoding="utf-8")
        boundary = runner.index('a install "$apk"')
        if "# Recheck release-media isolation" in runner:
            gate = runner[runner.index("# Recheck release-media isolation"):boundary]
            gate = gate[:gate.index('if [[ "$release_rehearsal" == true ]]')]
            gate += 'prepare_release_media_offline "$PHASE"\n'
        else:
            gate = runner[runner.index("a shell cmd connectivity airplane-mode enable"):boundary]
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            (root / "trace").touch()
            for index, report in enumerate(reports, 1):
                (root / f"report-{index}").write_text(report, encoding="utf-8")
            adb = root / "adb"
            adb.write_text(
                """#!/usr/bin/env bash
set -eu
[[ "$1" == -s && "$2" == emulator-5572 ]] || exit 52
shift 2
printf '%s\\n' "$*" >> "$FIXTURE/trace"
case "$*" in
    "shell getprop ro.boot.qemu.avd_name") printf '%s\\n' "$AVD_VALUE" ;;
    "shell cmd connectivity airplane-mode enable"|"shell svc wifi disable"|"shell svc data disable") ;;
    "emu gsm data unregistered") printf '%s\\n' "$MODEM_STATUS" ;;
    "shell settings get global airplane_mode_on") printf '%s\\n' "$AIRPLANE_VALUE" ;;
    "shell dumpsys -t 4 connectivity")
        counter=0
        if [[ -f "$FIXTURE/counter" ]]; then read -r counter < "$FIXTURE/counter"; fi
        ((counter+=1))
        printf '%s\\n' "$counter" > "$FIXTURE/counter"
        if ((counter > REPORT_COUNT)); then counter=$REPORT_COUNT; fi
        cat -- "$FIXTURE/report-$counter"
        ;;
    *) exit 53 ;;
esac
""", encoding="utf-8",
            )
            adb.chmod(0o700)
            result = subprocess.run(
                ["bash", "-c",
                 'set -euo pipefail\nadb="$FIXTURE/adb"\nserial=emulator-5572\navd=disposable\n'
                 'emulator_pid=$$\nsleep() { :; }\n'
                 'a() { "$adb" -s "$serial" "$@"; }\nproperty() { a shell getprop "$1"; }\n'
                 + gate + 'echo instrumentation_would_start\n'],
                env={**os.environ, "FIXTURE": name, "REPORT_COUNT": str(len(reports)),
                     "AIRPLANE_VALUE": airplane, "MODEM_STATUS": modem_status, "PHASE": phase,
                     "AVD_VALUE": "disposable" if expected_avd else "unrelated"},
                capture_output=True, text=True, timeout=8, check=False,
            )
            return result, (root / "trace").read_text(encoding="utf-8").splitlines()

    def test_release_media_does_not_instrument_with_a_still_active_default(self):
        report = ("Active default network: 123\n"
                  "  NetworkAgentInfo{ network{123} nc{[ Transports: WIFI "
                  "Capabilities: INTERNET SSID: never-log-this ]}}\n")
        result, calls = self._release_offline_gate([report])
        self.assertNotEqual(0, result.returncode)
        self.assertNotIn("instrumentation_would_start", result.stdout)
        self.assertIn("airplane=on default=wifi", result.stderr)
        self.assertNotIn("never-log-this", result.stderr)
        self.assertIn("emu gsm data unregistered", calls)
        self.assertEqual(12, calls.count("shell dumpsys -t 4 connectivity"))

    def test_release_proves_two_consecutive_offline_reads_and_rechecks_each_stage(self):
        none = "  Active default network: none\r\n"
        transient = "Active default network: 456\n"
        for phase in ("before-install", "piper", "ffmpeg", "pdf"):
            with self.subTest(phase=phase):
                result, calls = self._release_offline_gate([none, transient, none, none], phase=phase)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertIn(f"offline: {phase} airplane=on default=none", result.stdout)
                self.assertIn("instrumentation_would_start", result.stdout)
                self.assertEqual(4, calls.count("shell dumpsys -t 4 connectivity"))
        script = _RUNNER.read_text(encoding="utf-8")
        self.assertLess(script.index("prepare_release_media_offline piper"), script.index("am instrument -w -r"))
        self.assertLess(script.index('prepare_release_media_offline "$stage"'), script.index("timeout 180"))
        self.assertIn("'simpleoffice_ffmpeg_apk=pass' ffmpeg", script)
        self.assertIn("'simpleoffice_pdf_ocr_android=pass' pdf", script)

    def test_release_does_not_treat_missing_or_ambiguous_network_state_as_offline(self):
        for report in ("", "Active default network: unknown\n", "Active default network: none\n" * 2):
            with self.subTest(report=report):
                result, _ = self._release_offline_gate([report])
                self.assertNotEqual(0, result.returncode)
                self.assertIn("airplane=on default=unknown", result.stderr)
                self.assertNotIn("instrumentation_would_start", result.stdout)
        result, calls = self._release_offline_gate(["Active default network: none\n"], airplane="0")
        self.assertNotEqual(0, result.returncode)
        self.assertIn("airplane=off default=none", result.stderr)
        self.assertIn("shell settings get global airplane_mode_on", calls)

    def test_release_does_not_modify_an_unrelated_device_or_trust_console_alone(self):
        none = "Active default network: none\n"
        result, calls = self._release_offline_gate([none], expected_avd=False)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("require the disposable AVD", result.stderr)
        self.assertEqual(["shell getprop ro.boot.qemu.avd_name"], calls)

        result, calls = self._release_offline_gate([none, none], modem_status="KO: no modem available")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("modem unregister not confirmed", result.stderr)
        self.assertNotIn("no modem available", result.stderr)
        self.assertEqual(2, calls.count("shell dumpsys -t 4 connectivity"))

    @unittest.skipUnless(shutil.which("curl") and shutil.which("openssl"), "curl/TLS fixtures required")
    def test_pinned_onnx_notices_retry_transient_http_and_fail_closed(self):
        recipe = (_RUNNER.parent / "build_android_piper.sh").read_text(encoding="utf-8")
        block = recipe[recipe.index("ort_source="):recipe.index("# Preserve deterministic gzip bytes")]
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            cert, key = root / "cert.pem", root / "key.pem"
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                 "-subj", "/CN=raw.githubusercontent.com", "-addext",
                 "subjectAltName=DNS:raw.githubusercontent.com", "-keyout", str(key), "-out", str(cert)],
                check=True, capture_output=True, timeout=10,
            )
            for fixture, responses, expected, installed in (
                ("transient", [(503, b"temporary"), (200, b"license"),
                               (503, b"temporary"), (200, b"notices")], 0,
                 {"ONNX-LICENSE": b"license", "ONNX-ThirdPartyNotices.txt": b"notices"}),
                ("permanent", [(404, b"missing")], 1, {}),
                ("empty", [(200, b"")], 1, {}),
            ):
                with self.subTest(fixture=fixture):
                    result, paths, files = self._run_notice_fixture(root / fixture, cert, key, block, responses)
                    self.assertEqual(expected == 0, result.returncode == 0, result.stderr)
                    prefix = "/microsoft/onnxruntime/f2c39fe2f838cf35ce7da92824f5a5e3ee6e88a7/"
                    leaves = ["LICENSE", "LICENSE", "ThirdPartyNotices.txt", "ThirdPartyNotices.txt"] \
                        if expected == 0 else ["LICENSE"]
                    self.assertEqual([prefix + item for item in leaves], paths)
                    self.assertEqual(installed, files)
                    if fixture == "permanent":
                        self.assertIn("notice download failed: LICENSE", result.stderr)
                    if fixture == "empty":
                        self.assertIn("notice is empty: LICENSE", result.stderr)
            # Bound retry budget; do not broaden to permanent errors or allow redirects.
            for flag in ("--fail", "--proto '=https'", "--retry 4", "--retry-max-time 120",
                         "--connect-timeout 15", "--max-time 60"):
                self.assertIn(flag, block)
            self.assertNotIn("--retry-all-errors", block)
            self.assertNotIn("--location", block)

    def _run_notice_fixture(self, root, cert, key, block, responses):
        root.mkdir()
        (root / "work").mkdir()
        assets = root / "assets"
        (assets / "licenses").mkdir(parents=True)
        paths = []
        replies = iter(responses)

        class NoticeHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                paths.append(self.path)
                code, payload = next(replies, (500, b"unexpected extra request"))
                self.send_response(code)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *_):
                pass

        # Real curl TLS and retry semantics, but every request is forced to loopback.
        # Reject any URL other than the two expected pinned notices before executing curl.
        with HTTPServer(("127.0.0.1", 0), NoticeHandler) as server:
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.minimum_version = ssl.TLSVersion.TLSv1_2
            tls.load_cert_chain(cert, key)
            server.socket = tls.wrap_socket(server.socket, server_side=True)
            server_thread = threading.Thread(target=server.serve_forever, daemon=True)
            server_thread.start()
            try:
                stub = root / "curl"
                stub.write_text(
                    '#!/bin/sh\n'
                    'set -eu\n'
                    'for arg do case "$arg" in *://*) case "$arg" in '
                    'https://raw.githubusercontent.com/microsoft/onnxruntime/f2c39fe2f838cf35ce7da92824f5a5e3ee6e88a7/LICENSE|'
                    'https://raw.githubusercontent.com/microsoft/onnxruntime/f2c39fe2f838cf35ce7da92824f5a5e3ee6e88a7/ThirdPartyNotices.txt) ;; '
                    '*) exit 54;; esac;; esac; done\n'
                    'exec "$REAL_CURL" --disable --noproxy "*" --cacert "$CERT" '
                    '--connect-to "raw.githubusercontent.com:443:127.0.0.1:$PORT" "$@"\n',
                    encoding="utf-8",
                )
                stub.chmod(0o700)
                result = subprocess.run(
                    ["bash", "-c", 'set -euo pipefail\nwork="$WORK"\npiper_assets="$ASSETS"\nort_version=1.30.0\n' + block],
                    env={**os.environ, "PATH": str(root) + os.pathsep + os.environ["PATH"],
                         "REAL_CURL": shutil.which("curl"), "CERT": str(cert), "PORT": str(server.server_port),
                         "WORK": str(root / "work"), "ASSETS": str(assets)},
                    capture_output=True, text=True, timeout=15, check=False,
                )
            finally:
                server.shutdown()
                server_thread.join(timeout=3)
        return result, paths, {path.name: path.read_bytes() for path in (assets / "licenses").iterdir()}

    def _release_onnx_fixture(self, root):
        import re
        recipe = (_RUNNER.parent / "fetch_android_piper_onnx.sh").read_text(encoding="utf-8")
        artifact = b"synthetic release AAR"
        digest = hashlib.sha1(artifact).hexdigest()
        recipe, pins = re.subn(r"^ort_sha=[0-9a-f]{64}$", "ort_sha=" + hashlib.sha256(artifact).hexdigest(),
                               recipe, flags=re.MULTILINE)
        self.assertEqual(1, pins)
        script = root / "recipe.sh"
        script.write_text(recipe, encoding="utf-8")
        trace = root / "trace"
        trace.touch()
        stub = root / "curl"
        stub.write_text(
            '#!/bin/sh\n'
            'set -eu\n'
            'case " $* " in *" --retry 4 --retry-delay 15 --retry-max-time 120 "*) ;; *) exit 52;; esac\n'
            'for arg do case "$arg" in -o) output_next=1;; https://*) url=$arg;; *) '
            'if [ "${output_next:-0}" = 1 ]; then output=$arg; output_next=0; fi;; esac; done\n'
            'printf "%s\n" "$url" >> "$TRACE"\n'
            'if [ "${FAIL_429:-0}" = 1 ]; then echo "curl: (22) HTTP 429" >&2; exit 22; fi\n'
            'case "$url" in '
            'https://repo.maven.apache.org/maven2/com/microsoft/onnxruntime/onnxruntime-android/1.30.0/onnxruntime-android-1.30.0.aar) '
            'printf "%s" "$PAYLOAD" > "$output";; '
            'https://repo.maven.apache.org/maven2/com/microsoft/onnxruntime/onnxruntime-android/1.30.0/onnxruntime-android-1.30.0.aar.sha1) '
            'printf "%s" "$PUBLISHER" > "$output";; *) exit 53;; esac\n',
            encoding="utf-8",
        )
        stub.chmod(0o700)
        env = {**os.environ, "PATH": str(root) + os.pathsep + os.environ["PATH"],
               "TRACE": str(trace), "PAYLOAD": artifact.decode(), "PUBLISHER": digest,
               "SIMPLEOFFICE_ANDROID_PIPER_ONNX_TEST_CACHE": ""}

        def fetch(mode, source, **overrides):
            output = Path(tempfile.mkdtemp(dir=root))
            result = subprocess.run(
                ["bash", str(script), str(output), mode, str(source)], env={**env, **overrides},
                capture_output=True, text=True, timeout=5, check=False,
            )
            return result, output

        return trace, fetch, artifact, digest

    def test_release_onnx_cold_acquire_warm_reuse_and_consume_without_network(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            trace, fetch, artifact, digest = self._release_onnx_fixture(root)
            cache = root / "release-cache"
            aar = "onnxruntime-android-1.30.0.aar"
            cold, first = fetch("--release-cache", cache)
            self.assertEqual(0, cold.returncode, cold.stderr)
            self.assertEqual({aar, "ort.sha1"}, {p.name for p in cache.iterdir()})
            self.assertEqual(artifact, (cache / aar).read_bytes())
            self.assertEqual(digest, (cache / "ort.sha1").read_text())
            self.assertEqual(2, len(trace.read_text().splitlines()))
            warm, second = fetch("--release-cache", cache, FAIL_429="1")
            self.assertEqual(0, warm.returncode, warm.stderr)
            # Same-run artifact is a verified acquisition output, not the cache directory.
            consumed, third = fetch("--release-input", second, FAIL_429="1")
            self.assertEqual(0, consumed.returncode, consumed.stderr)
            self.assertIn("Verified current-run ONNX Runtime release input", consumed.stdout)
            self.assertEqual(artifact, (third / aar).read_bytes())
            self.assertEqual(digest, (third / "ort.sha1").read_text())
            self.assertEqual(2, len(trace.read_text().splitlines()), "warm input makes no curl call")
            self.assertEqual(artifact, (first / aar).read_bytes())
            # A cold upstream 429 goes through one existing bounded curl invocation,
            # then stops; no mirror, checksum request, retry loop or cache publication.
            failed_cache = root / "failed-cache"
            rate_limited, _ = fetch("--release-cache", failed_cache, FAIL_429="1")
            self.assertNotEqual(0, rate_limited.returncode)
            self.assertIn("HTTP 429", rate_limited.stderr)
            self.assertEqual(3, len(trace.read_text().splitlines()))
            self.assertFalse(failed_cache.exists())

    def test_release_onnx_rejects_tamper_partial_symlink_and_debug_cache_without_fallback(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            trace, fetch, artifact, digest = self._release_onnx_fixture(root)
            aar = "onnxruntime-android-1.30.0.aar"
            acquired, source = fetch("--release-cache", root / "valid-cache")
            self.assertEqual(0, acquired.returncode, acquired.stderr)
            initial = trace.read_text()
            self.assertEqual(2, len(initial.splitlines()))
            for case in ("missing", "partial", "tampered-aar", "tampered-sha1", "extra", "symlink", "debug-cache"):
                with self.subTest(case=case):
                    candidate = root / case
                    if case != "missing":
                        candidate.mkdir()
                        (candidate / aar).write_bytes(artifact)
                        if case != "partial":
                            (candidate / "ort.sha1").write_text(digest)
                    if case == "tampered-aar":
                        (candidate / aar).write_bytes(b"tampered")
                    if case == "tampered-sha1":
                        (candidate / "ort.sha1").write_text("0" * 40)
                    if case == "extra":
                        (candidate / "unexpected").write_text("untrusted")
                    if case == "symlink":
                        (candidate / aar).unlink()
                        (candidate / aar).symlink_to(source / aar)
                    overrides = {"SIMPLEOFFICE_ANDROID_PIPER_ONNX_TEST_CACHE": str(source)} if case == "debug-cache" else {}
                    rejected, _ = fetch("--release-input", candidate, **overrides)
                    self.assertNotEqual(0, rejected.returncode)
                    self.assertEqual(initial, trace.read_text(), "invalid release input must not fall back")
                    if case not in ("missing", "debug-cache"):
                        cache_rejected, _ = fetch("--release-cache", candidate, FAIL_429="1")
                        self.assertNotEqual(0, cache_rejected.returncode)
                        self.assertEqual(initial, trace.read_text(), "invalid cache must not trigger upstream")
            link = root / "link"
            link.symlink_to(source, target_is_directory=True)
            self.assertNotEqual(0, fetch("--release-input", link)[0].returncode)
            self.assertEqual(initial, trace.read_text())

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
