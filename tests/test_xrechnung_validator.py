import hashlib
import http.client
import io
import os
import tempfile
import unittest
from urllib.error import HTTPError, URLError
import zipfile
from pathlib import Path
from unittest import mock

from app import xrechnung_validation
from tools import install_xrechnung_validator as installer


def _prepared_upstream_fixture(path: Path) -> bytes:
    """Apply the same XRechnung spec-id filtering as the upstream Ant build."""
    payload = path.read_bytes()
    marker = b"@xrechnung.spec.id@"
    if marker not in payload:
        raise AssertionError(f"upstream fixture no longer contains expected marker: {path.name}")
    prepared = payload.replace(marker, installer.XRECHNUNG_SPEC_ID.encode("utf-8"))
    if marker in prepared:
        raise AssertionError(f"XRechnung fixture marker replacement failed: {path.name}")
    return prepared


def _config_zip(*, unsafe_name: str = "") -> bytes:
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(unsafe_name or "scenarios.xml", "<scenarios />")
        archive.writestr("resources/rules.xsl", "<xsl:stylesheet xmlns:xsl='http://www.w3.org/1999/XSL/Transform' version='1.0' />")
    return target.getvalue()


class XRechnungInstallerTests(unittest.TestCase):
    def _paths(self, root: Path):
        runtime = root / ".runtime-tools"
        return runtime, runtime / "validator.jar", runtime / "config"

    def test_pinned_install_verifies_jar_and_every_configuration_file(self):
        jar = b"synthetic validator jar"
        config = _config_zip()
        with tempfile.TemporaryDirectory() as temp:
            runtime, jar_target, config_dir = self._paths(Path(temp))
            with mock.patch.object(installer, "RUNTIME_DIR", runtime), \
                 mock.patch.object(installer, "JAR_TARGET", jar_target), \
                 mock.patch.object(installer, "CONFIG_DIR", config_dir), \
                 mock.patch.object(installer, "JAR_SHA256", hashlib.sha256(jar).hexdigest()), \
                 mock.patch.object(installer, "CONFIG_SHA256", hashlib.sha256(config).hexdigest()), \
                 mock.patch.object(installer, "_download", side_effect=[jar, config]), \
                 mock.patch.object(installer.shutil, "which", return_value="/usr/bin/java"):
                installed = installer.install()
                verified = installer.verify_installation()

            self.assertEqual(verified, installed)
            self.assertEqual(jar, jar_target.read_bytes())
            self.assertTrue((config_dir / "scenarios.xml").is_file())
            self.assertTrue((config_dir / "resources" / "rules.xsl").is_file())

    def test_configuration_tampering_fails_closed(self):
        jar = b"synthetic validator jar"
        config = _config_zip()
        with tempfile.TemporaryDirectory() as temp:
            runtime, jar_target, config_dir = self._paths(Path(temp))
            patches = (
                mock.patch.object(installer, "RUNTIME_DIR", runtime),
                mock.patch.object(installer, "JAR_TARGET", jar_target),
                mock.patch.object(installer, "CONFIG_DIR", config_dir),
                mock.patch.object(installer, "JAR_SHA256", hashlib.sha256(jar).hexdigest()),
                mock.patch.object(installer, "CONFIG_SHA256", hashlib.sha256(config).hexdigest()),
                mock.patch.object(installer, "_download", side_effect=[jar, config]),
                mock.patch.object(installer.shutil, "which", return_value="/usr/bin/java"),
            )
            for patcher in patches:
                patcher.start()
                self.addCleanup(patcher.stop)
            installer.install()
            (config_dir / "scenarios.xml").write_text("<tampered />", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "checksum changed"):
                installer.verify_installation()

    def test_archive_path_traversal_is_rejected(self):
        payload = _config_zip(unsafe_name="../outside.xml")
        with tempfile.TemporaryDirectory() as temp:
            destination = Path(temp) / "config"
            destination.mkdir()
            with self.assertRaisesRegex(RuntimeError, "unsafe path"):
                installer._extract_configuration(payload, destination)
            self.assertFalse((Path(temp) / "outside.xml").exists())

    def test_archive_rejects_windows_drive_and_stream_paths_before_writing(self):
        for name in ("C:/outside.xml", "C:outside.xml", "resources/D:outside.xml",
                     "resources/rules.xsl:stream", "C:\\outside.xml"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temp:
                destination = Path(temp) / "config"
                destination.mkdir()
                with self.assertRaisesRegex(RuntimeError, "unsafe path"):
                    installer._extract_configuration(_config_zip(unsafe_name=name), destination)
                self.assertEqual([], list(destination.iterdir()))

    def test_download_rejects_unpinned_url_before_network(self):
        with mock.patch.object(installer._OPENER, "open") as opener:
            with self.assertRaisesRegex(RuntimeError, "not allowed"):
                installer._download(
                    "https://github.com/itplr-kosit/validator/releases/latest/download/validator.jar",
                    max_bytes=1024,
                )
            opener.assert_not_called()


    def test_pinned_download_retries_temporary_http_status_once(self):
        def error(code):
            return HTTPError("https://example.invalid/signed?token=fixture", code, "", {}, io.BytesIO())

        for code in (429, 502, 503):
            with self.subTest(code=code):
                response = mock.MagicMock()
                body = response.__enter__.return_value
                body.geturl.return_value = installer.JAR_URL
                body.headers = http.client.HTTPMessage()
                body.headers["Content-Length"] = "3"
                body.read.return_value = b"jar"
                with mock.patch.object(installer._OPENER, "open", side_effect=[error(code), response]) as opener, \
                     mock.patch.object(installer.time, "sleep") as pause:
                    self.assertEqual(b"jar", installer._download(installer.JAR_URL, max_bytes=8))
                self.assertEqual(2, opener.call_count)
                first, second = [call.args[0] for call in opener.call_args_list]
                self.assertIs(first, second)
                self.assertEqual(installer.JAR_URL, first.full_url)
                pause.assert_called_once_with(2)

    def test_pinned_http_failures_do_not_print_url_or_retry_permanent_status(self):
        for codes in ((403,), (404,), (503, 503)):
            with self.subTest(codes=codes):
                errors = [HTTPError("https://example.invalid/?fixture-secret", code,
                                    "fixture message", {}, io.BytesIO()) for code in codes]
                with mock.patch.object(installer._OPENER, "open", side_effect=errors) as opener, \
                     mock.patch.object(installer.time, "sleep") as pause:
                    with self.assertRaises(installer.ValidatorDownloadError) as found:
                        installer._download(installer.CONFIG_URL, max_bytes=8)
                self.assertEqual(f"XRechnung-Konfiguration: HTTP {codes[-1]}", str(found.exception))
                self.assertEqual(len(codes), opener.call_count)
                self.assertEqual(len(codes) - 1, pause.call_count)


    @staticmethod
    def _http_response(body=b"jar", declared="3", *, failure=None, url=installer.JAR_URL):
        wrapper = mock.MagicMock()
        stream = wrapper.__enter__.return_value
        stream.geturl.return_value = url
        stream.headers = http.client.HTTPMessage()
        if declared is not None:
            stream.headers["Content-Length"] = declared
        stream.read.return_value = body
        stream.read.side_effect = failure
        return wrapper

    def test_timeout_retries_once_during_open_or_body_read(self):
        for failure in (TimeoutError("fixture-secret"), URLError(TimeoutError("fixture-secret")),
                        self._http_response(failure=TimeoutError("fixture-secret"))):
            with self.subTest(failure=failure), mock.patch.object(
                installer._OPENER, "open", side_effect=[failure, self._http_response()]
            ) as opener, mock.patch.object(installer.time, "sleep") as pause:
                self.assertEqual(b"jar", installer._download(installer.JAR_URL, max_bytes=8))
                self.assertEqual(2, opener.call_count)
                self.assertIs(opener.call_args_list[0].args[0], opener.call_args_list[1].args[0])
                pause.assert_called_once_with(2)
                if isinstance(failure, mock.MagicMock):
                    failure.__exit__.assert_called_once()

    def test_timeout_shares_retry_budget_and_reports_safe_component(self):
        for first in (TimeoutError(), HTTPError(installer.CONFIG_URL, 503, "", {}, io.BytesIO()),
                      self._http_response(b"ja", url=installer.CONFIG_URL)):
            with self.subTest(first=first), mock.patch.object(
                installer._OPENER, "open", side_effect=[first, URLError(TimeoutError("fixture-secret"))]
            ) as opener, mock.patch.object(installer.time, "sleep") as pause:
                with self.assertRaises(installer.ValidatorDownloadError) as found:
                    installer._download(installer.CONFIG_URL, max_bytes=8)
                self.assertEqual("XRechnung-Konfiguration: download timed out", str(found.exception))
                self.assertEqual(2, opener.call_count)
                pause.assert_called_once_with(2)

    def test_non_timeout_url_error_is_not_retried(self):
        error = URLError(OSError("fixture certificate failure"))
        with mock.patch.object(installer._OPENER, "open", side_effect=error) as opener, \
             mock.patch.object(installer.time, "sleep") as pause:
            with self.assertRaises(URLError) as found:
                installer._download(installer.JAR_URL, max_bytes=8)
        self.assertIs(error, found.exception)
        opener.assert_called_once()
        pause.assert_not_called()

    def test_partial_body_retries_once(self):
        for broken in (self._http_response(b"ja"),
                       self._http_response(declared=None, failure=http.client.IncompleteRead(b"ja"))):
            with self.subTest(broken=broken), mock.patch.object(
                installer._OPENER, "open", side_effect=[broken, self._http_response()]
            ) as opener, mock.patch.object(installer.time, "sleep") as pause:
                self.assertEqual(b"jar", installer._download(installer.JAR_URL, max_bytes=8))
                self.assertEqual(2, opener.call_count)
                self.assertIs(opener.call_args_list[0].args[0], opener.call_args_list[1].args[0])
                pause.assert_called_once_with(2)
                broken.__exit__.assert_called_once()

    def test_status_and_partial_share_retry_budget(self):
        def error():
            return HTTPError("https://example.invalid/signed?fixture=secret", 503, "", {}, io.BytesIO())

        for failures in ([error(), self._http_response(b"ja")],
                         [self._http_response(b"ja"), error()],
                         [self._http_response(b"ja"), self._http_response(b"j")]):
            with self.subTest(failures=failures), mock.patch.object(
                installer._OPENER, "open", side_effect=failures
            ) as opener, mock.patch.object(installer.time, "sleep") as pause:
                with self.assertRaises(installer.ValidatorDownloadError) as found:
                    installer._download(installer.JAR_URL, max_bytes=8)
                self.assertNotIn("secret", str(found.exception))
                self.assertEqual(2, opener.call_count)
                pause.assert_called_once_with(2)

    def test_invalid_length_and_redirect_do_not_retry(self):
        for broken in (self._http_response(declared="-1"), self._http_response(declared="bogus"),
                       self._http_response(declared="9"), self._http_response(declared="2"),
                       self._http_response(url="http://github.com/path")):
            with self.subTest(broken=broken), mock.patch.object(
                installer._OPENER, "open", return_value=broken
            ) as opener, mock.patch.object(installer.time, "sleep") as pause:
                with self.assertRaises(RuntimeError):
                    installer._download(installer.JAR_URL, max_bytes=8)
                opener.assert_called_once()
                pause.assert_not_called()


    @staticmethod
    def _raw_http_response(headers, body):
        socket = mock.Mock()
        socket.makefile.return_value = io.BytesIO(b"HTTP/1.1 200 OK\r\n" + headers + b"\r\n" + body)
        response = http.client.HTTPResponse(socket)
        response.begin()
        response.url = installer.JAR_URL
        return response

    def test_ambiguous_or_malformed_http_framing_is_not_retried(self):
        for headers in (
            b"Content-Length: 3\r\nContent-Length: 4\r\n",
            b"Content-Length: 3\r\nContent-Length: 3\r\n",
            b"Content-Length: +3\r\n",
            b"Content-Length: \r\n",
            b"Content-Length: 3\r\nTransfer-Encoding: chunked\r\n",
        ):
            with self.subTest(headers=headers):
                body = b"3\r\njar\r\n0\r\n\r\n" if b"chunked" in headers else b"jar"
                response = self._raw_http_response(headers, body)
                with mock.patch.object(installer._OPENER, "open", return_value=response) as opener, \
                     mock.patch.object(installer.time, "sleep") as pause:
                    with self.assertRaisesRegex(RuntimeError, "invalid Content-Length"):
                        installer._download(installer.JAR_URL, max_bytes=8)
                    opener.assert_called_once()
                    pause.assert_not_called()
                self.assertTrue(response.closed)

    def test_unsupported_transfer_encoding_is_rejected_before_body_read(self):
        for headers in (
            b"Transfer-Encoding: gzip\r\n",
            b"Transfer-Encoding: \r\n",
            b"Transfer-Encoding: gzip, chunked\r\n",
            b"Transfer-Encoding: chunked\r\nTransfer-Encoding: chunked\r\n",
            b"Transfer-Encoding: chunked \r\n",
        ):
            with self.subTest(headers=headers):
                response = self._raw_http_response(headers, b"3\r\njar\r\n0\r\n\r\n")
                with mock.patch.object(response, "read", wraps=response.read) as read, \
                     mock.patch.object(installer._OPENER, "open", return_value=response) as opener, \
                     mock.patch.object(installer.time, "sleep") as pause:
                    with self.assertRaisesRegex(RuntimeError, "invalid Transfer-Encoding"):
                        installer._download(installer.JAR_URL, max_bytes=32)
                    read.assert_not_called()
                    opener.assert_called_once()
                    pause.assert_not_called()
                self.assertTrue(response.closed)

    def test_valid_http_framing_remains_supported(self):
        for headers, body in (
            (b"Content-Length: 3\r\n", b"jar"),
            (b"", b"jar"),
            (b"Transfer-Encoding: chunked\r\n", b"3\r\njar\r\n0\r\n\r\n"),
            (b"Transfer-Encoding: ChUnKeD\r\n", b"3\r\njar\r\n0\r\n\r\n"),
        ):
            with self.subTest(headers=headers):
                response = self._raw_http_response(headers, body)
                with mock.patch.object(installer._OPENER, "open", return_value=response) as opener, \
                     mock.patch.object(installer.time, "sleep") as pause:
                    self.assertEqual(b"jar", installer._download(installer.JAR_URL, max_bytes=8))
                    opener.assert_called_once()
                    pause.assert_not_called()
                self.assertTrue(response.closed)


    @staticmethod
    def _remote_disconnect():
        socket = mock.Mock()
        socket.makefile.return_value = io.BytesIO(b"")
        with http.client.HTTPResponse(socket) as response:
            try:
                response.begin()
            except http.client.RemoteDisconnected as error:
                return error
        raise AssertionError("expected EOF before HTTP status line")

    def test_disconnect_before_response_retries_once(self):
        for failure in (self._remote_disconnect(), URLError(self._remote_disconnect())):
            with self.subTest(failure=failure):
                response = self._raw_http_response(b"Content-Length: 3\r\n", b"jar")
                with mock.patch.object(installer._OPENER, "open", side_effect=[failure, response]) as opener, \
                     mock.patch.object(installer.time, "sleep") as pause:
                    self.assertEqual(b"jar", installer._download(installer.JAR_URL, max_bytes=8))
                    self.assertEqual(2, opener.call_count)
                    self.assertIs(opener.call_args_list[0].args[0], opener.call_args_list[1].args[0])
                    pause.assert_called_once_with(2)
                self.assertTrue(response.closed)

    def test_disconnect_shares_retry_budget_and_reports_safe_component(self):
        for first in (self._remote_disconnect(), TimeoutError(),
                      HTTPError(installer.CONFIG_URL, 503, "", {}, io.BytesIO())):
            with self.subTest(first=first), mock.patch.object(
                installer._OPENER, "open", side_effect=[first, URLError(http.client.RemoteDisconnected("fixture-secret"))]
            ) as opener, mock.patch.object(installer.time, "sleep") as pause:
                with self.assertRaises(installer.ValidatorDownloadError) as found:
                    installer._download(installer.CONFIG_URL, max_bytes=8)
                self.assertEqual("XRechnung-Konfiguration: remote disconnected", str(found.exception))
                self.assertEqual(2, opener.call_count)
                pause.assert_called_once_with(2)

    def test_other_protocol_errors_are_not_retried(self):
        for error in (http.client.BadStatusLine("fixture invalid status"),
                      URLError(ConnectionResetError("fixture generic reset"))):
            with self.subTest(error=error), mock.patch.object(
                installer._OPENER, "open", side_effect=error
            ) as opener, mock.patch.object(installer.time, "sleep") as pause:
                with self.assertRaises(type(error)) as found:
                    installer._download(installer.JAR_URL, max_bytes=8)
                self.assertIs(error, found.exception)
                opener.assert_called_once()
                pause.assert_not_called()

    def test_invalid_redirect_authorities_fail_closed(self):
        for url in (
            "https://github.com:invalid/asset",
            "https://github.com:65536/asset",
            "https://[github.com/asset",
            "https://@github.com/asset",
            "https://:@github.com/asset",
            "https://user@github.com/asset",
            "https://github.com:444/asset",
            "https://example.invalid/asset",
        ):
            with self.subTest(url=url):
                self.assertFalse(installer._allowed_redirect(url))

    def test_redirect_handler_returns_fixed_error_for_malformed_target(self):
        handler = installer._PinnedRedirectHandler()
        req = installer.urllib.request.Request("https://github.com/asset")
        with self.assertRaisesRegex(RuntimeError, "^XRechnung validator redirect target is not allowed$"):
            handler.redirect_request(req, None, 302, "Found", {}, "https://github.com:invalid/asset")

    def test_valid_redirect_authorities_still_work(self):
        for url in ("https://github.com/asset", "https://release-assets.githubusercontent.com:443/asset?signature=fixture"):
            with self.subTest(url=url):
                self.assertTrue(installer._allowed_redirect(url))

    def test_existing_timeout_behavior_is_unchanged(self):
        for first in (TimeoutError(), URLError(TimeoutError())):
            with self.subTest(first=first), mock.patch.object(
                installer._OPENER, "open", side_effect=[first, TimeoutError("fixture-secret")]
            ) as opener, mock.patch.object(installer.time, "sleep") as pause:
                with self.assertRaises(installer.ValidatorDownloadError) as found:
                    installer._download(installer.CONFIG_URL, max_bytes=8)
                self.assertEqual("XRechnung-Konfiguration: download timed out", str(found.exception))
                self.assertEqual(2, opener.call_count)
                pause.assert_called_once_with(2)


class XRechnungValidationTests(unittest.TestCase):
    XML = b"<?xml version='1.0'?><Invoice xmlns='urn:synthetic:test' />"

    def _available_status(self, root: Path):
        jar = root / "validator.jar"
        scenario = root / "config" / "scenarios.xml"
        jar.write_bytes(b"jar")
        scenario.parent.mkdir()
        scenario.write_text("<scenarios />", encoding="utf-8")
        return jar, scenario

    def test_validation_uses_local_repository_without_shell_or_output_capture(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            jar, scenario = self._available_status(root)
            completed = mock.Mock(returncode=0)
            with mock.patch.object(xrechnung_validation.shutil, "which", return_value="/usr/bin/java"), \
                 mock.patch.object(xrechnung_validation, "verify_installation", return_value=(jar, scenario)), \
                 mock.patch.object(xrechnung_validation, "CONFIG_DIR", scenario.parent), \
                 mock.patch.object(xrechnung_validation.subprocess, "run", return_value=completed) as run:
                result = xrechnung_validation.validate_xrechnung(self.XML)

        self.assertTrue(result["validated"])
        self.assertTrue(result["acceptable"])
        command = run.call_args.args[0]
        self.assertEqual("/usr/bin/java", command[0])
        self.assertIn("-s", command)
        self.assertIn("-r", command)
        self.assertEqual(str(scenario.parent), command[command.index("-r") + 1])
        self.assertFalse(run.call_args.kwargs["shell"])
        self.assertIs(xrechnung_validation.subprocess.DEVNULL, run.call_args.kwargs["stdout"])
        self.assertIs(xrechnung_validation.subprocess.DEVNULL, run.call_args.kwargs["stderr"])

    def test_nonzero_validator_result_is_rejected_but_still_a_completed_validation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            jar, scenario = self._available_status(root)
            with mock.patch.object(xrechnung_validation.shutil, "which", return_value="/usr/bin/java"), \
                 mock.patch.object(xrechnung_validation, "verify_installation", return_value=(jar, scenario)), \
                 mock.patch.object(xrechnung_validation, "CONFIG_DIR", scenario.parent), \
                 mock.patch.object(xrechnung_validation.subprocess, "run", return_value=mock.Mock(returncode=2)):
                result = xrechnung_validation.validate_xrechnung(self.XML)

        self.assertTrue(result["validated"])
        self.assertFalse(result["acceptable"])
        self.assertEqual("rejected", result["reason"])
        self.assertEqual(2, result["exit_code"])

    def test_external_entity_xml_is_rejected_before_java(self):
        xml = b"<!DOCTYPE x [<!ENTITY ext SYSTEM 'https://example.invalid/secret'>]><x>&ext;</x>"
        with mock.patch.object(xrechnung_validation.subprocess, "run") as run:
            result = xrechnung_validation.validate_xrechnung(xml)
        self.assertFalse(result["validated"])
        self.assertEqual("unsafe_xml", result["reason"])
        run.assert_not_called()

    def test_missing_runtime_is_reported_without_invoice_payload(self):
        with mock.patch.object(xrechnung_validation.shutil, "which", return_value=None):
            result = xrechnung_validation.validate_xrechnung(self.XML)
        self.assertFalse(result["validated"])
        self.assertEqual("java_unavailable", result["reason"])
        self.assertNotIn("Invoice", str(result))


@unittest.skipUnless(
    os.environ.get("SIMPLEOFFICE_RUN_XRECHNUNG_INTEGRATION") == "1",
    "pinned KoSIT integration runtime is installed only in the standards CI job",
)
class XRechnungOfficialFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        installed = installer.install()
        if installed is None:
            raise unittest.SkipTest("Java runtime unavailable")
        cls.fixtures = Path(__file__).resolve().parent / "fixtures" / "xrechnung"

    def test_official_kosit_positive_and_negative_instances(self):
        accepted = xrechnung_validation.validate_xrechnung(
            _prepared_upstream_fixture(self.fixtures / "ubl001-valid.xml"),
            timeout_seconds=120,
        )
        rejected = xrechnung_validation.validate_xrechnung(
            _prepared_upstream_fixture(self.fixtures / "ubl002-rejected.xml"),
            timeout_seconds=120,
        )

        self.assertTrue(accepted["validated"], accepted)
        self.assertTrue(accepted["acceptable"], accepted)
        self.assertTrue(rejected["validated"], rejected)
        self.assertFalse(rejected["acceptable"], rejected)
        self.assertEqual("rejected", rejected["reason"])


if __name__ == "__main__":
    unittest.main()
