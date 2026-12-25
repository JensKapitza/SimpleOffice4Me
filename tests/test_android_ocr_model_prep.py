"""Build-only OCR model pins never install incomplete or mismatching data."""
from __future__ import annotations

import hashlib
import io
import ssl
import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch

from tools import prepare_android_ocr_models as models


class AndroidOcrModelPrepTests(unittest.TestCase):
    def test_verified_existing_file_does_not_download_offline(self):
        fixture = b"synthetic model bytes"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "deu.traineddata").write_bytes(fixture)
            spec = {"deu.traineddata": (len(fixture), hashlib.sha256(fixture).hexdigest())}
            with patch.object(models, "MODELS", spec), patch.object(models.urllib.request, "build_opener") as builder:
                models.stage_models(path)
                builder.return_value.open.assert_not_called()

    def test_bad_download_never_overwrites_then_verified_content_is_promoted(self):
        fixture = b"synthetic model bytes"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            target = path / "deu.traineddata"
            target.write_bytes(b"known-incomplete")
            spec = {target.name: (len(fixture), hashlib.sha256(fixture).hexdigest())}
            with patch.object(models, "MODELS", spec), patch.object(models.urllib.request, "build_opener") as builder:
                download = builder.return_value.open
                for wrong in (fixture[:-1], fixture + b"!", b"A" * len(fixture)):
                    download.return_value = io.BytesIO(wrong)
                    with self.assertRaisesRegex(RuntimeError, "failed size/SHA-256"):
                        models.stage_models(path)
                    self.assertEqual(b"known-incomplete", target.read_bytes())
                self.assertEqual(3, download.call_count)
                download.return_value = io.BytesIO(fixture)
                models.stage_models(path)
                download.assert_called_with(f"{models.BASE}/{target.name}", timeout=30)
                self.assertEqual(fixture, target.read_bytes())
                self.assertEqual([target], list(path.iterdir()))

    def test_transient_http_errors_retry_only_the_pinned_url_and_close_error_body(self):
        fixture = b"synthetic model bytes"
        for code in (429, 500, 502, 503, 504):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as directory:
                path = Path(directory)
                target = path / "deu.traineddata"
                spec = {target.name: (len(fixture), hashlib.sha256(fixture).hexdigest())}
                url = f"{models.BASE}/{target.name}"
                body = io.BytesIO(b"network error")
                response = io.BytesIO(fixture)
                error = models.urllib.error.HTTPError(url, code, "test", {}, body)
                with patch.object(models, "MODELS", spec), patch.object(models.urllib.request, "build_opener") as builder, patch.object(models.time, "sleep") as sleep:
                    download = builder.return_value.open
                    download.side_effect = [error, response]
                    models.stage_models(path)
                self.assertEqual([call(url, timeout=30)] * 2, download.call_args_list)
                self.assertIsInstance(builder.call_args.args[0], models.NoRedirect)
                sleep.assert_called_once_with(1)
                self.assertTrue(body.closed)
                self.assertTrue(response.closed)
                self.assertEqual(fixture, target.read_bytes())
                self.assertEqual([target], list(path.iterdir()))

    def test_wrapped_open_and_direct_read_timeouts_retry_with_bounded_delays(self):
        class ReadTimeout(io.BytesIO):
            def read(self, size=-1):
                raise TimeoutError("read timed out")

        fixture = b"synthetic model bytes"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            target = path / "deu.traineddata"
            spec = {target.name: (len(fixture), hashlib.sha256(fixture).hexdigest())}
            url = f"{models.BASE}/{target.name}"
            timed_out = ReadTimeout(b"")
            response = io.BytesIO(fixture)
            with patch.object(models, "MODELS", spec), patch.object(models.urllib.request, "build_opener") as builder, patch.object(models.time, "sleep") as sleep:
                download = builder.return_value.open
                download.side_effect = [models.urllib.error.URLError(TimeoutError("open timed out")), timed_out, response]
                models.stage_models(path)
            self.assertEqual([call(url, timeout=30)] * 3, download.call_args_list)
            self.assertEqual([call(1), call(2)], sleep.call_args_list)
            self.assertTrue(timed_out.closed)
            self.assertTrue(response.closed)
            self.assertEqual(fixture, target.read_bytes())
            self.assertEqual([target], list(path.iterdir()))

    def test_repeated_service_unavailability_stops_after_five_attempts(self):
        fixture = b"synthetic model bytes"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            target = path / "deu.traineddata"
            target.write_bytes(b"known-incomplete")
            spec = {target.name: (len(fixture), hashlib.sha256(fixture).hexdigest())}
            url = f"{models.BASE}/{target.name}"
            bodies = [io.BytesIO(b"network error") for _ in range(5)]
            errors = [models.urllib.error.HTTPError(url, 503, "test", {}, body) for body in bodies]
            with patch.object(models, "MODELS", spec), patch.object(models.urllib.request, "build_opener") as builder, patch.object(models.time, "sleep") as sleep:
                download = builder.return_value.open
                download.side_effect = errors
                with self.assertRaises(models.urllib.error.HTTPError) as raised:
                    models.stage_models(path)
                self.assertIs(raised.exception, errors[-1])
                raised.exception.close()
            self.assertEqual([call(url, timeout=30)] * 5, download.call_args_list)
            self.assertEqual([call(1), call(2), call(8), call(24)], sleep.call_args_list)
            self.assertTrue(all(body.closed for body in bodies))
            self.assertEqual(b"known-incomplete", target.read_bytes())
            self.assertEqual([target], list(path.iterdir()))

    def test_saturated_backend_accepts_verified_success_after_three_503s(self):
        fixture = b"synthetic model bytes"
        url = f"{models.BASE}/deu.traineddata"
        bodies = [io.BytesIO(b"busy") for _ in range(3)]
        errors = [models.urllib.error.HTTPError(url, 503, "busy", {}, body) for body in bodies]
        with tempfile.TemporaryDirectory() as directory:
            spec = {"deu.traineddata": (len(fixture), hashlib.sha256(fixture).hexdigest())}
            with patch.object(models, "MODELS", spec), patch.object(models.urllib.request, "build_opener") as builder, patch.object(models.time, "sleep") as sleep:
                builder.return_value.open.side_effect = errors + [io.BytesIO(fixture)]
                models.stage_models(Path(directory))
            self.assertEqual([call(1), call(2), call(8)], sleep.call_args_list)
            self.assertTrue(all(body.closed for body in bodies))
            self.assertEqual(fixture, (Path(directory) / "deu.traineddata").read_bytes())

    def test_verified_cache_hit_stages_pinned_copy_without_network(self):
        fixture = b"synthetic model bytes"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache, dest = root / "cache", root / "output"
            cache.mkdir()
            (cache / "deu.traineddata").write_bytes(fixture)
            spec = {"deu.traineddata": (len(fixture), hashlib.sha256(fixture).hexdigest())}
            with patch.object(models, "MODELS", spec), patch.object(models.urllib.request, "build_opener") as builder:
                models.stage_models(dest, cache=cache)
                builder.return_value.open.assert_not_called()
            self.assertEqual(fixture, (dest / "deu.traineddata").read_bytes())
            self.assertEqual(fixture, (cache / "deu.traineddata").read_bytes())

    def test_wrong_cache_bytes_are_not_installed_and_use_pinned_download(self):
        fixture = b"synthetic model bytes"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache, dest = root / "cache", root / "output"
            cache.mkdir()
            (cache / "deu.traineddata").write_bytes(b"X" * len(fixture))
            spec = {"deu.traineddata": (len(fixture), hashlib.sha256(fixture).hexdigest())}
            with patch.object(models, "MODELS", spec), patch.object(models.urllib.request, "build_opener") as builder:
                builder.return_value.open.return_value = io.BytesIO(fixture)
                models.stage_models(dest, cache=cache)
                builder.return_value.open.assert_called_once_with(f"{models.BASE}/deu.traineddata", timeout=30)
            self.assertEqual(fixture, (dest / "deu.traineddata").read_bytes())
            self.assertEqual(b"X" * len(fixture), (cache / "deu.traineddata").read_bytes())

    def test_ci_revalidates_same_cache_before_gradle_and_signing(self):
        root = Path(__file__).resolve().parents[1]
        key = "key: android-ocr-models-v1-${{ hashFiles('tools/prepare_android_ocr_models.py') }}"
        paths = (("android-apk-build.yml", "Build debug APK and ephemeral signed release smoke APK"),
                 ("android-apk-release.yml", "Run debug unit tests before signing"))
        for filename, build_step in paths:
            with self.subTest(filename=filename):
                workflow = (root / ".github" / "workflows" / filename).read_text()
                start = workflow.index("name: Restore pinned Android OCR model cache")
                verified = workflow.index("name: Verify pinned OCR model cache before Gradle", start)
                build = workflow.index("name: " + build_step, verified)
                block = workflow[start:build]
                self.assertIn(key, block)
                self.assertNotIn("restore-keys", block)
                self.assertNotIn("continue-on-error", block)
                self.assertIn('tools/prepare_android_ocr_models.py --output "$cache"', block)
                self.assertIn('SIMPLEOFFICE_ANDROID_OCR_MODEL_CACHE=$cache', block)
                self.assertLess(start, verified)
                self.assertLess(verified, build)
                if filename == "android-apk-release.yml":
                    self.assertLess(build, workflow.index("name: Restore release keystore from secrets"))

    def test_redirect_permanent_http_certificate_and_dns_errors_do_not_retry(self):
        fixture = b"synthetic model bytes"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            target = path / "deu.traineddata"
            target.write_bytes(b"known-incomplete")
            spec = {target.name: (len(fixture), hashlib.sha256(fixture).hexdigest())}
            url = f"{models.BASE}/{target.name}"
            errors = (
                models.urllib.error.HTTPError(url, 302, "redirect", {}, io.BytesIO()),
                models.urllib.error.HTTPError(url, 404, "not found", {}, io.BytesIO()),
                models.urllib.error.URLError(ssl.SSLCertVerificationError("certificate mismatch")),
                models.urllib.error.URLError(OSError("DNS lookup failed")),
            )
            for error in errors:
                with self.subTest(error=type(error).__name__), patch.object(models, "MODELS", spec), patch.object(models.urllib.request, "build_opener") as builder, patch.object(models.time, "sleep") as sleep:
                    download = builder.return_value.open
                    download.side_effect = error
                    with self.assertRaises(type(error)) as raised:
                        models.stage_models(path)
                    self.assertIs(raised.exception, error)
                    if isinstance(error, models.urllib.error.HTTPError):
                        error.close()
                    download.assert_called_once_with(url, timeout=30)
                    self.assertIsInstance(builder.call_args.args[0], models.NoRedirect)
                    sleep.assert_not_called()
                    self.assertEqual(b"known-incomplete", target.read_bytes())
                    self.assertEqual([target], list(path.iterdir()))
