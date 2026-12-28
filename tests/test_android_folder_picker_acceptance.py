import unittest
from unittest.mock import Mock

from tools.android_folder_picker_acceptance import (
    FIXTURE_PATHS, SINGLE_NAME, cancel_single_file_picker, confirm_folder, drawer_trigger, pick_fixture_file,
    pick_fixture_folder,
    safe_emulator, use_folder,
)


class FolderPickerFixtureTests(unittest.TestCase):
    @staticmethod
    def device_node(**values):
        return {"package": "com.google.android.documentsui", "enabled": "true", **values}

    def test_only_real_enabled_files_buttons_are_accepted(self):
        node = self.device_node(text="Use this folder")
        self.assertTrue(use_folder(node))
        self.assertFalse(use_folder({**node, "package": "de.simpleoffice4me.android"}))
        self.assertFalse(use_folder({**node, "enabled": "false"}))
        allow = self.device_node(text="Zulassen", **{"resource-id": "android:id/button1"})
        self.assertTrue(confirm_folder(allow))
        self.assertFalse(confirm_folder({**allow, "resource-id": "android:id/button2"}))
        self.assertTrue(drawer_trigger(self.device_node(**{"content-desc": "Show roots"})))

    def test_selection_runs_through_the_named_subfolder_and_confirmation(self):
        full_path = [
            self.device_node(**{"content-desc": "Show roots"}),
            self.device_node(text="sdk_gphone64_x86_64"),
            self.device_node(text="Documents"),
            self.device_node(text="SimpleOffice-Test"),
            self.device_node(text="Use this folder"),
            self.device_node(text="Allow", **{"resource-id": "android:id/button1"}),
        ]
        for start in range(4):
            with self.subTest(already_visible=start):
                nodes = full_path[start:]
                device = Mock()
                device.nodes.return_value = []

                def wait(predicate, _label):
                    node = nodes[device.click.call_count]
                    self.assertTrue(predicate(node))
                    return node

                device.wait_node.side_effect = wait
                pick_fixture_folder(device, "sdk_gphone64_x86_64")
                self.assertEqual(nodes, [call.args[0] for call in device.click.call_args_list])
                device.adb.assert_not_called()

    def test_single_file_picker_clicks_only_the_named_fixture(self):
        for already_visible in (True, False):
            with self.subTest(already_visible=already_visible):
                file_node = self.device_node(text=SINGLE_NAME)
                folder = self.device_node(text="SimpleOffice-Test")
                nodes = [file_node] if already_visible else [folder, file_node]
                device = Mock()
                device.nodes.return_value = []

                def wait(predicate, _label):
                    node = nodes[device.click.call_count]
                    self.assertTrue(predicate(node))
                    self.assertFalse(predicate({**node, "package": "de.simpleoffice4me.android"}))
                    return node

                device.wait_node.side_effect = wait
                pick_fixture_file(device, "")
                self.assertEqual(nodes, [call.args[0] for call in device.click.call_args_list])
                device.adb.assert_not_called()

    def test_picker_diagnostics_do_not_log_document_names_or_uris(self):
        from contextlib import redirect_stdout
        from io import StringIO

        device = Mock()
        device.wait_node.side_effect = AssertionError("picker fixture not visible")
        device.nodes.return_value = [self.device_node(
            text="inaccessible-private-name.doc",
            **{"resource-id": "com.google.android.documentsui:id/toolbar",
               "content-desc": "content://example/private"},
        )]
        log = StringIO()
        with redirect_stdout(log), self.assertRaisesRegex(AssertionError, "fixture not visible"):
            pick_fixture_folder(device, "sdk_gphone64_x86_64")
        self.assertIn("resources:toolbar", log.getvalue())
        self.assertNotIn("private", log.getvalue())
        device.click.assert_not_called()

    def test_same_name_fixtures_have_distinct_bytes_and_paths(self):
        names = [name for name in FIXTURE_PATHS if name.endswith("/same.txt")]
        self.assertEqual(len(names), 2)
        self.assertNotEqual(FIXTURE_PATHS[names[0]], FIXTURE_PATHS[names[1]])

    def test_rejects_physical_serial_or_non_emulated_hardware(self):
        self.assertTrue(safe_emulator("emulator-5564", "ranchu"))
        self.assertFalse(safe_emulator("device-42", "ranchu"))
        self.assertFalse(safe_emulator("emulator-5564", "qcom"))


class FolderPickerLocalizedRestoreTests(unittest.TestCase):
    COPY = {
        "de": ("1 Ordner aus einem unterbrochenen Import wiederhergestellt. Zum sicheren Fortsetzen erneut prüfen.",
               "3 Datei(en), 0.2 MiB aus 1 Ordner(n). Import erfolgt in Teilpaketen. Bitte bestätigen.",
               "Import bestätigen"),
        "en": ("1 folders restored from an interrupted import. Check again to resume safely.",
               "3 file(s), 0.2 MiB from 1 folder(s). Import runs in batches. Please confirm.",
               "Confirm import"),
    }

    def run_restore(self, language, *, preview=None, should_pass=True):
        import re
        import sys
        from contextlib import redirect_stdout
        from io import StringIO
        from types import ModuleType
        from unittest.mock import patch
        from tools import android_folder_picker_acceptance as picker

        restored, correct, confirm = self.COPY.get(language, self.COPY["de"])
        locators = {key: Mock(name=key) for key in ("html", "#document-selection", "#start-folder-import", ".document-tree-document")}
        locators["html"].get_attribute.side_effect = lambda name: language if name == "lang" else None
        state = {"phase": "restored"}
        start = locators["#start-folder-import"]
        status = locators["#document-selection"]
        start.click.side_effect = lambda: state.update(phase="preview")
        page = Mock()
        page.locator.side_effect = locators.__getitem__
        rows = [(path, f"/documents/{index}/preview") for index, path in enumerate(FIXTURE_PATHS)]

        def actual_text(target):
            if target is start:
                return confirm
            self.assertIs(target, status)
            return restored if state["phase"] == "restored" else (correct if preview is None else preview)

        case = self

        class Expectation:
            def __init__(self, target):
                self.target = target

            def to_have_text(self, expected, **_kwargs):
                actual = actual_text(self.target)
                if isinstance(expected, re.Pattern):
                    case.assertRegex(actual, expected)
                else:
                    case.assertEqual(expected, actual)

            def to_contain_text(self, expected, **_kwargs):
                actual = actual_text(self.target)
                if isinstance(expected, re.Pattern):
                    case.assertRegex(actual, expected)
                else:
                    case.assertIn(expected, actual)

            def to_be_enabled(self):
                case.assertIs(self.target, start)

            def to_have_count(self, wanted, **_kwargs):
                case.assertIs(self.target, locators[".document-tree-document"])
                case.assertEqual(wanted, len(FIXTURE_PATHS) if state["phase"] == "imported" else 0)

        playwright, sync_api = ModuleType("playwright"), ModuleType("playwright.sync_api")
        sync_api.expect = Expectation
        origin = "http://127.0.0.1:8765"
        with (
            patch.dict(sys.modules, {"playwright": playwright, "playwright.sync_api": sync_api}),
            patch.object(picker, "open_import"),
            patch.object(picker, "confirm_and_wait_for_document_refresh", side_effect=lambda *args: state.update(phase="imported")) as commit,
            patch.object(picker, "imported_documents", return_value=rows),
            patch.object(picker, "verify_original_bytes") as original,
            redirect_stdout(StringIO()),
        ):
            if should_pass:
                picker.verify_restored_import(page, origin)
                commit.assert_called_once()
                self.assertEqual([(page, origin, href, FIXTURE_PATHS[path]) for path, href in rows],
                                 [call.args for call in original.call_args_list])
            else:
                with self.assertRaises(AssertionError):
                    picker.verify_restored_import(page, origin)
                commit.assert_not_called()
                original.assert_not_called()

    def test_restored_selection_uses_exact_current_page_language_and_all_original_checks(self):
        for language in ("de", "en"):
            with self.subTest(language=language):
                self.run_restore(language)

    def test_wrong_language_or_folder_count_is_rejected_before_confirmation(self):
        for language, preview in (
            ("en", self.COPY["de"][1]),
            ("de", self.COPY["de"][1].replace("1 Ordner(n)", "2 Ordner(n)")),
            ("en", self.COPY["en"][1].replace("3 file(s)", "2 file(s)")),
            ("fr", self.COPY["de"][1]),
        ):
            with self.subTest(language=language, preview=preview):
                self.run_restore(language, preview=preview, should_pass=False)


class FolderPickerPayloadLinkTests(unittest.TestCase):
    def test_reads_only_local_original_link_without_following_external_origin(self):
        from tools.android_folder_picker_acceptance import same_origin_document_url
        origin = "http://127.0.0.1:8765"
        self.assertEqual(origin + "/documents/id/preview",
                         same_origin_document_url(origin, "/documents/id/preview"))
        for href in ("https://example.net/documents/id/preview", "//example.net/documents/id/preview",
                     "/communication/sms", "data:text/html,hi"):
            with self.subTest(href=href), self.assertRaises(AssertionError):
                same_origin_document_url(origin, href)


    def test_hashes_fixture_in_authenticated_webview_and_rejects_mismatch(self):
        from hashlib import sha256
        from tools.android_folder_picker_acceptance import verify_original_bytes

        page = Mock()
        origin = "http://127.0.0.1:8765"
        payload = FIXTURE_PATHS["eins/same.txt"]
        page.evaluate.return_value = sha256(payload).hexdigest()
        verify_original_bytes(page, origin, "/documents/id/preview", payload)
        js, request = page.evaluate.call_args.args
        self.assertIn('mode: "same-origin"', js)
        self.assertIn('redirect: "error"', js)
        self.assertEqual({"url": origin + "/documents/id/preview", "expectedSize": len(payload)}, request)
        with self.assertRaisesRegex(AssertionError, "Persisted document bytes"):
            verify_original_bytes(page, origin, "/documents/id/preview", FIXTURE_PATHS["zwei/same.txt"])
        page.request.get.assert_not_called()


    def test_single_import_verifies_the_new_nested_original_not_an_old_same_name(self):
        import sys
        from types import ModuleType
        from unittest.mock import MagicMock, patch
        from tools.android_folder_picker_acceptance import SINGLE_BYTES, verify_single_import

        origin = "http://127.0.0.1:8765"
        page, device = MagicMock(url=origin + "/documents/"), Mock()
        device.adb.side_effect = lambda *args: "ranchu" if args[-1] == "ro.hardware" else ""
        old_href = "/documents/old/preview"
        new_href = "/documents/new/preview"
        before = [(f"fixture/{SINGLE_NAME}", old_href)]
        after = [(f"inbox/{SINGLE_NAME}", new_href), *before]
        navigated = False

        def document_rows(page_arg):
            self.assertIs(page_arg, page)
            return after if navigated else before

        def navigation_finished(*_):
            nonlocal navigated
            navigated = True

        page.expect_event.return_value.__exit__.side_effect = navigation_finished
        playwright = ModuleType("playwright")
        sync_api = ModuleType("playwright.sync_api")
        sync_api.expect = Mock()
        with (
            patch.dict(sys.modules, {"playwright": playwright, "playwright.sync_api": sync_api}),
            patch("tools.android_folder_picker_acceptance.cancel_single_file_picker"),
            patch("tools.android_folder_picker_acceptance.pick_fixture_file"),
            patch("tools.android_folder_picker_acceptance.imported_documents", side_effect=document_rows),
            patch("tools.android_folder_picker_acceptance.verify_original_bytes") as original_bytes,
        ):
            verify_single_import(page, device, origin, "emulator-5564")
        original_bytes.assert_called_once_with(page, origin, new_href, SINGLE_BYTES)
        page.reload.assert_not_called()

    def test_single_import_requires_one_new_exact_name_and_keeps_old_linkage(self):
        from tools.android_folder_picker_acceptance import find_new_original_href

        before = [(f"fixture/{SINGLE_NAME}", "/documents/old/preview")]
        new = (f"inbox/{SINGLE_NAME}", "/documents/new/preview")
        cases = {
            "no new href": before,
            "wrong exact basename": [*before, (new[0] + ".copy", new[1])],
            "ambiguous new hrefs": [*before, new, (new[0], "/documents/an-extra/preview")],
            "previous row lost": [new],
            "previous row changed": [("fixture/renamed.txt", before[0][1]), new],
            "collision uses previous href": [*before, (new[0], before[0][1])],
        }
        for scenario, after in cases.items():
            with self.subTest(scenario=scenario), self.assertRaises(AssertionError):
                find_new_original_href(before, after, SINGLE_NAME)


class FolderPickerNativeRefreshTests(unittest.TestCase):
    PICKER = "com.google.android.documentsui"
    APP = "de.simpleoffice4me.android"

    def state(self, window, resumed=None):
        return (
            [{"package": window, "enabled": "true"}],
            f"topResumedActivity=ActivityRecord{{0a2d u0 {resumed or window}/.FixtureActivity t42}}",
        )

    def device(self, states):
        device = Mock()
        observations = iter(states)
        current = None
        actions = []

        def nodes():
            nonlocal current
            current = next(observations)
            return current[0]

        def adb(*args, **kwargs):
            if args == ("shell", "dumpsys", "activity", "activities"):
                actions.append("observe")
                return current[1]
            self.assertEqual(args, ("shell", "input", "keyevent", "KEYCODE_BACK"))
            self.assertEqual(kwargs, {"timeout": 5})
            actions.append("back")
            return ""

        device.nodes.side_effect = nodes
        device.adb.side_effect = adb
        return device, actions

    def test_only_top_resumed_foreground_records_count(self):
        from tools.android_folder_picker_acceptance import resumed_activity_package

        _, top = self.state(self.PICKER)
        _, other = self.state(self.APP)
        fallback = other.replace("topResumedActivity=", "mResumedActivity: ")
        self.assertEqual(resumed_activity_package(top + "\n" + fallback), self.PICKER)
        self.assertEqual(resumed_activity_package(fallback), self.APP)
        self.assertIsNone(resumed_activity_package(top + "\n" + other))
        self.assertIsNone(resumed_activity_package(top.replace("topResumedActivity", "mFocusedApp")))
        self.assertIsNone(resumed_activity_package("topResumedActivity=null\n" + fallback))

    def test_repeats_back_only_for_a_freshly_observed_picker_then_waits_for_webview(self):
        page = Mock()
        device, actions = self.device([self.state(self.PICKER), self.state(self.PICKER), self.state(self.APP)])
        page.wait_for_function.side_effect = lambda *_, **__: actions.append("WebView focused")
        cancel_single_file_picker(page, device)
        self.assertEqual(["observe", "back", "observe", "back", "observe", "WebView focused"], actions)
        page.wait_for_function.assert_called_once_with(
            "() => document.visibilityState === 'visible' && document.hasFocus()",
            polling=100, timeout=15000,
        )
        page.reload.assert_not_called()
        device.foreground.assert_not_called()

    def test_never_sends_back_with_mismatched_focused_window_and_resumed_activity(self):
        from unittest.mock import patch

        page = Mock()
        device, actions = self.device([self.state(self.PICKER), self.state(self.PICKER, self.APP)])

        def single_poll(action, label, seconds):
            self.assertTrue(0 < seconds <= 35)
            result = action()
            if result is None:
                raise AssertionError(label)
            return result

        with patch("tools.android_sms_download_acceptance.wait_for", side_effect=single_poll):
            with self.assertRaisesRegex(AssertionError, "Android Files or SimpleOffice after Back"):
                cancel_single_file_picker(page, device)
        self.assertEqual(["observe", "back", "observe"], actions)
        page.wait_for_function.assert_not_called()
        page.reload.assert_not_called()
        device.foreground.assert_called_once_with("single-file-picker-return")

    def test_ignores_picker_nodes_beneath_another_window(self):
        from tools.android_folder_picker_acceptance import active_file_picker_owner

        nodes, owner = self.state(self.PICKER)
        overlay = {"package": "com.android.systemui", "enabled": "true"}
        device, _ = self.device([([overlay, *nodes], owner)])
        self.assertIsNone(active_file_picker_owner(device, {self.PICKER}))

    def test_picker_that_never_dismisses_has_bounded_back_actions_and_fails_closed(self):
        from unittest.mock import patch

        page = Mock()
        device, actions = self.device([self.state(self.PICKER)] * 5)

        def single_poll(action, label, seconds):
            self.assertTrue(0 < seconds <= 35)
            result = action()
            if result is None:
                raise AssertionError(label)
            return result

        with patch("tools.android_sms_download_acceptance.wait_for", side_effect=single_poll):
            with self.assertRaisesRegex(AssertionError, "Android Files or SimpleOffice after Back"):
                cancel_single_file_picker(page, device)
        self.assertEqual(["observe", "back"] * 4 + ["observe"], actions)
        page.wait_for_function.assert_not_called()
        page.reload.assert_not_called()

    def test_reports_failed_webview_return_without_reloading(self):
        page = Mock()
        device, actions = self.device([self.state(self.PICKER), self.state(self.APP)])
        page.wait_for_function.side_effect = TimeoutError("fixture window not resumed")
        with self.assertRaisesRegex(TimeoutError, "not resumed"):
            cancel_single_file_picker(page, device)
        device.foreground.assert_called_once_with("single-file-picker-return")
        self.assertEqual(["observe", "back", "observe"], actions)
        page.reload.assert_not_called()

    def test_waits_for_the_apps_own_main_frame_refresh_without_reloading(self):
        from unittest.mock import MagicMock
        from tools.android_folder_picker_acceptance import confirm_and_wait_for_document_refresh

        origin = "http://127.0.0.1:8765"
        page, start, status = MagicMock(), MagicMock(), MagicMock()
        order = []
        context = page.expect_event.return_value
        context.__enter__.side_effect = lambda: order.append("subscribe")
        start.click.side_effect = lambda: order.append("confirm")
        context.__exit__.side_effect = lambda *_: order.append("navigation")
        page.wait_for_load_state.side_effect = lambda _: order.append("loaded")
        expect = Mock()
        expect.return_value.to_contain_text.side_effect = lambda *_, **__: order.append("terminal")
        confirm_and_wait_for_document_refresh(page, origin, start, status, expect)
        self.assertEqual(order, ["subscribe", "confirm", "terminal", "navigation", "loaded"])
        page.wait_for_load_state.assert_called_once_with("domcontentloaded")
        page.reload.assert_not_called()
        args, kwargs = page.expect_event.call_args
        self.assertEqual(args, ("framenavigated",))
        self.assertEqual(kwargs["timeout"], 60000)
        predicate = kwargs["predicate"]
        page.main_frame.url = origin + "/documents/"
        self.assertTrue(predicate(page.main_frame))
        self.assertFalse(predicate(Mock(url=origin + "/documents/")))
        page.main_frame.url = origin + "/auth/login"
        self.assertFalse(predicate(page.main_frame))
