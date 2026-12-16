"""Browser behavior for folder picker fallback and bounded path manifests."""
from __future__ import annotations

import importlib.util
import os
import re
import tempfile
import threading
import unittest
from pathlib import Path

from werkzeug.serving import make_server

from app import app
from app.db import ensure_auth_database


# Product UI renders English by default and German when the session pins
# ``simpleoffice_language`` to ``de``. Browser CI runs with a fresh session
# (English), so status assertions must accept both locales while still
# pinning the functional payload (file counts, units).
_PAUSED_STATUS_RE = re.compile(
    r"Import (paused after 100 of 1001 files|nach 100 von 1001 Dateien angehalten)"
)
_FOLDER_COMPLETED_RE = re.compile(
    r"(Folder import completed|Ordnerimport abgeschlossen)"
)
_FILE_COMPLETED_RE = re.compile(
    r"(File import completed|Dateiimport abgeschlossen)"
)
_SELECTION_COUNT_RE = re.compile(r"2 (file\(s\)|Datei\(en\))")
_UNSUPPORTED_TITLE_RE = re.compile(r"(nicht unterstützt|not supported)")


@unittest.skipUnless(importlib.util.find_spec("playwright"), "install the web-export extra")
class FolderImportBrowserTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.saved = {
            key: app.config.get(key)
            for key in ("DATABASE", "DOCUMENT_ROOT", "TESTING", "TEST_CSRF_PROTECTION")
        }
        app.config.update(
            TESTING=True,
            TEST_CSRF_PROTECTION=False,
            DATABASE=str(base / "users.sqlite"),
            DOCUMENT_ROOT=str(base / "documents"),
        )
        with app.app_context():
            ensure_auth_database()
        client = app.test_client()
        credentials = {"username": "folder-import-browser", "password": "browser-test-password"}
        client.post("/auth/register", data=credentials)
        client.post("/auth/login", data=credentials)
        cookie = client.get_cookie(app.config.get("SESSION_COOKIE_NAME", "session"))
        self.assertIsNotNone(cookie)
        self.cookie = cookie.value
        self.server = make_server("127.0.0.1", 0, app, threaded=True)
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server_thread.join(timeout=5)
        app.config.update(self.saved)
        self.temp.cleanup()

    def _select_folder_files(self, page, paths):
        page.locator("#document-folder").evaluate(
            """(input, paths) => {
              const transfer = new DataTransfer();
              paths.forEach((path, index) => {
                const name = path.split('/').pop();
                const file = new File(['payload-' + index], name, {
                  type: 'text/plain', lastModified: 1234567890 + index
                });
                Object.defineProperty(file, 'webkitRelativePath', {configurable: true, value: path});
                transfer.items.add(file);
              });
              input.files = transfer.files;
              input.dispatchEvent(new Event('change', {bubbles: true}));
            }""",
            paths,
        )

    def _save_html5_snapshot(self, page):
        output = os.environ.get("SIMPLEOFFICE_HTML5_SNAPSHOT", "").strip()
        if not output:
            return
        snapshot = Path(output)
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        snapshot.write_text(page.content(), encoding="utf-8")

    def _launch_progress_browser(self, playwright):
        engine = os.environ.get("SIMPLEOFFICE_IMPORT_PROGRESS_BROWSER", "chromium")
        if engine == "firefox":
            return playwright.firefox.launch()
        if engine == "chromium":
            return self._launch_chromium(playwright)
        raise ValueError(f"Unknown import progress test browser: {engine}")

    def _launch_chromium(self, playwright):
        executable = os.environ.get("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH", "").strip() or None
        return playwright.chromium.launch(executable_path=executable)

    def test_native_folder_queue_uses_its_own_check_instead_of_browser_preview(self):
        from playwright.sync_api import expect, sync_playwright

        with sync_playwright() as playwright:
            browser = self._launch_chromium(playwright)
            try:
                for native in (True, False):
                    args = {"viewport": {"width": 360, "height": 800}}
                    if native:
                        args["user_agent"] = "Mozilla/5.0 SimpleOffice4Me-Android/test"
                    with browser.new_context(**args) as context:
                        context.add_cookies([{
                            "name": app.config.get("SESSION_COOKIE_NAME", "session"),
                            "value": self.cookie, "url": self.base_url,
                        }])
                        page = context.new_page()
                        page.goto(f"{self.base_url}/documents/")
                        if native:
                            page.evaluate("""() => { window.SimpleOfficeFolderImport = {
                                count: () => 1, running: () => false, prepared: () => false,
                                start: () => { window.nativeCheckCalls = (window.nativeCheckCalls || 0) + 1;
                                               return 'pending'; }
                            }; window.dispatchEvent(new Event('simpleoffice:native-ready')); }""")
                        button = page.locator("#preview-folder-import")
                        if native:
                            expect(button).to_be_hidden()
                            check = page.locator("#start-folder-import")
                            expect(check).to_have_text(re.compile("Check queued folders|Vorgemerkte Ordner prüfen"))
                            expect(page.locator("#native-folder-precheck-hint")).to_be_visible()
                            check.click()
                            self.assertEqual(1, page.evaluate("window.nativeCheckCalls"))
                            expect(page.locator("#folder-import-preview")).to_be_hidden()
                        else:
                            expect(button).to_be_visible()
                            expect(page.locator("#native-folder-precheck-hint")).to_be_hidden()
                            self._select_folder_files(page, ["Root/preview.txt"])
                            with page.expect_response(re.compile(r"/documents/upload/preview$")) as response:
                                button.click()
                            self.assertEqual(200, response.value.status)
                            expect(page.locator("#folder-import-preview tbody")).to_contain_text("preview.txt")
            finally:
                browser.close()

    def test_preview_selection_and_delayed_responses_do_not_leak_metadata(self):
        from playwright.sync_api import expect, sync_playwright
        from app.document_store import DocumentStore

        with sync_playwright() as playwright:
            browser = self._launch_chromium(playwright)
            context = browser.new_context(viewport={"width": 390, "height": 844})
            context.add_cookies([{
                "name": app.config.get("SESSION_COOKIE_NAME", "session"),
                "value": self.cookie, "url": self.base_url,
            }])
            try:
                page = context.new_page()
                page.goto(f"{self.base_url}/documents/")
                button = page.locator("#preview-folder-import")
                preview = page.locator("#folder-import-preview")
                status = page.locator("#document-selection")
                tags = page.locator("#preview-tags")
                state = page.locator("#preview-state")
                self._select_folder_files(page, ["old/a.txt"])
                button.click()
                expect(preview.locator("tbody")).to_contain_text("old/a.txt")
                tags.fill("old-tag")
                state.fill("reviewed")

                self._select_folder_files(page, ["new/b.txt"])
                expect(preview).to_be_hidden()
                self.assertEqual(0, preview.locator("tbody tr").count())
                self.assertEqual("", tags.input_value())
                self.assertEqual("", state.input_value())

                # Delay only the preview responses; the underlying HTTP request
                # and the subsequent upload still use the real authenticated app.
                page.evaluate("""() => {
                  const original = window.fetch.bind(window);
                  window.pendingPreviews = [];
                  window.fetch = (url, options) => {
                    if (!String(url).endsWith('/documents/upload/preview')) {
                      return original(url, options);
                    }
                    return new Promise((resolve, reject) => {
                      window.pendingPreviews.push({
                        release: async () => {
                          const response = await original(url, options);
                          const payload = await response.json();
                          resolve({ok: response.ok, status: response.status,
                                   json: async () => payload});
                        },
                        fail: () => reject(new Error('obsolete preview')),
                      });
                    });
                  };
                }""")
                button.click()
                self._select_folder_files(page, ["third/c.txt"])
                selection_status = status.inner_text()
                page.evaluate("async () => { await window.pendingPreviews[0].release(); }")
                expect(preview).to_be_hidden()
                self.assertEqual(selection_status, status.inner_text())

                button.click()
                button.click()
                page.evaluate("async () => { await window.pendingPreviews[2].release(); }")
                expect(preview.locator("tbody")).to_contain_text("third/c.txt")
                page.evaluate("async () => { window.pendingPreviews[1].fail(); await Promise.resolve(); }")
                expect(status).to_have_text("")
                self.assertEqual(1, preview.locator("tbody tr").count())

                button.click()
                page.locator("#document-upload-form button[type=submit]").click()
                expect(status).to_contain_text(_FOLDER_COMPLETED_RE)
                page.evaluate("async () => { await window.pendingPreviews[3].release(); }")
                expect(status).to_contain_text(_FOLDER_COMPLETED_RE)
                expect(preview).to_be_hidden()
                documents = DocumentStore(app.config["DOCUMENT_ROOT"]).list_documents()
                self.assertEqual(1, len(documents))
                self.assertTrue(documents[0]["last_path"].endswith("/third/c.txt"))
                self.assertNotIn("old-tag", documents[0]["tags"])
                self.assertEqual("new", documents[0]["state"])
            finally:
                context.close()
                browser.close()

    def test_import_progress_distinguishes_transfer_from_confirmed_storage(self):
        from playwright.sync_api import expect, sync_playwright

        with sync_playwright() as playwright:
            browser = self._launch_progress_browser(playwright)
            context = browser.new_context(viewport={"width": 320, "height": 800})
            context.add_cookies([{
                "name": app.config.get("SESSION_COOKIE_NAME", "session"),
                "value": self.cookie, "url": self.base_url,
            }])
            try:
                page = context.new_page()
                page.goto(f"{self.base_url}/documents/")
                progress = page.locator("#document-import-progress")
                total = page.locator("#document-import-total")
                current = page.locator("#document-import-current")
                active = progress.locator("[data-import-active]")
                expect(progress).to_be_hidden()
                page.locator("#document-files").set_input_files({
                    "name": "progress.pdf", "mimeType": "application/pdf", "buffer": b"x" * 4096,
                })
                page.evaluate("""() => {
                  window.SimpleOfficeDocumentUpload.send = (_url, options, report) => {
                    window.progressReport = report;
                    report({phase: 'uploading', loaded: 2048, total: 8192});
                    return new Promise(resolve => {
                      window.finishBatch = () => resolve(new Response(JSON.stringify({
                        ok: true, stored: options.body.getAll('files').length,
                      }), {status: 200, headers: {'Content-Type': 'application/json'}}));
                    });
                  };
                }""")
                page.locator("#document-upload-form button[type=submit]").click()
                expect(progress).to_be_visible()
                expect(active).to_be_visible()
                expect(current).to_have_attribute("value", "2048")
                expect(current).to_have_attribute("max", "8192")
                expect(total).to_have_attribute("value", "0")
                expect(total).to_have_attribute("max", "4096")
                expect(page.locator("#pick-document-files")).to_be_disabled()
                page.evaluate("progressReport({phase: 'saving'})")
                self.assertIsNone(current.get_attribute("value"))
                expect(total).to_have_attribute("value", "0")
                page.evaluate("finishBatch()")
                expect(page.locator("#document-selection")).to_contain_text(_FILE_COMPLETED_RE)
                expect(active).to_be_hidden()
                expect(total).to_have_attribute("value", "4096")
                page.locator("#document-files").set_input_files({
                    "name": "next.txt", "mimeType": "text/plain", "buffer": b"next",
                })
                expect(progress).to_be_hidden()
            finally:
                context.close()
                browser.close()

    def test_real_pdf_upload_reports_transfer_before_storage_confirmation(self):
        import hashlib

        from playwright.sync_api import expect, sync_playwright

        # A valid, entirely synthetic PDF with a large legal comment stream.
        stream = (b"%" + b"x" * 1022 + b"\n") * 4096 + b"BT /F1 14 Tf 40 400 Td (Upload test) Tj ET\n"
        objects = [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"endstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        ]
        payload = bytearray(b"%PDF-1.4\n")
        offsets = []
        for index, obj in enumerate(objects, 1):
            offsets.append(len(payload))
            payload.extend(b"%d 0 obj\n" % index + obj + b"\nendobj\n")
        xref = len(payload)
        payload.extend(b"xref\n0 6\n0000000000 65535 f \n")
        payload.extend(b"".join(b"%010d 00000 n \n" % offset for offset in offsets))
        payload.extend(b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % xref)
        pdf = bytes(payload)
        filename = "real-import-progress.pdf"
        allow_response = threading.Event()
        response_ready = threading.Event()
        original_app = self.server.app

        def gate_upload(environ, start_response):
            if environ.get("PATH_INFO") != "/documents/upload" or environ.get("REQUEST_METHOD") != "POST":
                return original_app(environ, start_response)

            def hold_response(status, headers, exc_info=None):
                response_ready.set()
                allow_response.wait(timeout=45)
                return start_response(status, headers, exc_info)

            return original_app(environ, hold_response)

        self.server.app = gate_upload
        try:
            with sync_playwright() as playwright:
                browser = self._launch_chromium(playwright)
                context = browser.new_context(viewport={"width": 320, "height": 800})
                try:
                    context.add_cookies([{
                        "name": app.config.get("SESSION_COOKIE_NAME", "session"),
                        "value": self.cookie, "url": self.base_url,
                    }])
                    page = context.new_page()
                    page.goto(f"{self.base_url}/documents/")
                    page.locator("#document-files").set_input_files({
                        "name": filename, "mimeType": "application/pdf", "buffer": pdf,
                    })
                    cdp = context.new_cdp_session(page)
                    cdp.send("Network.emulateNetworkConditions", {
                        "offline": False, "latency": 20, "downloadThroughput": -1,
                        "uploadThroughput": 512 * 1024,
                    })
                    progress = page.locator("#document-import-progress")
                    total = page.locator("#document-import-total")
                    current = page.locator("#document-import-current")
                    active = progress.locator("[data-import-active]")
                    progress.evaluate("""root => {
                      const current = root.querySelector('[data-import-current]');
                      const total = root.querySelector('[data-import-total]');
                      new MutationObserver(() => {
                        const bytes = Number(current.getAttribute('value'));
                        if (bytes > 0 && bytes < current.max && total.value === 0) {
                          root.setAttribute('data-test-real-intermediate', String(bytes));
                        }
                      }).observe(root, {attributes: true, attributeFilter: ['value'], subtree: true});
                    }""")
                    page.locator("#document-upload-form button[type=submit]").click()
                    expect(progress).to_be_visible()
                    expect(active).to_be_visible()
                    expect(progress).to_have_attribute("data-test-real-intermediate", re.compile(r"[1-9][0-9]*"),
                                                       timeout=25000)
                    self.assertTrue(response_ready.wait(timeout=20), "real Flask upload did not reach its response")
                    expect(current).to_have_js_property("position", -1)
                    expect(total).to_have_attribute("value", "0")
                    expect(total).to_have_attribute("max", str(len(pdf)))
                    expect(page.locator("#pick-document-files")).to_be_disabled()
                    allow_response.set()
                    expect(page.locator("#document-selection")).to_contain_text(_FILE_COMPLETED_RE)
                    expect(active).to_be_hidden()
                    expect(total).to_have_attribute("value", str(len(pdf)))
                    expect(progress.locator("[data-import-confirmed]")).to_contain_text("1 / 1")
                    root = Path(app.config["DOCUMENT_ROOT"])
                    stored = list(root.rglob(filename))
                    self.assertEqual(1, len(stored))
                    self.assertEqual(hashlib.sha256(pdf).hexdigest(),
                                     hashlib.sha256(stored[0].read_bytes()).hexdigest())
                finally:
                    allow_response.set()
                    context.close()
                    browser.close()
        finally:
            allow_response.set()
            self.server.app = original_app

    def test_mixed_empty_file_progress_waits_for_last_batch(self):
        from playwright.sync_api import expect, sync_playwright

        with sync_playwright() as playwright:
            browser = self._launch_progress_browser(playwright)
            context = browser.new_context(viewport={"width": 320, "height": 800})
            context.add_cookies([{
                "name": app.config.get("SESSION_COOKIE_NAME", "session"),
                "value": self.cookie, "url": self.base_url,
            }])
            try:
                page = context.new_page()
                page.goto(f"{self.base_url}/documents/")
                page.locator("#document-files").set_input_files([
                    {"name": "data.txt", "mimeType": "text/plain", "buffer": b"x" * 512},
                    {"name": "empty.txt", "mimeType": "text/plain", "buffer": b""},
                ])
                page.evaluate("""() => {
                  document.getElementById('document-upload-form').dataset.maxUploadBytes = '7000';
                  window.batchSizes = [];
                  window.SimpleOfficeDocumentUpload.send = (_url, options, report) => {
                    const files = options.body.getAll('files');
                    window.batchSizes.push(files.map(file => file.size));
                    report({phase: 'saving'});
                    const result = () => new Response(JSON.stringify({ok: true, stored: files.length}),
                      {status: 200, headers: {'Content-Type': 'application/json'}});
                    if (window.batchSizes.length === 1) return Promise.resolve(result());
                    return new Promise(resolve => {
                      window.finishEmpty = () => resolve(result());
                      document.getElementById('document-import-progress').setAttribute('data-test-empty-pending', '');
                    });
                  };
                }""")
                page.locator("#document-upload-form button[type=submit]").click()
                expect(page.locator("#document-import-progress[data-test-empty-pending]")).to_be_visible()
                self.assertEqual([[512], [0]], page.evaluate("window.batchSizes"))
                total = page.locator("#document-import-total")
                expect(total).to_have_attribute("max", "2")
                expect(total).to_have_attribute("value", "1")
                page.evaluate("finishEmpty()")
                expect(page.locator("#document-selection")).to_contain_text(_FILE_COMPLETED_RE)
                expect(total).to_have_attribute("value", "2")
            finally:
                context.close()
                browser.close()

    def test_preview_metadata_is_stable_across_browser_upload_batches(self):
        from playwright.sync_api import expect, sync_playwright

        with sync_playwright() as playwright:
            browser = self._launch_chromium(playwright)
            context = browser.new_context(viewport={"width": 390, "height": 844})
            context.add_cookies([{
                "name": app.config.get("SESSION_COOKIE_NAME", "session"),
                "value": self.cookie, "url": self.base_url,
            }])
            try:
                page = context.new_page()
                page.goto(f"{self.base_url}/documents/")
                self._select_folder_files(page, [f"root/file-{index}.txt" for index in range(101)])
                page.locator("#preview-folder-import").click()
                expect(page.locator("#folder-import-preview")).to_be_visible()
                page.locator("#preview-tags").fill("chosen")
                page.locator("#preview-state").fill("reviewed")
                page.evaluate("""() => {
                  window.batchMetadata = [];
                  window.SimpleOfficeDocumentUpload.send = async (_url, options) => {
                    const data = options.body;
                    window.batchMetadata.push([
                      data.get('preview_tags'), data.get('preview_state'),
                    ]);
                    // A UI edit between batches must not alter this submission.
                    document.getElementById('preview-tags').value = 'changed';
                    document.getElementById('preview-state').value = 'new';
                    return new Response(JSON.stringify({
                      ok: true, stored: data.getAll('files').length,
                    }), {status: 200, headers: {'Content-Type': 'application/json'}});
                  };
                }""")
                page.locator("#document-upload-form button[type=submit]").click()
                expect(page.locator("#document-selection")).to_contain_text(_FOLDER_COMPLETED_RE)
                self.assertEqual([["chosen", "reviewed"]] * 2, page.evaluate("window.batchMetadata"))
            finally:
                context.close()
                browser.close()

    def test_retrying_same_folder_keeps_metadata_for_the_same_import(self):
        from playwright.sync_api import expect, sync_playwright

        with sync_playwright() as playwright:
            browser = self._launch_chromium(playwright)
            context = browser.new_context(viewport={"width": 390, "height": 844})
            context.add_cookies([{
                "name": app.config.get("SESSION_COOKIE_NAME", "session"),
                "value": self.cookie, "url": self.base_url,
            }])
            try:
                page = context.new_page()
                page.goto(f"{self.base_url}/documents/")
                self._select_folder_files(page, [f"root/file-{index}.txt" for index in range(101)])
                page.locator("#preview-folder-import").click()
                expect(page.locator("#folder-import-preview")).to_be_visible()
                page.locator("#preview-tags").fill("chosen")
                page.locator("#preview-state").fill("reviewed")
                page.evaluate("""() => {
                  window.batchMetadata = [];
                  window.SimpleOfficeDocumentUpload.send = async (_url, options) => {
                    const data = options.body;
                    window.batchMetadata.push([
                      data.get('preview_tags'), data.get('preview_state'), data.get('import_id'),
                    ]);
                    if (window.batchMetadata.length === 2) {
                      return new Response(JSON.stringify({ok: false, error: 'temporary upload failure'}), {
                        status: 503, headers: {'Content-Type': 'application/json'},
                      });
                    }
                    return new Response(JSON.stringify({
                      ok: true, stored: data.getAll('files').length,
                    }), {status: 200, headers: {'Content-Type': 'application/json'}});
                  };
                }""")
                page.locator("#document-upload-form button[type=submit]").click()
                status = page.locator("#document-selection")
                expect(status).to_contain_text("temporary upload failure")
                page.locator("#preview-tags").fill("changed")
                page.locator("#preview-state").fill("new")
                page.locator("#document-upload-form button[type=submit]").click()
                expect(status).to_contain_text(_FOLDER_COMPLETED_RE)
                attempts = page.evaluate("window.batchMetadata")
                self.assertEqual(3, len(attempts))
                self.assertRegex(attempts[0][2], r"^[0-9a-f]{32}$")
                self.assertEqual([attempts[0][2]] * 3, [row[2] for row in attempts])
                self.assertEqual([["chosen", "reviewed"]] * 3, [row[:2] for row in attempts])
                expect(page.locator("#preview-tags")).to_have_value("chosen")
                expect(page.locator("#preview-state")).to_have_value("reviewed")
            finally:
                context.close()
                browser.close()

    def test_reloaded_folder_reuses_metadata_from_the_first_server_batch(self):
        from playwright.sync_api import expect, sync_playwright
        from app.document_store import DocumentStore

        with sync_playwright() as playwright:
            browser = self._launch_progress_browser(playwright)
            context = browser.new_context(viewport={"width": 390, "height": 844})
            context.add_cookies([{
                "name": app.config.get("SESSION_COOKIE_NAME", "session"),
                "value": self.cookie, "url": self.base_url,
            }])
            try:
                page = context.new_page()
                page.goto(f"{self.base_url}/documents/")
                self._select_folder_files(page, [f"root/file-{index}.txt" for index in range(101)])
                page.locator("#preview-folder-import").click()
                expect(page.locator("#folder-import-preview")).to_be_visible()
                page.locator("#preview-tags").fill("chosen")
                page.locator("#preview-state").fill("reviewed")
                page.evaluate("""() => {
                  window.batchMetadata = [];
                  const serverFetch = window.SimpleOfficeDocumentUpload.send;
                  window.SimpleOfficeDocumentUpload.send = async (url, options, report) => {
                    if (!String(url).endsWith('/documents/upload')) return serverFetch(url, options, report);
                    const data = options.body;
                    window.batchMetadata.push([
                      data.get('preview_tags'), data.get('preview_state'), data.get('import_id'),
                    ]);
                    if (window.batchMetadata.length === 2) {
                      return new Response(JSON.stringify({ok: false, error: 'temporary upload failure'}), {
                        status: 503, headers: {'Content-Type': 'application/json'},
                      });
                    }
                    return serverFetch(url, options, report);
                  };
                }""")
                page.locator("#document-upload-form button[type=submit]").click()
                status = page.locator("#document-selection")
                expect(status).to_contain_text("temporary upload failure", timeout=90000)
                store = DocumentStore(app.config["DOCUMENT_ROOT"])
                self.assertEqual(100, len(store.list_documents()))
                original_import = page.evaluate("window.batchMetadata[0][2]")
                page.reload(wait_until="domcontentloaded")
                self._select_folder_files(page, [f"root/file-{index}.txt" for index in range(101)])
                page.locator("#preview-folder-import").click()
                expect(page.locator("#folder-import-preview")).to_be_visible()
                page.locator("#preview-tags").fill("changed")
                page.locator("#preview-state").fill("new")
                page.evaluate("""() => {
                  const send = window.SimpleOfficeDocumentUpload.send;
                  window.importIdsAfterReload = [];
                  window.SimpleOfficeDocumentUpload.send = (url, options, report) => {
                    if (String(url).endsWith('/documents/upload')) {
                      window.importIdsAfterReload.push(options.body.get('import_id'));
                    }
                    return send(url, options, report);
                  };
                }""")
                page.locator("#document-upload-form button[type=submit]").click()
                expect(status).to_contain_text(_FOLDER_COMPLETED_RE, timeout=90000)
                expect(status).to_contain_text("Original tags and status were kept for this import.")
                self.assertEqual([original_import] * 2, page.evaluate("window.importIdsAfterReload"))
                documents = store.list_documents()
                self.assertEqual(101, len(documents))
                self.assertEqual(101, len({doc["document_id"] for doc in documents}))
                wrong = [(doc["last_path"], doc["state"], doc["tags"]) for doc in documents
                         if doc["state"] != "reviewed" or "chosen" not in doc["tags"] or "changed" in doc["tags"]]
                self.assertEqual([], wrong)
            finally:
                context.close()
                browser.close()

    def test_terminal_folder_batch_error_requires_new_selection_and_import_id(self):
        from playwright.sync_api import expect, sync_playwright
        from app.document_store import DocumentStore

        with sync_playwright() as playwright:
            browser = self._launch_chromium(playwright)
            context = browser.new_context(viewport={"width": 390, "height": 844})
            context.add_cookies([{
                "name": app.config.get("SESSION_COOKIE_NAME", "session"),
                "value": self.cookie, "url": self.base_url,
            }])
            try:
                page = context.new_page()
                page.goto(f"{self.base_url}/documents/")
                self._select_folder_files(page, [f"root/file-{index}.txt" for index in range(101)])
                page.locator("#preview-folder-import").click()
                expect(page.locator("#folder-import-preview")).to_be_visible()
                page.locator("#preview-tags").fill("original")
                page.evaluate("""() => {
                  window.importIds = [];
                  const send = window.SimpleOfficeDocumentUpload.send;
                  window.SimpleOfficeDocumentUpload.send = async (url, options, report) => {
                    if (!String(url).endsWith('/documents/upload')) return send(url, options, report);
                    window.importIds.push(options.body.get('import_id'));
                    if (window.importIds.length === 2) {
                      return new Response(JSON.stringify({
                        ok: false, stored: 0, retryable: false, error: 'terminal conflict',
                      }), {status: 409, headers: {'Content-Type': 'application/json'}});
                    }
                    return send(url, options, report);
                  };
                }""")
                submit = page.locator("#document-upload-form button[type=submit]")
                submit.click()
                status = page.locator("#document-selection")
                expect(status).to_contain_text("terminal conflict", timeout=90000)
                expect(status).to_contain_text(re.compile(
                    r"(select the remaining files again|verbleibenden Dateien neu auswählen)"
                ))
                expect(submit).to_be_disabled()
                expect(page.locator("#folder-import-preview")).to_be_hidden()
                self.assertEqual(0, page.locator("#document-folder").evaluate("(el) => el.files.length"))
                self.assertIsNone(page.evaluate(
                    "sessionStorage.getItem('simpleoffice.folder-import-resume.v1')"
                ))
                store = DocumentStore(app.config["DOCUMENT_ROOT"])
                self.assertEqual(100, len(store.list_documents()))
                original_id = page.evaluate("window.importIds[0]")

                self._select_folder_files(page, ["root/file-100.txt"])
                page.locator("#preview-folder-import").click()
                expect(page.locator("#folder-import-preview")).to_be_visible()
                page.locator("#preview-tags").fill("remaining")
                submit.click()
                expect(status).to_contain_text(_FOLDER_COMPLETED_RE, timeout=90000)
                ids = page.evaluate("window.importIds")
                self.assertEqual([original_id, original_id], ids[:2])
                self.assertEqual(3, len(ids))
                self.assertNotEqual(original_id, ids[2])
                documents = store.list_documents()
                self.assertEqual(101, len(documents))
                last = next(doc for doc in documents if Path(doc["last_path"]).name == "file-100.txt")
                self.assertIn("remaining", last["tags"])
                self.assertNotIn("original", last["tags"])
            finally:
                context.close()
                browser.close()

    def test_flat_import_source_is_visible_in_document_detail(self):
        from playwright.sync_api import expect, sync_playwright
        from app.document_store import DocumentStore

        path = "source & details.txt"
        manifest = {
            "folder_import": "1", "import_id": "9" * 32,
            "relative_paths": '["source & details.txt"]', "source_modified_ms": "[0]",
            "files": {"name": path, "mimeType": "text/plain", "buffer": b"synthetic document"},
        }
        with sync_playwright() as playwright:
            browser = self._launch_chromium(playwright)
            context = browser.new_context(viewport={"width": 360, "height": 800})
            context.add_cookies([{
                "name": app.config.get("SESSION_COOKIE_NAME", "session"),
                "value": self.cookie, "url": self.base_url,
            }])
            try:
                self.assertEqual(200, context.request.post(
                    f"{self.base_url}/documents/upload", multipart=manifest,
                ).status)
                root = Path(app.config["DOCUMENT_ROOT"])
                file = next(root.rglob(path))
                document_id = DocumentStore(root).get_document(file)["document_id"]
                page = context.new_page()
                page.goto(f"{self.base_url}/documents/{document_id}")
                card = page.locator("[data-import-provenance]")
                expect(card.locator("[data-import-name]")).not_to_be_visible()
                card.locator("summary").click()
                expect(card.locator("[data-import-name]")).to_have_text(path)
                expect(card.locator("[data-import-source-path]")).to_have_text(path)
                expect(card.locator("[data-import-modified] time")).to_have_attribute(
                    "datetime", "1970-01-01T00:00:00.000+00:00",
                )
                expect(card.locator("[data-import-time] time")).to_be_visible()
            finally:
                browser.close()

    def test_manifest_and_upload_controls_switch_with_selected_source(self):
        from playwright.sync_api import expect, sync_playwright

        with sync_playwright() as playwright:
            browser = self._launch_chromium(playwright)
            context = browser.new_context(viewport={"width": 360, "height": 800})
            context.add_cookies([{
                "name": app.config.get("SESSION_COOKIE_NAME", "session"),
                "value": self.cookie,
                "url": self.base_url,
            }])
            try:
                page = context.new_page()
                page.goto(f"{self.base_url}/documents/")
                self._save_html5_snapshot(page)
                self.assertIsNone(page.locator("#document-folder").get_attribute("webkitdirectory"))
                self.assertTrue(page.locator("#document-upload-form button[type=submit]").is_disabled())
                supported = page.locator("#document-folder").evaluate("input => 'webkitdirectory' in input")
                if not supported:
                    self.skipTest("Chromium on this host does not expose webkitdirectory")
                self._select_folder_files(page, ["root/a.txt", "root/nested/b.txt"])
                upload_state = page.locator("#document-upload-form").evaluate(
                    """form => ({
                      submitDisabled: form.querySelector('button[type=submit]').disabled,
                      submitAriaDisabled: form.querySelector('button[type=submit]').getAttribute('aria-disabled'),
                      submitDisabledPseudo: form.querySelector('button[type=submit]').matches(':disabled'),
                      selectedFiles: document.getElementById('document-folder').files.length,
                      folderImport: document.getElementById('document-folder-import').value,
                      manifest: document.getElementById('document-folder-path-manifest').value,
                      status: document.getElementById('document-selection').textContent
                    })"""
                )
                self.assertTrue(
                    page.locator("#document-upload-form button[type=submit]").is_enabled(),
                    f"folder selection did not enable upload: {upload_state}",
                )
                self.assertIsNone(upload_state["submitAriaDisabled"])
                self.assertEqual("1", page.locator("#document-folder-import").input_value())
                self.assertEqual(
                    ["root/a.txt", "root/nested/b.txt"],
                    page.locator("#document-folder-path-manifest").evaluate("field => JSON.parse(field.value)"),
                )
                self.assertEqual(1, page.locator('input[name="relative_paths"]').count())
                self.assertEqual("files", page.locator("#document-folder").get_attribute("name"))
                self.assertTrue(page.locator("#document-files").get_attribute("name") is None)
                self.assertTrue(page.locator("#archive").is_disabled())
                self.assertRegex(
                    page.locator("#document-selection").inner_text(),
                    _SELECTION_COUNT_RE,
                )

                page.locator("#document-upload-form button[type=submit]").click()
                expect(page.locator("#document-selection")).to_contain_text(_FOLDER_COMPLETED_RE)
                imported = Path(app.config["DOCUMENT_ROOT"]) / "imports"
                imported_roots = list(imported.glob("*/root/a.txt"))
                self.assertEqual(1, len(imported_roots))
                self.assertEqual("payload-0", imported_roots[0].read_text(encoding="utf-8"))
                nested_files = list(imported.glob("*/root/nested/b.txt"))
                self.assertEqual(1, len(nested_files))
                self.assertEqual("payload-1", nested_files[0].read_text(encoding="utf-8"))

                page.locator("#document-files").evaluate(
                    """input => {
                      const transfer = new DataTransfer();
                      transfer.items.add(new File(['plain'], 'plain.txt', {type: 'text/plain'}));
                      input.files = transfer.files;
                      input.dispatchEvent(new Event('change', {bubbles: true}));
                    }"""
                )
                self.assertEqual("0", page.locator("#document-folder-import").input_value())
                self.assertTrue(page.locator("#document-folder-path-manifest").is_disabled())
                self.assertTrue(page.locator("#archive").is_enabled())
                self.assertEqual("files", page.locator("#document-files").get_attribute("name"))
                page.locator("#document-upload-form button[type=submit]").click()
                expect(page.locator("#document-selection")).to_contain_text(_FILE_COMPLETED_RE)
            finally:
                context.close()
                browser.close()

    def test_flat_upload_conflict_leaves_no_confirmation_and_allows_new_file(self):
        from unittest.mock import patch

        from playwright.sync_api import expect, sync_playwright

        from app.v3_inbox_web import begin_web_inbox_upload

        failed_name = "neutral-conflict.txt"
        next_name = "different-file.txt"
        next_bytes = b"synthetic successful document"
        message = "Eingang konnte nicht eindeutig zugeordnet werden."
        root = Path(app.config["DOCUMENT_ROOT"])
        attempts = []

        def begin_inbox(config, item, actor, source_key):
            attempts.append(item.filename)
            if item.filename == failed_name:
                # Model only the adapter's neutral outcome. Use the actual HTTP
                # upload route, and do not create or inspect any other account.
                return {"item": None, "malware_status": "not_configured",
                        "error": message, "error_status": 409}
            return begin_web_inbox_upload(config, item, actor, source_key)

        with patch.dict(app.config, {"TEST_CSRF_PROTECTION": True}), patch(
            "app.documents_routes_upload.begin_web_inbox_upload", side_effect=begin_inbox,
        ), sync_playwright() as playwright:
            browser = self._launch_chromium(playwright)
            context = browser.new_context(viewport={"width": 390, "height": 844})
            try:
                context.add_cookies([{
                    "name": app.config.get("SESSION_COOKIE_NAME", "session"),
                    "value": self.cookie, "url": self.base_url,
                }])
                page = context.new_page()
                page.goto(f"{self.base_url}/documents/")
                attempts_to_navigate = []

                def record_navigation(frame):
                    if frame == page.main_frame:
                        attempts_to_navigate.append(frame.url)

                page.on("framenavigated", record_navigation)
                pick = page.locator("#pick-document-files")
                submit = page.locator("#document-upload-form button[type=submit]")
                status = page.locator("#document-selection")
                total = page.locator("#document-import-total")
                confirmed = page.locator("#document-import-confirmed")

                def upload(name, payload):
                    with page.expect_file_chooser() as picker:
                        pick.click()
                    picker.value.set_files({"name": name, "mimeType": "text/plain", "buffer": payload})
                    with page.expect_response(
                        lambda response: response.url == f"{self.base_url}/documents/upload"
                        and response.request.method == "POST"
                    ) as pending:
                        submit.click()
                    return pending.value

                rejected = upload(failed_name, b"synthetic neutral conflict")
                self.assertEqual(409, rejected.status)
                self.assertEqual(0, rejected.json()["stored"])
                expect(status).to_be_visible()
                expect(status).to_have_attribute("role", "alert")
                expect(status).to_contain_text(message)
                expect(total).to_have_attribute("value", "0")
                expect(confirmed).to_contain_text("0 / 1")
                expect(pick).to_be_enabled()
                self.assertEqual([], attempts_to_navigate)
                self.assertEqual([failed_name], attempts)
                self.assertEqual([], list(root.rglob(failed_name)))

                accepted = upload(next_name, next_bytes)
                self.assertEqual(200, accepted.status)
                self.assertEqual(1, accepted.json()["stored"])
                expect(status).to_contain_text(_FILE_COMPLETED_RE)
                expect(confirmed).to_contain_text("1 / 1")
                stored = list(root.rglob(next_name))
                self.assertEqual([failed_name, next_name], attempts)
                self.assertEqual(1, len(stored))
                self.assertEqual(next_bytes, stored[0].read_bytes())
            finally:
                context.close()
                browser.close()

    def test_browser_batch_upload_displays_server_error_details(self):
        from playwright.sync_api import expect, sync_playwright

        with sync_playwright() as playwright:
            browser = self._launch_chromium(playwright)
            context = browser.new_context(viewport={"width": 390, "height": 844})
            context.add_cookies([{
                "name": app.config.get("SESSION_COOKIE_NAME", "session"),
                "value": self.cookie,
                "url": self.base_url,
            }])
            try:
                page = context.new_page()
                page.goto(f"{self.base_url}/documents/")
                if not page.locator("#document-folder").evaluate("input => 'webkitdirectory' in input"):
                    self.skipTest("Chromium on this host does not expose webkitdirectory")
                page.evaluate("""() => {
                  window.SimpleOfficeDocumentUpload.send = async () => new Response(JSON.stringify({
                    ok: false,
                    stored: 0,
                    expected: 1,
                    errors: ['read-only destination'],
                  }), {status: 409, headers: {'Content-Type': 'application/json'}});
                }""")
                self._select_folder_files(page, ["root/locked.txt"])
                page.locator("#document-upload-form button[type=submit]").click()
                expect(page.locator("#document-selection")).to_contain_text("read-only destination")
            finally:
                context.close()
                browser.close()

    def test_browser_source_profile_reuses_opaque_identity_without_uploading_label(self):
        from playwright.sync_api import expect, sync_playwright

        with sync_playwright() as playwright:
            browser = self._launch_chromium(playwright)
            context = browser.new_context(viewport={"width": 390, "height": 844})
            context.add_cookies([{
                "name": app.config.get("SESSION_COOKIE_NAME", "session"),
                "value": self.cookie,
                "url": self.base_url,
            }])
            try:
                page = context.new_page()
                page.goto(f"{self.base_url}/documents/")
                if not page.locator("#document-folder").evaluate("input => 'webkitdirectory' in input"):
                    self.skipTest("Chromium on this host does not expose webkitdirectory")

                def choose_and_capture(profile):
                    self._select_folder_files(page, ["Telegram/nested/a.txt", "Telegram/nested/b.txt"])
                    page.locator("#document-folder-source-profile").fill(profile)
                    page.evaluate("""() => {
                      delete window.capturedSourceIds;
                      delete window.capturedFormKeys;
                      window.SimpleOfficeDocumentUpload.send = async (_url, options) => {
                        window.capturedSourceIds = JSON.parse(options.body.get('source_ids'));
                        window.capturedFormKeys = Array.from(options.body.keys());
                        return new Response(JSON.stringify({
                          ok: true,
                          stored: options.body.getAll('files').length,
                        }), {status: 200, headers: {'Content-Type': 'application/json'}});
                      };
                    }""")
                    page.locator("#document-upload-form button[type=submit]").click()
                    expect(page.locator("#document-selection")).to_contain_text(_FOLDER_COMPLETED_RE)
                    return page.evaluate("""() => ({
                      ids: window.capturedSourceIds,
                      keys: window.capturedFormKeys,
                    })""")

                first = choose_and_capture("Telegram privat")
                self.assertEqual(2, len(first["ids"]))
                self.assertEqual(first["ids"][0], first["ids"][1])
                self.assertRegex(first["ids"][0], r"^[0-9a-f]{64}$")
                self.assertNotIn("document-folder-source-profile", first["keys"])
                self.assertNotIn("Telegram privat", first["keys"])

                page.reload()
                repeated = choose_and_capture("Telegram privat")
                distinct = choose_and_capture("Telegram Arbeit")
                self.assertEqual(first["ids"], repeated["ids"])
                self.assertNotEqual(first["ids"], distinct["ids"])
                page.locator("#clear-document-folder-source-profiles").click()
                cleared = choose_and_capture("Telegram privat")
                self.assertNotEqual(first["ids"], cleared["ids"])
            finally:
                context.close()
                browser.close()

    def test_webkitdirectory_attribute_exists_only_during_picker_activation(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = self._launch_chromium(playwright)
            context = browser.new_context(viewport={"width": 390, "height": 844})
            context.add_cookies([{
                "name": app.config.get("SESSION_COOKIE_NAME", "session"),
                "value": self.cookie,
                "url": self.base_url,
            }])
            try:
                page = context.new_page()
                page.goto(f"{self.base_url}/documents/")
                folder = page.locator("#document-folder")
                if not folder.evaluate("input => 'webkitdirectory' in input"):
                    self.skipTest("Chromium on this host does not expose webkitdirectory")
                self.assertIsNone(folder.get_attribute("webkitdirectory"))
                page.evaluate("""() => {
                  window.folderModeAtClick = false;
                  const nativeClick = HTMLInputElement.prototype.click;
                  HTMLInputElement.prototype.click = function() {
                    if (this.id === 'document-folder') {
                      window.folderModeAtClick = this.hasAttribute('webkitdirectory');
                    }
                    return nativeClick.call(this);
                  };
                }""")
                with tempfile.TemporaryDirectory() as temporary:
                    root = Path(temporary) / "root"
                    nested = root / "nested"
                    nested.mkdir(parents=True)
                    (root / "a.txt").write_text("root file", encoding="utf-8")
                    (nested / "b.txt").write_text("nested file", encoding="utf-8")
                    with page.expect_file_chooser() as chooser:
                        page.locator("#pick-document-folder").click()
                    chooser.value.set_files(str(root))
                self.assertTrue(page.evaluate("window.folderModeAtClick"))
                self.assertIsNone(folder.get_attribute("webkitdirectory"))
                self.assertEqual(
                    ["root/a.txt", "root/nested/b.txt"],
                    folder.evaluate("input => Array.from(input.files, file => file.webkitRelativePath)"),
                )
                self.assertEqual("1", page.locator("#document-folder-import").input_value())
            finally:
                context.close()
                browser.close()

    def test_mobile_webkit_picker_has_an_explicit_unsupported_state(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.webkit.launch()
            context = browser.new_context(**playwright.devices["iPhone 14"])
            context.add_cookies([{
                "name": app.config.get("SESSION_COOKIE_NAME", "session"),
                "value": self.cookie,
                "url": self.base_url,
            }])
            try:
                page = context.new_page()
                page.goto(f"{self.base_url}/documents/")
                supported = page.locator("#document-folder").evaluate("input => 'webkitdirectory' in input")
                self.assertEqual(not supported, page.locator("#pick-document-folder").is_disabled())
                if not supported:
                    self.assertRegex(
                        page.locator("#pick-document-folder").get_attribute("title") or "",
                        _UNSUPPORTED_TITLE_RE,
                    )
            finally:
                context.close()
                browser.close()

    def test_import_status_strings_render_in_english_and_german(self):
        """Server-rendered import strings exist in both locales (no browser)."""
        client = app.test_client()
        # A second registration would land in the account-approval flow, so
        # this check reuses the user created in setUp.
        client.post(
            "/auth/login",
            data={"username": "folder-import-browser", "password": "browser-test-password"},
        )
        with client.session_transaction() as session:
            session["simpleoffice_language"] = "en"
        english = client.get("/documents/")
        self.assertEqual(200, english.status_code)
        english_body = english.get_data(as_text=True)
        self.assertIn("Import paused after ", english_body)
        self.assertIn("Folder import", english_body)
        self.assertIn("File import", english_body)
        with client.session_transaction() as session:
            session["simpleoffice_language"] = "de"
        german = client.get("/documents/")
        self.assertEqual(200, german.status_code)
        german_body = german.get_data(as_text=True)
        self.assertIn("Import nach ", german_body)
        self.assertIn("Ordnerimport", german_body)
        self.assertIn("Dateiimport", german_body)


if __name__ == "__main__":
    unittest.main()
