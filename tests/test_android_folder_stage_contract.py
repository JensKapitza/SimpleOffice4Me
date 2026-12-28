from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
JAVA = ROOT / "android/apk/app/src/main/java/de/simpleoffice4me/android"


class AndroidFolderStageContractTests(unittest.TestCase):
    def read(self, name):
        return (JAVA / name).read_text(encoding="utf-8")

    def test_explicit_folder_form_cap_and_owner(self):
        main = self.read("MainActivity.java")
        self.assertIn("folderStageUrl==='/documents/upload/folder-staging'", main)
        self.assertIn("stageLimit, owner.id()", main)
        self.assertIn("preparedTask.matchesStageLimit(stageLimit)", main)

    def test_unavailable_is_distinct_from_unlimited(self):
        main = self.read("MainActivity.java")
        task = self.read("AndroidFolderImportTask.java")
        transfer = self.read("FolderStagedTransfer.java")
        cursor = self.read("FolderStageCursor.java")
        self.assertIn("folderStageTotalLimit:'-1'", main)
        self.assertIn("String(stage??'-1')", main)
        self.assertIn("FolderStagedTransfer.validLimit(stageLimit)", main)
        self.assertIn("stageLimit == FolderStagedTransfer.UNAVAILABLE", task)
        self.assertIn("FolderStagedTransfer.allowedSize(stageLimit, entry.size)", task)
        self.assertIn("MAX_TOTAL = (1L << 53) - 1", transfer)
        self.assertIn("limit == 0 || size <= limit", transfer)
        self.assertIn("a.total()>FolderStagedTransfer.MAX_TOTAL", cursor)

    def test_existing_page_language_and_distinct_native_results(self):
        main = self.read("MainActivity.java")
        task = self.read("AndroidFolderImportTask.java")
        transfer = self.read("FolderStagedTransfer.java")
        self.assertIn("document.documentElement.lang==='en'", main)
        self.assertIn("preparedTask.setEnglish(english)", main)
        self.assertIn("private volatile boolean english", task)
        self.assertIn("Datei übertragen; Server bestätigt den Import", task)
        self.assertIn("File transferred; waiting for server confirmation", task)
        self.assertIn("Cancellation not confirmed", task)
        self.assertIn("The file or folder contents changed", task)
        self.assertIn("Folder access was revoked", task)
        self.assertIn("Import interrupted. Resume only with the unchanged source", task)
        self.assertIn("error instanceof FolderStagedTransfer.SourceChanged", task)
        self.assertIn("class SourceChanged extends IOException", transfer)
        self.assertNotIn("english", self.read("AndroidFolderImportGrantStore.java"))

    def test_retry_pending_bridge_is_current_owner_only_and_read_only(self):
        main = self.read("MainActivity.java")
        self.assertIn("retryPending:()=>Boolean(window.SimpleOfficeAndroid.folderImportRetryPending(bridgeToken))", main)
        method = main.split("public boolean folderImportRetryPending(String token) {", 1)[1].split("\n        }", 1)[0]
        for guard in ("folderImportBridgeAllowed(token)", "!queuedFolderImportOwner.isEmpty()",
                      "folderImportOwnerVisible()", "task != null", "task == folderImportTask", "task.isRetryPending()"):
            self.assertIn(guard, method)
        for mutation in ("confirm(", "cancel(", "execute(", "setEnglish("):
            self.assertNotIn(mutation, method)

    def test_only_oversized_entries_use_staged_transport(self):
        task = self.read("AndroidFolderImportTask.java")
        self.assertIn("estimatedBytes > Math.min(maxRequestBytes, FolderStagedTransfer.MAX_CHUNK)", task)
        self.assertIn("stageEligible(entry, nextBytes)", task)
        self.assertIn("upload(part.boundary, part.files", task)

    def test_exact_snapshot_and_cursor_before_transfer(self):
        task = self.read("AndroidFolderImportTask.java")
        self.assertIn("FolderStageCursor.requireSnapshot(saved, snapshot, saved.completed(), prefixBytes)", task)
        self.assertIn("saved.completed() > count", task)
        for field in ("entry.sortKey", "entry.relativePath", "entry.sourceIdentity",
                      "entry.uri.toString()", "entry.size", "entry.sourceModifiedMs"):
            self.assertIn(field, task)

    def test_confirmed_receipt_before_cursor_advance(self):
        task = self.read("AndroidFolderImportTask.java")
        staged = task.split("private void processStaged(", 1)[1].split("private void retryStaged", 1)[0]
        self.assertLess(staged.index("FolderStagedTransfer.transfer("),
                        staged.index("persistCursor(FolderStageCursor.advance(stagedCursor, 1, entry.size, true))"))
        persist = task.split("private void persistCursor(", 1)[1].split("private FolderStageHttp", 1)[0]
        self.assertLess(persist.index("AndroidFolderImportGrantStore.saveCursor"), persist.index("stagedCursor = next"))

    def test_cancel_only_explicit_owner_path_and_matching_descriptor(self):
        main = self.read("MainActivity.java")
        task = self.read("AndroidFolderImportTask.java")
        self.assertIn("task.cancelWithCleanup(executor)", main)
        self.assertIn('preparedTask.cancel() ? "session-changed"', main)
        self.assertIn("active.context().equals(api.context())", task)
        self.assertIn("api.delete(active.token())", task)
        self.assertIn("if (preserveForActivityRestart()) return;", task)

    def test_retirement_blocks_new_stage_cleanup_and_preserves_failed_cleanup(self):
        main = self.read("MainActivity.java")
        task = self.read("AndroidFolderImportTask.java")
        start = main.split("task = new AndroidFolderImportTask(", 1)[1]
        self.assertLess(start.index("folderImportRetirement.track(task)"), start.index("queuedFolderImportUris.clear()"))
        rejected = start.split("executor.execute(task);", 1)[1].split('return "unavailable";', 1)[0]
        self.assertIn("task.cancel()", rejected)
        self.assertNotIn("releaseFolderImportGrants", rejected)
        self.assertNotIn("dispatchFolderImportUpdate", rejected)
        self.assertIn("retiredFolderImports.record(folderImportRetirement)", main)
        self.assertIn("folderImportRetirement.retireAsync", main)
        self.assertIn("if (finished || !teardown.enter()) return;", task)
        cancel = task.split("synchronized boolean cancel() {", 1)[1].split("synchronized boolean cancelWithCleanup", 1)[0]
        self.assertLess(cancel.index("teardown.paused()"), cancel.index("releaseOwnedGrants()"))
        cleanup = task.split("synchronized boolean cancelWithCleanup", 1)[1].split("synchronized boolean pauseForActivityDestroy", 1)[0]
        self.assertLess(cleanup.index("teardown.paused()"), cleanup.index("worker.execute(this)"))
        finish = task.split("private boolean finishStagedCancellation()", 1)[1].split("private String formatPreview", 1)[0]
        for branch in ("catch (FolderStageHttp.Rejected error)", "catch (IOException | RuntimeException error)"):
            guarded = finish.split(branch, 1)[1]
            self.assertLess(guarded.index("if (preserveForActivityRestart()) return false;"), guarded.index("cancelled = false;"))
            self.assertTrue(guarded.strip().startswith("{\n                synchronized (this) {"))
        self.assertIn("teardown.leave(cleanupSucceeded)", task)
        self.assertIn("if (teardown.paused()) teardown.markQuiescent()", task)

    def test_restore_and_reselect_same_uri_not_append(self):
        main = self.read("MainActivity.java")
        self.assertIn("queuedFolderImportResumePending && !known", main)
        self.assertIn("reauthorize = known && !hasPersistedReadGrant(treeUri)", main)
        self.assertIn("if (!reauthorize) queuedFolderImportUris.add(treeUri)", main)

    def test_transport_fixed_route_current_cookie_and_no_redirect(self):
        http = self.read("FolderStageHttp.java")
        self.assertIn('ORIGIN + "documents/upload/folder-staging"', http)
        self.assertIn('request.setRequestProperty("Cookie", cookie)', http)
        self.assertIn('request.setRequestProperty("X-CSRF-Token", csrf)', http)
        self.assertIn("setInstanceFollowRedirects(false)", http)
        self.assertIn("MAX_RESPONSE = 16384", http)
        self.assertNotIn("Set-Cookie", http)

    def test_fake_native_contract_is_required_in_existing_saf_acceptance(self):
        runner = (ROOT / "tools/run_android_contacts_provider_acceptance.sh").read_text(encoding="utf-8")
        managed = (ROOT / "android/apk/app/src/androidTest/java/de/simpleoffice4me/android/ManagedContactsProviderAcceptance.java").read_text(encoding="utf-8")
        workflow = (ROOT / ".github/workflows/android-apk-build.yml").read_text(encoding="utf-8")
        self.assertIn("FolderStagedSafContractAcceptance.verify();", managed)
        self.assertIn('result.putString("simpleoffice_android_staged_folder_contract", "pass")', managed)
        self.assertIn("require_acceptance 'INSTRUMENTATION_RESULT: simpleoffice_android_staged_folder_contract=pass'", runner)
        self.assertIn("FolderStage*.java", workflow)
        self.assertIn("FolderStagedSafContractAcceptance.java", workflow)

    def test_real_native_folder_picker_has_its_own_required_disposable_step(self):
        workflow = (ROOT / ".github/workflows/android-apk-build.yml").read_text(encoding="utf-8")
        runner = (ROOT / "tools/run_android_nfc_fallback_acceptance.sh").read_text(encoding="utf-8")
        native = (ROOT / "tools/android_nfc_fallback_acceptance.py").read_text(encoding="utf-8")
        step = workflow.split("      - name: Verify real native staged SAF folder import on a fresh emulator", 1)[1]
        step = step.split("      - name:", 1)[0]
        self.assertIn("steps.nfc-fallback.outputs.staged-folder-picker == 'true'", step)
        self.assertIn("SIMPLEOFFICE_ANDROID_VERIFY_STAGED_FOLDER_PICKER: 'true'", step)
        self.assertNotIn("SIMPLEOFFICE_ANDROID_VERIFY_STAGED_FILE_PICKER:", step)
        self.assertNotIn("continue-on-error", step)
        self.assertIn("tests.test_android_staged_folder_picker_acceptance", step)
        self.assertIn("extra+=(--staged-folder-picker)", runner)
        self.assertIn("verify_staged_folder_import(page, NativeSourceDevice", native)
        self.assertIn("tools/android_staged_folder_picker_acceptance.py", workflow)

    def test_persistence_owner_and_import_binding(self):
        grant = self.read("AndroidFolderImportGrantStore.java")
        self.assertIn("requireCursorOwner(context, importId, ownerId)", grant)
        self.assertIn("!current.importId.equals(importId) || !current.ownerId.equals(ownerId)", grant)
        self.assertIn("remove(RESUME_KEY).remove(CURSOR_KEY)", grant)
        self.assertNotIn('"csrf_hash"', grant)


if __name__ == "__main__":
    unittest.main()
