"""Browser conflict preflight for folder selection before HTTP batching."""
from __future__ import annotations

import importlib.util
import re
import unittest
from pathlib import Path

from app import app
from tests import test_folder_import_browser as browser_base
from tests.test_folder_import_browser import (
    _FILE_COMPLETED_RE,
    _FOLDER_COMPLETED_RE,
    _PAUSED_STATUS_RE,
)


@unittest.skipUnless(importlib.util.find_spec("playwright"), "install the web-export extra")
class FolderImportBrowserConflictTests(unittest.TestCase):
    # Reuse the shared browser fixture without inheriting (which would
    # run the whole base suite a second time under this module).
    setUp = browser_base.FolderImportBrowserTests.setUp
    tearDown = browser_base.FolderImportBrowserTests.tearDown
    _select_folder_files = browser_base.FolderImportBrowserTests._select_folder_files
    _launch_chromium = browser_base.FolderImportBrowserTests._launch_chromium

    def test_browser_import_batches_large_file_counts_and_path_manifests(self):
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
                supported = page.locator("#document-folder").evaluate("input => 'webkitdirectory' in input")
                if not supported:
                    self.skipTest("Chromium on this host does not expose webkitdirectory")
                page.evaluate("""() => {
                  window.uploadBatches = [];
                  window.previewRequests = 0;
                  const originalFetch = window.fetch.bind(window);
                  const previewUrl = document.getElementById('document-upload-form').dataset.previewUrl;
                  window.fetch = (url, options) => {
                    if (url === previewUrl) window.previewRequests++;
                    return originalFetch(url, options);
                  };
                  window.cancelAfterFirstBatch = true;
                  window.SimpleOfficeDocumentUpload.send = async (_url, options) => {
                    const form = options.body;
                    const files = form.getAll('files');
                    const pathManifest = form.get('relative_paths') || '';
                    const sourceManifest = form.get('source_ids') || '';
                    window.uploadBatches.push({
                      count: files.length,
                      importId: form.get('import_id'),
                      folderImport: form.get('folder_import'),
                      pathBytes: new TextEncoder().encode(pathManifest).length,
                      sourceBytes: new TextEncoder().encode(sourceManifest).length,
                      paths: pathManifest ? JSON.parse(pathManifest) : [],
                      sourceIds: sourceManifest ? JSON.parse(sourceManifest) : [],
                      sourceModified: JSON.parse(form.get('source_modified_ms') || '[]'),
                    });
                    if (window.cancelAfterFirstBatch) {
                      window.cancelAfterFirstBatch = false;
                      document.getElementById('cancel-folder-import').click();
                    }
                    return new Response(JSON.stringify({ok: true, stored: files.length}), {
                      status: 200, headers: {'Content-Type': 'application/json'},
                    });
                  };
                }""")
                submit = page.locator("#document-upload-form button[type=submit]")
                selection = page.locator("#document-selection")
                # The conflicting path is in the second HTTP batch, not the first.
                self._select_folder_files(page, [
                    "root/Reports/a.txt",
                    *[f"root/filler-{index}.txt" for index in range(99)],
                    "root/reports/b.txt",
                ])
                expect(submit).to_be_disabled()
                expect(selection).to_have_attribute("role", "alert")
                expect(selection).to_contain_text(re.compile(r"paths conflict|Ordnerpfade stehen im Konflikt"))
                # Even a submit event dispatched directly must not start a batch.
                page.locator("#document-upload-form").evaluate(
                    "form => form.dispatchEvent(new Event('submit', {bubbles: true, cancelable: true}))"
                )
                self.assertEqual([], page.evaluate("window.uploadBatches"))
                preview_button = page.locator("#preview-folder-import")
                preview_button.click()
                expect(selection).to_contain_text(re.compile(r"paths conflict|Ordnerpfade stehen im Konflikt"))
                expect(page.locator("#folder-import-preview")).to_be_hidden()
                self.assertEqual(0, page.evaluate("window.previewRequests"))
                # A nonportable path in a later batch must also prevent partial writes.
                self._select_folder_files(page, [
                    *[f"root/filler-{index}.txt" for index in range(100)],
                    "root/CON.txt",
                ])
                expect(submit).to_be_disabled()
                expect(selection).to_have_attribute("role", "alert")
                expect(selection).to_contain_text(re.compile(r"not portable|nicht portabel"))
                page.locator("#document-upload-form").evaluate(
                    "form => form.dispatchEvent(new Event('submit', {bubbles: true, cancelable: true}))"
                )
                preview_button.click()
                expect(selection).to_contain_text(re.compile(r"not portable|nicht portabel"))
                self.assertEqual([], page.evaluate("window.uploadBatches"))
                self.assertEqual(0, page.evaluate("window.previewRequests"))
                expect(page.locator("#folder-import-preview")).to_be_hidden()
                # Unicode case folding must also catch directory aliases across batches.
                self._select_folder_files(page, [
                    "root/Straße/a.txt",
                    *[f"root/filler-{index}.txt" for index in range(99)],
                    "root/STRASSE/b.txt",
                ])
                expect(submit).to_be_disabled()
                expect(selection).to_have_attribute("role", "alert")
                expect(selection).to_contain_text(re.compile(r"paths conflict|Ordnerpfade stehen im Konflikt"))
                page.locator("#document-upload-form").evaluate(
                    "form => form.dispatchEvent(new Event('submit', {bubbles: true, cancelable: true}))"
                )
                preview_button.click()
                self.assertEqual([], page.evaluate("window.uploadBatches"))
                self.assertEqual(0, page.evaluate("window.previewRequests"))
                expect(page.locator("#folder-import-preview")).to_be_hidden()
                # A non-conflicting selection must still reach the real preview endpoint.
                self._select_folder_files(page, ["root/Reports/a.txt", "root/Reports/b.txt"])
                preview_button.click()
                expect(page.locator("#folder-import-preview tbody")).to_contain_text("root/Reports/b.txt")
                self.assertEqual(1, page.evaluate("window.previewRequests"))
                # Reject a file that cannot fit even an otherwise empty batch,
                # before sending any preceding files (folder and flat selection).
                page.evaluate("""() => {
                  const form = document.getElementById('document-upload-form');
                  window.originalUploadLimit = form.dataset.maxUploadBytes;
                  form.dataset.maxUploadBytes = '7000';
                }""")
                for selector in ("#document-folder", "#document-files"):
                    page.locator(selector).evaluate("""input => {
                      const transfer = new DataTransfer();
                      for (let i = 0; i <= 100; i++) {
                        const name = 'file-' + i + '.txt';
                        const file = new File([i === 100 ? new Uint8Array(7000) : 'x'], name);
                        if (input.id === 'document-folder') {
                          Object.defineProperty(file, 'webkitRelativePath', {value: 'root/' + name});
                        }
                        transfer.items.add(file);
                      }
                      input.files = transfer.files;
                      input.dispatchEvent(new Event('change', {bubbles: true}));
                    }""")
                    page.locator("#document-upload-form").evaluate(
                        "form => form.dispatchEvent(new Event('submit', {bubbles: true, cancelable: true}))"
                    )
                    expect(selection).to_have_attribute("role", "alert")
                    expect(selection).to_contain_text(re.compile(r"exceeds the upload limit|überschreitet das Upload-Limit"))
                    self.assertEqual([], page.evaluate("window.uploadBatches"))
                    expect(page.locator("#cancel-folder-import")).to_be_hidden()
                page.evaluate("""() => {
                  document.getElementById('document-upload-form').dataset.maxUploadBytes = window.originalUploadLimit;
                }""")
                # A reserved filename late in a flat selection must not
                # let the first (otherwise valid) upload batch through.
                page.locator("#document-files").evaluate("""input => {
                  const transfer = new DataTransfer();
                  for (let i = 0; i <= 100; i++) {
                    const name = i === 100 ? 'CON.txt' : 'safe-' + i + '.txt';
                    transfer.items.add(new File(['x'], name, {type: 'text/plain'}));
                  }
                  input.files = transfer.files;
                  input.dispatchEvent(new Event('change', {bubbles: true}));
                }""")
                expect(submit).to_be_enabled()
                submit.click()
                expect(selection).to_have_attribute("role", "alert")
                expect(selection).to_contain_text(re.compile(
                    r"selected filename is invalid|ausgewählter Dateiname ist ungültig"
                ))
                self.assertEqual([], page.evaluate("window.uploadBatches"))
                expect(page.locator("#cancel-folder-import")).to_be_hidden()
                self._select_folder_files(page, [f"root/file-{index}.txt" for index in range(1001)])
                self.assertTrue(submit.is_enabled())
                page.locator("#document-upload-form button[type=submit]").click()
                expect(page.locator("#document-selection")).to_contain_text(_PAUSED_STATUS_RE)
                self.assertEqual(1, len(page.evaluate("window.uploadBatches")))
                import_id = page.evaluate("window.uploadBatches[0].importId")
                page.reload()
                page.evaluate("""() => {
                  window.uploadBatches = [];
                  window.SimpleOfficeDocumentUpload.send = async (_url, options) => {
                    const form = options.body;
                    const files = form.getAll('files');
                    const pathManifest = form.get('relative_paths') || '';
                    const sourceManifest = form.get('source_ids') || '';
                    window.uploadBatches.push({
                      importId: form.get('import_id'),
                      folderImport: form.get('folder_import'), count: files.length,
                      pathBytes: new TextEncoder().encode(pathManifest).length,
                      sourceBytes: new TextEncoder().encode(sourceManifest).length,
                      paths: pathManifest ? JSON.parse(pathManifest) : [],
                      sourceIds: sourceManifest ? JSON.parse(sourceManifest) : [],
                      sourceModified: JSON.parse(form.get('source_modified_ms') || '[]'),
                    });
                    return new Response(JSON.stringify({ok: true, stored: files.length}), {
                      status: 200, headers: {'Content-Type': 'application/json'},
                    });
                  };
                }""")
                self._select_folder_files(page, [f"root/file-{index}.txt" for index in range(1001)])
                page.locator("#document-upload-form button[type=submit]").click()
                expect(page.locator("#document-selection")).to_contain_text(_FOLDER_COMPLETED_RE)
                large_import = page.evaluate("window.uploadBatches")
                self.assertEqual(11, len(large_import))
                self.assertEqual(1001, sum(batch["count"] for batch in large_import))
                self.assertTrue(all(batch["count"] <= 100 for batch in large_import))
                self.assertEqual({import_id}, {batch["importId"] for batch in large_import})
                for batch in large_import:
                    self.assertEqual(
                        [1234567890 + int(Path(path).stem.rsplit("-", 1)[1]) for path in batch["paths"]],
                        batch["sourceModified"],
                    )

                page.evaluate("window.uploadBatches = []")
                deep = "root/" + "/".join(["d" * 120] * 16) + "/"
                self._select_folder_files(page, [deep + f"file-{index}.txt" for index in range(210)])
                self.assertTrue(page.locator("#document-upload-form button[type=submit]").is_enabled())
                page.locator("#document-upload-form button[type=submit]").click()
                expect(page.locator("#document-selection")).to_contain_text(_FOLDER_COMPLETED_RE)
                long_path_import = page.evaluate("window.uploadBatches")
                self.assertEqual(3, len(long_path_import))
                self.assertEqual(210, sum(batch["count"] for batch in long_path_import))
                self.assertTrue(all(batch["pathBytes"] <= 400000 for batch in long_path_import))

                page.evaluate("window.uploadBatches = []")
                page.locator("#document-files").evaluate(
                    """input => {
                      const transfer = new DataTransfer();
                      for (let index = 0; index < 1001; index++) {
                        transfer.items.add(new File(['plain-' + index], 'plain-' + index + '.txt', {
                          type: 'text/plain',
                        }));
                      }
                      input.files = transfer.files;
                      input.dispatchEvent(new Event('change', {bubbles: true}));
                    }"""
                )
                self.assertTrue(page.locator("#document-upload-form button[type=submit]").is_enabled())
                page.locator("#document-upload-form button[type=submit]").click()
                expect(page.locator("#document-selection")).to_contain_text(_FILE_COMPLETED_RE)
                file_import = page.evaluate("window.uploadBatches")
                self.assertEqual(11, len(file_import))
                self.assertEqual(1001, sum(batch["count"] for batch in file_import))
                self.assertTrue(all(batch["count"] <= 100 for batch in file_import))
                self.assertTrue(all(batch["folderImport"] == "0" for batch in file_import))
                self.assertTrue(all(not batch["sourceModified"] for batch in file_import))
            finally:
                context.close()
                browser.close()

