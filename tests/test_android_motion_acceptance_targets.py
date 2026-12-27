import importlib.util
import unittest


@unittest.skipUnless(importlib.util.find_spec("playwright"), "install optional browser dependency")
class MotionTargetSelectionTest(unittest.TestCase):
    def test_native_resume_never_uses_target_order_or_a_hidden_last_page(self):
        from tools.android_motion_acceptance import choose_foreground

        older, current = object(), object()
        for entries in (
            [(older, False, False), (current, True, True)],
            [(current, True, True), (older, False, False)],
            [(older, True, False), (current, True, True)],
            [(current, True, False), (older, False, True)],
        ):
            self.assertIs(current, choose_foreground(entries))
        self.assertIsNone(choose_foreground([(older, False, False), (current, False, False)]))
        self.assertIsNone(choose_foreground([(older, True, False), (current, True, False)]))
        self.assertIsNone(choose_foreground([(older, True, True), (current, True, True)]))

    def test_launcher_requires_one_local_target_including_hidden_old_page(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from tools.android_motion_acceptance import ORIGIN, assert_only_local_page

        expected = Mock(url=ORIGIN + "/documents")
        expected.is_closed.return_value = False
        old = Mock(url=ORIGIN + "/datalogger/android-motion")
        old.is_closed.return_value = False
        external = Mock(url="https://external.test")
        external.is_closed.return_value = False
        browser = SimpleNamespace(contexts=[SimpleNamespace(pages=[expected, external]),
                                            SimpleNamespace(pages=[old])])
        with patch("tools.android_motion_acceptance.time.monotonic", side_effect=[0, 0, 16]), \
                patch("tools.android_motion_acceptance.time.sleep"):
            with self.assertRaisesRegex(AssertionError, r"count=2"):
                assert_only_local_page(browser, expected)
        old.evaluate.assert_not_called()
        old.is_closed.return_value = True
        with patch("tools.android_motion_acceptance.time.monotonic", side_effect=[0, 0]):
            assert_only_local_page(browser, expected)

    def test_fresh_launcher_evidence_is_bounded_and_stale_csrf_cannot_be_ignored(self):
        import contextlib
        import hashlib
        import io
        from unittest.mock import Mock, patch
        from tools.android_motion_acceptance import OLD_VIEW_MARKER, session_evidence, verify_fresh_launcher_session

        page = Mock()
        page.evaluate.return_value = ""
        page.locator.return_value.input_value.return_value = "fresh-synthetic-csrf"
        cookies = [{"name": "session", "value": "fresh-synthetic-cookie"}]
        lab = Mock()
        lab.samples.return_value = []
        output = io.StringIO()
        with patch("tools.android_motion_acceptance.webview_cookies", return_value=cookies), \
                contextlib.redirect_stdout(output):
            fresh = session_evidence(page)
            self.assertEqual(hashlib.sha256(b"fresh-synthetic-cookie").hexdigest(), fresh[1])
            verify_fresh_launcher_session(page, lab, "synthetic-channel", ("old-synthetic-csrf", "old-digest"))
            lab.reject_stale_motion_csrf.assert_called_once_with(cookies, "synthetic-channel", "old-synthetic-csrf")
            self.assertEqual(2, lab.samples.call_count)
            for stale in (("fresh-synthetic-csrf", "old-digest"), ("old-synthetic-csrf", fresh[1])):
                with self.assertRaisesRegex(AssertionError, "fresh native session"):
                    verify_fresh_launcher_session(page, lab, "synthetic-channel", stale)
            page.evaluate.return_value = OLD_VIEW_MARKER
            with self.assertRaisesRegex(AssertionError, "old view marker"):
                verify_fresh_launcher_session(page, lab, "synthetic-channel", ("old-synthetic-csrf", "old-digest"))
        self.assertNotIn("synthetic-cookie", output.getvalue())
        self.assertNotIn("synthetic-csrf", output.getvalue())
        self.assertEqual(1, lab.reject_stale_motion_csrf.call_count)
        for invalid in ([], cookies + cookies, [{"name": "session", "value": "bad\nvalue"}]):
            with patch("tools.android_motion_acceptance.webview_cookies", return_value=invalid):
                with self.assertRaisesRegex(AssertionError, "bounded synthetic"):
                    session_evidence(page)

    def test_startup_waits_for_page_event_after_empty_webview_context(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from tools.android_motion_acceptance import ORIGIN, foreground_page

        expected = Mock(url=ORIGIN + "/communication/sms")
        expected.is_closed.return_value = False
        expected.evaluate.return_value = (True, True)
        stale = Mock(url=ORIGIN + "/bootstrap")
        stale.is_closed.return_value = True
        outside = Mock(url="https://external.test")
        context = SimpleNamespace(pages=[])
        context.wait_for_event = Mock(side_effect=lambda *a, **k: context.pages.extend([stale, outside, expected]))
        with patch("tools.android_motion_acceptance.time.monotonic", side_effect=[0, 0, 1]):
            self.assertIs(expected, foreground_page(SimpleNamespace(contexts=[context])))
        context.wait_for_event.assert_called_once_with("page", timeout=250)
        stale.evaluate.assert_not_called()
        outside.evaluate.assert_not_called()

    def test_sms_archive_page_requires_an_observed_local_webview_before_navigation(self):
        import contextlib
        from unittest.mock import Mock, patch
        from tools.android_sms_download_acceptance import ARCHIVE_STARTUP_SECONDS, LOCAL, archive_page

        device = Mock()
        device.adb.side_effect = ("ranchu", "Status: ok", "")
        device.forwarded_socket.return_value = 45678
        browser = Mock()
        runtime = Mock()
        runtime.chromium.connect_over_cdp.return_value = browser
        with patch("tools.android_sms_download_acceptance.sync_playwright", return_value=contextlib.nullcontext(runtime)), \
                patch("tools.android_sms_download_acceptance.wait_for_archive_webview") as wait_for_view, \
                patch("tools.android_sms_download_acceptance.time.monotonic", side_effect=[10, 170, 172]):
            # A local target that appears after 150 seconds still gets a real
            # connection, but only the unused part of the one shared budget.
            with archive_page(device) as page:
                self.assertIs(wait_for_view.return_value, page)
            device.forwarded_socket.assert_called_once_with(require_local_page=True, timeout=ARCHIVE_STARTUP_SECONDS)
            wait_for_view.assert_called_once_with(browser, timeout=108)
            runtime.chromium.connect_over_cdp.assert_called_once_with("http://127.0.0.1:45678", no_defaults=True,
                                                                      timeout=15000)
            page.wait_for_url.assert_called_once_with(f"{LOCAL}/**", timeout=20000)
            page.goto.assert_called_once_with(f"{LOCAL}/communication/sms", wait_until="domcontentloaded")
        device.adb.assert_called_with("forward", "--remove", "tcp:45678")

    def test_sms_archive_does_not_connect_after_the_shared_deadline(self):
        import contextlib
        from unittest.mock import Mock, patch
        from tools.android_sms_download_acceptance import archive_page

        device = Mock()
        device.adb.side_effect = ("ranchu", "Status: ok", "")
        device.forwarded_socket.return_value = 45678
        runtime = Mock()
        with patch("tools.android_sms_download_acceptance.sync_playwright", return_value=contextlib.nullcontext(runtime)), \
                patch("tools.android_sms_download_acceptance.time.monotonic", side_effect=[10, 281]):
            with self.assertRaisesRegex(AssertionError, "deadline elapsed"):
                with archive_page(device):
                    self.fail("An expired startup must not expose a WebView")
        runtime.chromium.connect_over_cdp.assert_not_called()
        device.adb.assert_called_with("forward", "--remove", "tcp:45678")

    def test_only_resumed_navigation_matches_launcher_readiness(self):
        from tools.android_motion_acceptance import APP, navigation_is_resumed

        for field in ("topResumedActivity", "mResumedActivity"):
            for component in (".NavigationActivity", APP + ".NavigationActivity"):
                self.assertTrue(navigation_is_resumed(f"  {field}=ActivityRecord{{ t0 {APP}/{component} }}"))
        for activities in (
            f"  topResumedActivity=ActivityRecord{{ t0 {APP}/.BootstrapActivity }}",
            f"  Hist #0: ActivityRecord{{ t0 {APP}/.NavigationActivity }}",
            "  topResumedActivity=ActivityRecord{ t0 other.example/.NavigationActivity }",
            f"  topResumedActivity=ActivityRecord{{ t0 {APP}/.NavigationActivityOther }}",
        ):
            self.assertFalse(navigation_is_resumed(activities))

    def test_motion_navigation_waits_for_load_before_checking_native_controls(self):
        from unittest.mock import Mock, patch
        from tools.android_motion_acceptance import PAGE, open_motion

        page = Mock()
        locators = {}
        checks = {}
        page.locator.side_effect = lambda selector: locators.setdefault(selector, Mock())
        with patch("tools.android_motion_acceptance.expect",
                   side_effect=lambda locator: checks.setdefault(locator, Mock())):
            locators_after = open_motion(page)
        self.assertIs(locators_after, locators["[data-motion-status]"])
        page.goto.assert_called_once_with(PAGE, wait_until="load")
        self.assertEqual("goto", page.method_calls[0][0])
        for sensor in ("acceleration", "angular_speed"):
            checks[locators[f'[data-motion-kind="{sensor}"]']].to_be_enabled.assert_called_once()
            checks[locators[f'[data-motion-availability="{sensor}"]']].to_have_text.assert_called_once_with("Verfügbar")

    def test_motion_capture_diagnostics_count_headers_without_logging_values(self):
        import contextlib
        import io
        from unittest.mock import Mock, patch
        from tools.android_motion_acceptance import ORIGIN, capture

        page = Mock()
        status = Mock()
        marker = "synthetic-cookie-must-not-appear"
        response = Mock(url=ORIGIN + "/synthetic-resource")
        response.header_value.return_value = marker
        response.request.resource_type = "stylesheet"
        external = Mock(url="https://external.test/synthetic-resource")

        def click():
            callback = page.on.call_args.args[1]
            callback(response)
            callback(external)

        page.locator.return_value.click.side_effect = click
        output = io.StringIO()
        with patch("tools.android_motion_acceptance.expect") as expect, contextlib.redirect_stdout(output):
            expect.return_value.to_contain_text.side_effect = AssertionError("synthetic failed capture")
            with self.assertRaisesRegex(AssertionError, "synthetic failed capture"):
                capture(page, status)
        self.assertIn("{'stylesheet': 1}", output.getvalue())
        self.assertNotIn(marker, output.getvalue())
        self.assertNotIn("synthetic-resource", output.getvalue())
        external.header_value.assert_not_called()
        page.remove_listener.assert_called_once_with("response", page.on.call_args.args[1])

    def test_motion_diagnostics_separate_navigation_and_capture(self):
        from unittest.mock import Mock
        from tools.android_motion_acceptance import ORIGIN, cookie_response_counts

        page = Mock()
        marker = "synthetic-cookie-must-not-appear"
        cookie = Mock(url=ORIGIN + "/private-synthetic-id")
        cookie.request.resource_type = "document"
        cookie.header_value.return_value = marker
        plain = Mock(url=ORIGIN + "/another-private-id")
        plain.header_value.return_value = None
        external = Mock(url="https://external.test/example")
        stage = "second_navigation"
        counts = {}
        with cookie_response_counts(page, counts, lambda: stage):
            observe = page.on.call_args.args[1]
            observe(external)
            observe(cookie)
            stage = "first_capture"
            observe(plain)
        self.assertEqual(counts, {"second_navigation": {"document": 1}})
        external.header_value.assert_not_called()
        page.remove_listener.assert_called_once_with("response", observe)
