"""Exercise a debug APK and actual system pickers on fresh disposable emulators."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
from http.client import HTTPConnection, HTTPException
import json
import re
import subprocess
import tempfile
import time
from pathlib import Path

from defusedxml import ElementTree

APP = "de.simpleoffice4me.android"
LOCAL = "http://127.0.0.1:8765"
ARCHIVE_STARTUP_SECONDS = 270
BACKUP_NAME = "simpleoffice-sms-backup.json"
TARGET = f"/sdcard/Download/{BACKUP_NAME}"
DOCS_UI = {"com.google.android.documentsui", "com.android.documentsui"}
DESIRED = "Synthetic selected backup message"
OTHER = "Synthetic unselected message"


class Device:
    def __init__(self, adb, serial):
        self.command = [adb, "-s", serial]

    def adb(self, *args, timeout=20):
        return subprocess.run([*self.command, *args], check=True, timeout=timeout,
                              capture_output=True, text=True).stdout.strip()

    def nodes(self):
        fixture = "/data/local/tmp/simpleoffice-picker-acceptance.xml"
        self.adb("shell", "uiautomator", "dump", fixture)
        content = self.adb("shell", "cat", fixture)
        return list(ElementTree.fromstring(content).iter("node"))

    def click(self, node):
        coords = [int(part) for part in re.findall(r"\d+", node.get("bounds", ""))]
        if len(coords) != 4:
            raise AssertionError("Document picker control has no visible bounds")
        x1, y1, x2, y2 = coords
        self.adb("shell", "input", "tap", str((x1 + x2) // 2), str((y1 + y2) // 2))

    def wait_node(self, predicate, label, seconds=35):
        def locate():
            return next((node for node in self.nodes() if predicate(node)), None)
        return wait_for(locate, label, seconds)

    @staticmethod
    def classify_focus(dump):
        """Do not return arbitrary activity names or intent arguments."""
        for line in dump.splitlines():
            if not re.search(r"mResumedActivity|topResumedActivity|mCurrentFocus|mFocusedApp", line, re.I):
                continue
            for name in ("BootstrapActivity", "NavigationActivity", "MainActivity"):
                if re.search(re.escape(APP) + r"/(?:" + re.escape(APP) + r")?\." + name + r"\b", line):
                    return name
            if any(pkg in line for pkg in DOCS_UI):
                return "document-picker"
            if "com.android.intentresolver" in line:
                return "intent-resolver"
            if "com.android.systemui" in line or "Keyguard" in line:
                return "system-ui"
            if re.search(r"(?:com\.android\.launcher|com\.google\.android\.apps\.nexuslauncher)", line):
                return "launcher"
            if "com.google.android.gms" in line or "com.android.settings" in line:
                return "account-or-settings"
        return "other-or-unknown"

    def foreground(self, label):
        try:
            activities = self.adb("shell", "dumpsys", "activity", "activities")
            windows = self.adb("shell", "dumpsys", "window", "windows")
            display = self.adb("shell", "dumpsys", "power")
            wakeful = re.search(r"mWakefulness=(Awake|Asleep|Dreaming|Dozing)\b", display)
            print(f"Android {label}:", "activity=" + self.classify_focus(activities),
                  "window=" + self.classify_focus(windows),
                  "screen=" + (wakeful[1] if wakeful else "unknown"), flush=True)
        except (OSError, subprocess.SubprocessError):
            print(f"Android {label}: foreground unavailable", flush=True)

    def download_phases(self):
        allowed = {"picker-opened", "picker-unavailable", "picker-canceled", "picker-confirmed",
                   "picker-result-incomplete", "busy"}
        log = self.adb("logcat", "-d", "-s", "SO4MEDownload:I")
        events = [line.rsplit(": ", 1)[-1] for line in log.splitlines() if ": " in line]
        return [event for event in events if event in allowed]

    def backend_probe(self):
        port = None
        try:
            port = int(self.adb("forward", "tcp:0", "tcp:8765"))
            connection = HTTPConnection("127.0.0.1", port, timeout=4)
            try:
                connection.request("GET", "/", headers={"Connection": "close"})
                print("Android embedded backend:", f"HTTP-{connection.getresponse().status}", flush=True)
            finally:
                connection.close()
        except (OSError, HTTPException, ValueError, subprocess.SubprocessError) as error:
            print("Android embedded backend:", type(error).__name__, flush=True)
        finally:
            if port is not None:
                self.adb("forward", "--remove", f"tcp:{port}")

    def startup_milestones(self):
        allowed = {
            "launcher-created", "local-choice-present", "account-picker", "account-picker-returned",
            "clearing-session", "cleared-session", "assets-ready", "python-ready", "python-start-returned",
            "python-module-loading", "python-module-loaded", "before-python-start",
            "http-ready", "bootstrap-failed", "open-navigation", "launcher-destroyed",
            "navigation-creating", "navigation-created",
        }
        try:
            log = self.adb("logcat", "-d", "-s", "SO4MEStartup:I")
            events = [line.rsplit(": ", 1)[-1] for line in log.splitlines() if ": " in line]
            print("Debug startup milestones:", " ".join(item for item in events if item in allowed) or "none",
                  flush=True)
        except (OSError, subprocess.SubprocessError):
            print("Debug startup milestones: unavailable", flush=True)
        try:
            python_allowed = {"python-entry", "environment-ready", "symbols-ready", "rust-ready",
                              "flask-imported", "routes-ready", "backend-listening"}
            log = self.adb("logcat", "-d", "-s", "python.stdout:I")
            events = [line.split("SO4ME_PY_START ", 1)[1].strip() for line in log.splitlines()
                      if "SO4ME_PY_START " in line]
            print("Debug Python milestones:",
                  " ".join(item for item in events if item in python_allowed) or "none", flush=True)
            exit_info = self.adb("shell", "dumpsys", "activity", "exit-info", APP)
            reasons = re.findall(r"\breason=([0-9]{1,3})\b", exit_info)
            print("Android package exit reasons:", " ".join(reasons[:6]) or "none", flush=True)
        except (OSError, subprocess.SubprocessError):
            print("Debug Python milestones or exit reasons unavailable", flush=True)

    @staticmethod
    def app_native_crash_libraries(log):
        crash = re.escape(f">>> {APP} <<<")
        starts = list(re.finditer(crash, log))
        if not starts:
            return []
        lines = log[starts[-1].end():].splitlines()[:90]
        libraries = []
        for line in lines:
            if ">>> " in line and " <<<" in line:
                break
            frame = re.search(r"#[0-9]{2}\s+pc\s+[0-9a-f]+\s+\S*/([a-zA-Z0-9_.+-]{1,100}\.so)\b", line)
            if frame and frame[1] not in libraries:
                libraries.append(frame[1])
        return libraries[:8]

    def native_crash_summary(self):
        try:
            log = self.adb("logcat", "-b", "crash", "-d", "-s", "DEBUG:F")
            libraries = self.app_native_crash_libraries(log)
            print("Android app native crash libraries:", " ".join(libraries) or "none captured", flush=True)
        except (OSError, subprocess.SubprocessError):
            print("Android app native crash libraries: unavailable", flush=True)

    def diagnose_startup(self, probe):
        """Report fixed phases, never a raw hierarchy, response, cookie or credential."""
        print("DevTools probe:", probe, flush=True)
        self.foreground("at timeout")
        self.startup_milestones()
        self.native_crash_summary()
        self.backend_probe()
        try:
            statuses = [node.get("text", "") for node in self.nodes() if node.get("package") == APP]
            details = next((item for item in statuses if item.startswith("Start fehlgeschlagen:")), "")
            if details:
                error = re.search(r"\b(?:ModuleNotFoundError|ImportError|AttributeError|ConnectException|"
                                  r"IllegalStateException|OSError|TypeError|UnsatisfiedLinkError)\b", details)
                module = re.search(r"No module named ['\"]([a-zA-Z_][a-zA-Z0-9_.]{0,90})['\"]", details)
                status_code = re.search(r"\bHTTP ([1-5][0-9]{2})\b", details)
                stage = next((name for fragment, name in (
                    ("Backend antwortet nicht", "backend-response"),
                    ("Sitzung konnte nicht", "native-session"),
                    ("Konto konnte nicht", "native-account"),
                    ("dlopen failed", "native-linker"),
                ) if fragment in details), "unknown")
                print("Native startup failure:", stage, error[0] if error else "other",
                      "missing-module=" + module[1] if module else "",
                      "http=" + status_code[1] if status_code else "", flush=True)
            else:
                for prefix, stage in (("Android-Konto", "account-selection"), ("Lokale Programmdateien", "assets"),
                                      ("Lokale Python-Laufzeit", "python"), ("Lokales Benutzerkonto", "account")):
                    if any(item.startswith(prefix) for item in statuses):
                        print("Visible startup phase:", stage, flush=True)
                        break
        except (OSError, subprocess.SubprocessError, ElementTree.ParseError):
            print("Visible startup phase: unavailable", flush=True)
        try:
            webview = self.adb("shell", "dumpsys", "webviewupdate")
            version = re.search(r"Current WebView package[^:]*:\s*\(([a-zA-Z0-9_.]+),\s*([0-9.]+)\)", webview)
            if version:
                print("WebView provider:", version[1], version[2], flush=True)
        except (OSError, subprocess.SubprocessError):
            print("WebView provider: unavailable", flush=True)

    def forwarded_socket(self, *, require_local_page=False, timeout=120):
        # Android restricts /proc/net/unix to privileged callers. Ask adb to
        # forward the exact known WebView socket instead and probe it over TCP.
        seen_process = False
        probe = "no-pid"

        def locate():
            nonlocal seen_process, probe
            pid = self.adb("shell", "pidof", APP).split()[0]
            if not pid.isdecimal():
                return None
            seen_process = True
            probe = "adb-forward"
            port = int(self.adb("forward", "tcp:0", f"localabstract:webview_devtools_remote_{pid}"))
            ready = False
            try:
                connection = HTTPConnection("127.0.0.1", port, timeout=3)
                try:
                    connection.request("GET", "/json/list")
                    response = connection.getresponse()
                    probe = f"HTTP-{response.status}"
                    if response.status == 200:
                        targets = json.loads(response.read(65536))
                        if not isinstance(targets, list):
                            probe = "invalid-targets"
                            return None
                        pages = [item for item in targets
                                 if isinstance(item, dict) and item.get("type") == "page"]
                        if require_local_page:
                            # Bootstrap and Navigation can briefly expose different
                            # targets. Don't let a blank or unrelated target decide
                            # which app process to attach Playwright to.
                            local_pages = sum(isinstance(item.get("url"), str)
                                              and item["url"].startswith(f"{LOCAL}/") for item in pages)
                            if local_pages > 1:
                                probe = "multiple-local-pages"
                                raise AssertionError("Multiple Android WebViews on the bundled app origin")
                            ready = local_pages == 1
                            probe = "valid-local-page" if ready else "nonlocal-page" if pages else "no-WebView-target"
                        else:
                            ready = bool(pages)
                            probe = "valid-page" if ready else "no-WebView-target"
                finally:
                    connection.close()
                return port if ready else None
            except (OSError, HTTPException, ValueError) as error:
                probe = type(error).__name__
                return None
            finally:
                if not ready:
                    self.adb("forward", "--remove", f"tcp:{port}")

        try:
            label = "local debug WebView target through adb" if require_local_page else "debug WebView target through adb"
            return wait_for(locate, label, timeout)
        except AssertionError as error:
            details = "App process exists" if seen_process else "App process did not stay alive"
            print(details, flush=True)
            self.diagnose_startup(probe)
            # Only report failure classes from the fresh synthetic emulator.
            try:
                log = self.adb("logcat", "-b", "crash", "-d", "-t", "80")
                exception_types = set(re.findall(r"\b(?:[a-zA-Z]+\.)+[A-Za-z]+(?:Exception|Error)\b", log))
                if exception_types:
                    print("Android crash classes:", ", ".join(sorted(exception_types)), flush=True)
            except (OSError, subprocess.SubprocessError):
                print("Android crash buffer unavailable", flush=True)
            raise error


def wait_for(action, label, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            found = action()
            if found is not None and found is not False:
                return found
        except (OSError, subprocess.SubprocessError, ElementTree.ParseError, HTTPException, ValueError, IndexError):
            # The app, WebView, or native UI can be starting up.
            pass
        time.sleep(1)
    raise AssertionError(f"Timed out waiting for {label}")


def seed(page, selected=DESIRED):
    page.locator("#sms-manual-address").fill("Synthetic sender")
    page.locator("#sms-manual-body").fill(selected)
    page.locator("#sms-manual-when").fill("2026-11-27T14:00:01")
    page.locator("#sms-manual-zone").select_option("UTC")
    page.locator("#sms-manual-confirm").check()
    page.locator('form[action="/communication/sms/manual"] button[type=submit]').click()
    page.locator('form[action="/communication/sms/export"] li').filter(has_text=selected).wait_for()


def select_backup(page, label):
    form = page.locator('form[action="/communication/sms/export"]')
    form.locator("li").filter(has_text=DESIRED).locator("input[name=selected]").check()
    # Tap the actual submit control. Assert the real POST before waiting for the
    # native picker, without printing the ticket, cookies or request content.
    with page.expect_response(
        lambda response: response.url == f"{LOCAL}/communication/sms/export"
        and response.request.method == "POST",
    ) as submitted:
        form.locator("button[type=submit]:not([formaction])").click(no_wait_after=True)
    status = submitted.value.status
    assert status == 303, f"Backup form did not prepare an export during {label}: HTTP {status}"
    print(f"Android backup form: {label} returned HTTP 303", flush=True)


def pull_complete_backup(device):
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "backup.json"

        def read():
            device.adb("shell", "test", "-s", TARGET)
            device.adb("pull", TARGET, str(path))
            try:
                raw = path.read_bytes()
                return raw, json.loads(raw)
            except (json.JSONDecodeError, UnicodeDecodeError):
                # The provider creates the destination before the stream finishes.
                return None

        return wait_for(read, "complete JSON from the native backup", 45)


def system_save(node):
    return (node.get("package") in DOCS_UI and node.get("enabled") == "true"
            and (node.get("text", "").casefold() == "save"
                 or node.get("resource-id", "").endswith(":id/option_menu_save")))


def wait_for_archive_webview(browser, timeout=150):
    """Wait for CDP to expose exactly one live page on the bundled app origin."""
    try:
        from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout
    except ModuleNotFoundError as error:
        if error.name != "playwright":
            raise
        # The host-only readiness tests use a browser double; only the real
        # Playwright exceptions may be retried, if that runtime is installed.
        browser_errors = browser_timeouts = ()
    else:
        browser_errors = (PlaywrightError,)
        browser_timeouts = (PlaywrightTimeout,)

    deadline = time.monotonic() + timeout
    contexts = browser.contexts
    if len(contexts) != 1:
        raise AssertionError("Expected one Android WebView browser context")
    context = contexts[0]
    while browser.is_connected() and time.monotonic() < deadline:
        pages = [page for page in context.pages if not page.is_closed()]
        matches = [page for page in pages if page.url.startswith(f"{LOCAL}/")]
        if len(matches) > 1:
            raise AssertionError("Multiple live Android WebViews on the bundled app origin")
        if matches:
            return matches[0]
        step_ms = min(1000, max(1, int((deadline - time.monotonic()) * 1000)))
        try:
            if len(pages) == 1:
                pages[0].wait_for_url(f"{LOCAL}/**", wait_until="domcontentloaded", timeout=step_ms)
            else:
                context.wait_for_event("page", timeout=step_ms)
        except browser_timeouts:
            # A context can briefly expose no page or only about:blank. Recheck
            # the real browser snapshot; never create or replace a WebView.
            pass
        except browser_errors:
            if len(pages) != 1 or not pages[0].is_closed():
                raise
    raise AssertionError("Timed out waiting for the local Android archive WebView")


def sync_playwright():
    """Only WebView operations require the optional browser runtime."""
    from playwright.sync_api import sync_playwright as browser_runtime

    return browser_runtime()


@contextmanager
def archive_page(device):
    from playwright.sync_api import Error as PlaywrightError

    if device.adb("shell", "getprop", "ro.hardware") not in {"ranchu", "goldfish"}:
        raise AssertionError("This acceptance runs on an Android emulator only")
    result = device.adb("shell", "am", "start", "-W", "-a", "android.intent.action.MAIN",
                        "-c", "android.intent.category.LAUNCHER", "-n", f"{APP}/.BootstrapActivity", timeout=45)
    if "Status: ok" not in result:
        raise AssertionError("Android did not start the SimpleOffice activity")
    print("Android launcher started; waiting for local WebView", flush=True)
    device.foreground("after launcher start")
    # Keep one budget across startup and CDP selection. The old two stages
    # allowed 120 seconds to see a target and another 150 to see a local page.
    # Since selection is now intentionally stricter before attaching, the
    # first stage can use the remaining budget without weakening origin checks.
    deadline = time.monotonic() + ARCHIVE_STARTUP_SECONDS
    port = device.forwarded_socket(require_local_page=True, timeout=ARCHIVE_STARTUP_SECONDS)
    try:
        url = f"http://127.0.0.1:{port}"
        with sync_playwright() as playwright:
            # Android WebView does not implement browser-wide download context
            # management. The default Playwright override would fail to attach and
            # must never replace the actual Android DownloadListener/picker.
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise AssertionError("Android archive startup deadline elapsed before CDP attachment")
                browser = playwright.chromium.connect_over_cdp(
                    url, no_defaults=True, timeout=max(1, min(15000, int(remaining * 1000))),
                )
                page = wait_for_archive_webview(browser, timeout=max(0.0, deadline - time.monotonic()))
            except (AssertionError, PlaywrightError):
                device.diagnose_startup("cdp-local-page")
                raise
            print("Android WebView CDP attached without download overrides", flush=True)
            page.set_default_timeout(20000)
            page.wait_for_url(f"{LOCAL}/**", timeout=20000)
            page.goto(f"{LOCAL}/communication/sms", wait_until="domcontentloaded")
            yield page
    finally:
        device.adb("forward", "--remove", f"tcp:{port}")


def verify_backup(device, fixture=None):
    try:
        with archive_page(device) as page:
            seed(page)
            seed(page, OTHER)
            export = page.locator('form[action="/communication/sms/export"]')
            assert export.locator("input[name=selected]").count() == 2, "Both fixture SMS must be archived"
            print("Android WebView archived both synthetic messages", flush=True)
            select_backup(page, "initial selection")
            device.wait_node(system_save, "Android document picker")
            device.adb("shell", "input", "keyevent", "KEYCODE_BACK")
            device.wait_node(lambda node: node.get("package") == APP, "return from canceled picker")
            wait_for(lambda: "picker-canceled" in device.download_phases(), "native cancellation result", 15)
            device.adb("shell", "test", "!", "-e", TARGET)
            print("Android document picker canceled without creating a file", flush=True)
            select_backup(page, "retry after cancellation")
            save = device.wait_node(system_save, "Android document picker after retry")
            # Fresh DocumentsUI normally starts on Downloads for a create-document
            # intent; use its navigation drawer if it shows another location.
            nodes = device.nodes()
            if not any(n.get("package") in DOCS_UI and n.get("text") == "Downloads" for n in nodes):
                drawer = next((n for n in nodes if n.get("package") in DOCS_UI
                               and n.get("content-desc") in {"Show roots", "Open navigation drawer"}), None)
                if drawer is not None:
                    device.click(drawer)
                    device.click(device.wait_node(
                        lambda n: n.get("package") in DOCS_UI and n.get("text") == "Downloads",
                        "Downloads root",
                    ))
                    save = device.wait_node(system_save, "Save in Downloads")
            device.click(save)
            raw, data = pull_complete_backup(device)
            payload = json.dumps(data["payload"], ensure_ascii=False, sort_keys=True,
                                 separators=(",", ":")).encode()
            assert data["sha256"] == hashlib.sha256(payload).hexdigest(), "Backup checksum mismatch"
            records = data["payload"]["records"]
            assert data["payload"]["owner"] == "android", "Backup does not belong to the native offline account"
            assert len(records) == 1 and records[0]["body"] == DESIRED, "Backup selection mismatch"
            if fixture is not None:
                # The caller chooses a fresh private temp directory, never overwrite.
                with fixture.open("xb") as output:
                    output.write(raw)
            print("simpleoffice_sms_native_backup=pass")
    finally:
        try:
            print("Android native download phases:", " ".join(device.download_phases()) or "none", flush=True)
        except (OSError, subprocess.SubprocessError):
            print("Android native download phases: unavailable", flush=True)


def system_file(node):
    return node.get("package") in DOCS_UI and node.get("text") == BACKUP_NAME


def choose_recovery_file(page, device, *, input_id="sms-backup", purpose="restore"):
    from playwright.sync_api import Error as PlaywrightError

    upload = page.locator(f"#{input_id}")
    # After restore's 303 the flash and the input may render before Android
    # has finished presenting the new WebView document. Wait for the same
    # local page's native onPageFinished shim (no bridge call is needed).
    page.wait_for_load_state("load")
    page.wait_for_function("""id => {
        const file = document.getElementById(id);
        return document.visibilityState === "visible" && document.readyState === "complete"
            && typeof window.SimpleOfficeFolderImport?.count === "function"
            && file && !file.disabled && file.files.length === 0;
    }""", arg=input_id)
    # Record only whether WebView received a trusted user click and whether
    # it was prevented. No filenames, form values, URLs, or session material.
    upload.evaluate("""input => {
        window.simpleOfficeTestFileClick = null;
        input.addEventListener("click", event => {
            queueMicrotask(() => {
                window.simpleOfficeTestFileClick = [event.isTrusted, event.defaultPrevented];
            });
        }, {once: true});
    }""")
    # Do not replace Android's WebChromeClient picker with set_input_files.
    upload.click(no_wait_after=True)
    try:
        device.wait_node(lambda node: node.get("package") in DOCS_UI, f"Android {purpose} document picker")
    except AssertionError:
        try:
            signals = page.evaluate("() => window.simpleOfficeTestFileClick")
        except PlaywrightError:
            signals = None
        if isinstance(signals, list) and len(signals) == 2 and all(type(v) is bool for v in signals):
            print(f"Android {purpose} input click: trusted={signals[0]} prevented={signals[1]}", flush=True)
        else:
            print(f"Android {purpose} input click: not observed", flush=True)
        device.foreground(f"{purpose} document picker not observed")
        raise
    choices = device.nodes()
    selected = next((node for node in choices if system_file(node)), None)
    if selected is None:
        drawer = next((node for node in choices if node.get("package") in DOCS_UI
                       and node.get("content-desc") in {"Show roots", "Open navigation drawer"}), None)
        if drawer is not None:
            device.click(drawer)
            device.click(device.wait_node(
                lambda node: node.get("package") in DOCS_UI and node.get("text") == "Downloads",
                "Downloads root for restore",
            ))
        selected = device.wait_node(system_file, "transferred backup in the native document list")
    device.click(selected)
    page.wait_for_function(
        "([id, name]) => document.getElementById(id)?.files[0]?.name === name",
        arg=[input_id, BACKUP_NAME],
    )


def check_saved_file(page, device, *, matching, missing):
    check_path = "/communication/sms/verify"
    archive_url = f"{LOCAL}/communication/sms"
    page.locator(f'a[href="{check_path}"]').click()
    page.wait_for_url(f"{LOCAL}{check_path}")
    choose_recovery_file(page, device, input_id="sms-verify-file", purpose="verify")
    with page.expect_response(
        lambda response: response.url == f"{LOCAL}{check_path}" and response.request.method == "POST",
    ) as submitted:
        page.locator(f'form[action="{check_path}"] button[type=submit]').click()
    assert submitted.value.status == 200, "Native verify-only did not accept the selected file"
    for label, expected in {"matching": matching, "missing": missing, "conflicting": 0}.items():
        value = page.locator(f"[data-backup-{label}]")
        value.wait_for()
        assert value.inner_text().strip() == str(expected), f"Native verify-only {label} count did not match"
    text = page.locator("main").inner_text()
    assert DESIRED not in text and OTHER not in text and BACKUP_NAME not in text
    page.locator('main a[href="/communication/sms"]').click()
    page.wait_for_url(archive_url)
    page.locator("#sms-backup").wait_for()
    print(f"Android native verify-only: matching={matching} missing={missing} conflicting=0", flush=True)


def verify_restore(device):
    with archive_page(device) as page:
        contents = page.locator('form[action="/communication/sms/export"] li')
        assert contents.count() == 0, "Recovery emulator archive was not empty"
        check_saved_file(page, device, matching=0, missing=1)
        assert contents.count() == 0, "Verify-only unexpectedly imported into the empty archive"
        for restored in (1, 0):
            choose_recovery_file(page, device)
            page.locator("#sms-confirm").check()
            with page.expect_response(
                lambda response: response.url == f"{LOCAL}/communication/sms/restore"
                and response.request.method == "POST",
            ) as submitted:
                page.locator('form[action="/communication/sms/restore"] button[type=submit]').click()
            assert submitted.value.status == 303, "Native recovery did not complete its restore POST"
            notice = page.locator('main [role="status"]').filter(
                has_text=re.compile(rf"^{restored} SMS (?:messages restored|wiederhergestellt)\."),
            )
            notice.wait_for()
            assert contents.count() == 1, "Recovery did not retain exactly one record"
            assert contents.filter(has_text=DESIRED).count() == 1, "Restored record did not match the selection"
            assert contents.filter(has_text=OTHER).count() == 0, "Unselected record unexpectedly restored"
            print(f"Android native restore: imported {restored}; one selected record present", flush=True)
        print("simpleoffice_sms_native_restore=pass")
        check_saved_file(page, device, matching=1, missing=0)
        assert contents.count() == 1 and contents.filter(has_text=DESIRED).count() == 1
        assert contents.filter(has_text=OTHER).count() == 0
        print("simpleoffice_sms_native_verify_only=pass")


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--adb", required=True)
    args.add_argument("--serial", required=True)
    mode = args.add_mutually_exclusive_group()
    mode.add_argument("--save-fixture", type=Path)
    mode.add_argument("--restore", action="store_true")
    values = args.parse_args()
    if not re.fullmatch(r"emulator-\d+", values.serial):
        args.error("Only disposable emulator serials are accepted")
    device = Device(values.adb, values.serial)
    if values.restore:
        verify_restore(device)
    else:
        verify_backup(device, values.save_fixture)


if __name__ == "__main__":
    main()
