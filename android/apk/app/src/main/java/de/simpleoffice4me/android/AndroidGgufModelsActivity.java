// SPDX-License-Identifier: GPL-3.0-or-later
package de.simpleoffice4me.android;

import android.app.Activity;
import android.app.ActivityManager;
import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.content.res.AssetFileDescriptor;
import android.database.Cursor;
import android.net.Uri;
import android.os.Bundle;
import android.os.CancellationSignal;
import android.provider.OpenableColumns;
import android.system.ErrnoException;
import android.system.Os;
import android.text.format.Formatter;
import android.util.Log;
import android.widget.ArrayAdapter;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.TextView;
import de.simpleoffice4me.android.gguf.GgufMemoryScreen;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;

/** Native, device-local file selection and staging; deliberately no engine or WebView file bridge. */
public final class AndroidGgufModelsActivity extends Activity {
    private static final String TAG = "GgufModels";
    private static final int PICK_MODEL = 1;

    private static final class Operation {
        final AtomicBoolean canceled = new AtomicBoolean();
        final CancellationSignal signal = new CancellationSignal();

        void cancel() {
            canceled.set(true);
            signal.cancel();
        }
    }

    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private final AndroidGgufRefreshRequest inventoryRefresh = new AndroidGgufRefreshRequest();
    private Operation active;
    private AlertDialog confirmation;
    private boolean pickerPending;
    private boolean stopped;
    private TextView status;
    private TextView resources;
    private TextView inventoryStatus;
    private Button pick;
    private Button cancel;
    private Button refresh;
    private ArrayAdapter<String> rows;
    private List<AndroidGgufModelInventory.Candidate> storedCandidates = Collections.emptyList();

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        setTitle(R.string.gguf_models_title);
        pickerPending = state != null && state.getBoolean("pickerPending");
        ListView list = new ListView(this);
        LinearLayout header = new LinearLayout(this);
        header.setOrientation(LinearLayout.VERTICAL);
        int padding = Math.round(16 * getResources().getDisplayMetrics().density);
        header.setPadding(padding, padding, padding, padding);
        TextView title = addText(header, R.string.gguf_models_title);
        title.setTextSize(22);
        addText(header, R.string.gguf_models_scope);
        resources = addText(header, R.string.gguf_models_checking);
        addText(header, R.string.gguf_models_ram_scope);
        pick = addButton(header, R.string.gguf_models_pick, this::pickDocument);
        cancel = addButton(header, R.string.gguf_models_cancel, this::cancelOperation);
        refresh = addButton(header, R.string.gguf_models_refresh, this::refreshInventory);
        status = addText(header, R.string.gguf_models_idle);
        status.setAccessibilityLiveRegion(TextView.ACCESSIBILITY_LIVE_REGION_POLITE);
        inventoryStatus = addText(header, R.string.gguf_models_checking);
        inventoryStatus.setAccessibilityLiveRegion(TextView.ACCESSIBILITY_LIVE_REGION_POLITE);
        list.addHeaderView(header, null, false);
        rows = new ArrayAdapter<>(this, android.R.layout.simple_list_item_1, new ArrayList<>());
        list.setAdapter(rows);
        list.setOnItemClickListener((parent, view, position, id) -> {
            int index = position - list.getHeaderViewsCount();
            if (stopped || active != null || pickerPending || confirmation != null
                    || index < 0 || index >= storedCandidates.size()) return;
            confirmRemoval(storedCandidates.get(index));
        });
        setContentView(list);
        updateControls();
    }

    private TextView addText(LinearLayout parent, int message) {
        TextView text = new TextView(this);
        text.setText(message);
        text.setTextSize(16);
        parent.addView(text);
        return text;
    }

    private Button addButton(LinearLayout parent, int label, Runnable action) {
        Button button = new Button(this);
        button.setText(label);
        button.setOnClickListener(view -> action.run());
        parent.addView(button);
        return button;
    }

    @Override protected void onStart() {
        super.onStart();
        stopped = false;
        if (!pickerPending) {
            inventoryRefresh.request();
            refreshIfDue();
        }
    }

    @Override protected void onStop() {
        stopped = true;
        if (confirmation != null) {
            confirmation.dismiss();
            status.setText(R.string.gguf_models_canceled);
        }
        cancelOperation();
        super.onStop();
    }

    @Override protected void onDestroy() {
        worker.shutdownNow();
        super.onDestroy();
    }

    @Override protected void onSaveInstanceState(Bundle state) {
        super.onSaveInstanceState(state);
        state.putBoolean("pickerPending", pickerPending);
    }

    private void updateControls() {
        boolean idle = active == null && !pickerPending && confirmation == null;
        pick.setEnabled(idle);
        refresh.setEnabled(idle);
        cancel.setEnabled(active != null && !active.canceled.get());
    }

    private File modelDirectory() throws IOException {
        return new File(getNoBackupFilesDir().getCanonicalFile(), "gguf-models");
    }

    private long usableSpace() {
        return getNoBackupFilesDir().getUsableSpace();
    }

    private Operation begin() {
        if (active != null || isFinishing() || isDestroyed()) return null;
        active = new Operation();
        updateControls();
        return active;
    }

    private void finish(Operation operation, Runnable present) {
        runOnUiThread(() -> {
            if (active != operation || isFinishing() || isDestroyed()) return;
            active = null;
            if (!stopped) present.run();
            else status.setText(R.string.gguf_models_canceled);
            updateControls();
            refreshIfDue();
        });
    }

    private void cancelOperation() {
        if (active != null) {
            active.cancel();
            status.setText(R.string.gguf_models_canceling);
            updateControls();
        }
    }

    private void refreshIfDue() {
        if (inventoryRefresh.isDue(!stopped, active == null && !pickerPending && confirmation == null)) {
            refreshInventory();
        }
    }

    private void refreshInventory() {
        Operation operation = begin();
        if (operation == null) return;
        inventoryRefresh.started();
        // Do not leave an old actionable snapshot after a failed or canceled refresh.
        storedCandidates = Collections.emptyList();
        rows.clear();
        resources.setText(R.string.gguf_models_checking);
        inventoryStatus.setText(R.string.gguf_models_checking);
        worker.execute(() -> {
            try {
                File directory = modelDirectory();
                AndroidGgufPartialImports.recoverAbandoned(directory, operation.canceled::get);
                List<AndroidGgufModelInventory.Candidate> candidates = AndroidGgufModelInventory.listStored(
                        directory, AndroidGgufImportPolicy.MAXIMUM_BYTES, operation.canceled::get);
                ActivityManager manager = getSystemService(ActivityManager.class);
                ActivityManager.MemoryInfo memory = new ActivityManager.MemoryInfo();
                if (manager != null) manager.getMemoryInfo(memory);
                long available = usableSpace();
                finish(operation, () -> {
                    if (operation.canceled.get()) {
                        inventoryStatus.setText(R.string.gguf_models_inventory_error);
                        status.setText(R.string.gguf_models_canceled);
                        return;
                    }
                    resources.setText(getString(R.string.gguf_models_resources,
                            fileSize(available), manager == null ? getString(R.string.gguf_models_unknown)
                                    : fileSize(memory.availMem),
                            fileSize(AndroidGgufImportPolicy.MAXIMUM_BYTES),
                            fileSize(AndroidGgufImportPolicy.RESERVE_BYTES)));
                    storedCandidates = candidates;
                    rows.clear();
                    for (AndroidGgufModelInventory.Candidate candidate : candidates) {
                        GgufMemoryScreen.Result screen = manager == null
                                ? GgufMemoryScreen.Result.UNKNOWN
                                : GgufMemoryScreen.evaluate(candidate.sizeBytes, memory.availMem,
                                        memory.totalMem, memory.threshold, memory.lowMemory);
                        rows.add(getString(R.string.gguf_models_row, candidate.modelId,
                                fileSize(candidate.sizeBytes), getString(memoryScreenMessage(screen))));
                    }
                    inventoryStatus.setText(getString(R.string.gguf_models_count, candidates.size()));
                });
            } catch (IOException | RuntimeException error) {
                logFailure(error);
                finish(operation, () -> {
                    inventoryStatus.setText(R.string.gguf_models_inventory_error);
                    if (operation.canceled.get()) status.setText(R.string.gguf_models_canceled);
                });
            }
        });
    }

    private static int memoryScreenMessage(GgufMemoryScreen.Result result) {
        switch (result) {
            case LOW_MEMORY: return R.string.gguf_models_ram_low;
            case INSUFFICIENT: return R.string.gguf_models_ram_insufficient;
            case BUDGET_ONLY: return R.string.gguf_models_ram_budget;
            default: return R.string.gguf_models_ram_unknown;
        }
    }

    private String fileSize(long size) {
        return Formatter.formatFileSize(this, size);
    }

    private void pickDocument() {
        if (active != null || pickerPending || confirmation != null) return;
        Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
        intent.setType("*/*");
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.putExtra(Intent.EXTRA_LOCAL_ONLY, true);
        intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
        pickerPending = true;
        updateControls();
        try {
            startActivityForResult(intent, PICK_MODEL);
        } catch (ActivityNotFoundException | SecurityException error) {
            pickerPending = false;
            status.setText(R.string.gguf_models_picker_error);
            updateControls();
        }
    }

    @Override protected void onActivityResult(int requestCode, int resultCode, Intent result) {
        super.onActivityResult(requestCode, resultCode, result);
        if (requestCode != PICK_MODEL || !pickerPending) return;
        pickerPending = false;
        updateControls();
        if (resultCode != RESULT_OK) {
            status.setText(R.string.gguf_models_canceled);
            refreshInventory();
            return;
        }
        Uri uri = result == null ? null : result.getData();
        if (uri == null || !"content".equals(uri.getScheme()) || uri.getAuthority() == null
                || (result.getClipData() != null && (result.getClipData().getItemCount() != 1
                || !uri.equals(result.getClipData().getItemAt(0).getUri())))) {
            status.setText(R.string.gguf_models_picker_error);
            refreshInventory();
            return;
        }
        inspectSelection(uri);
    }

    private long declaredSize(Uri uri, Operation operation) {
        try (Cursor cursor = getContentResolver().query(uri, new String[]{OpenableColumns.SIZE},
                null, null, null, operation.signal)) {
            if (cursor != null && cursor.moveToFirst() && !cursor.isNull(0)) return cursor.getLong(0);
        }
        return -1;
    }

    private void inspectSelection(Uri uri) {
        Operation operation = begin();
        if (operation == null) return;
        status.setText(R.string.gguf_models_checking);
        worker.execute(() -> {
            try {
                long size = declaredSize(uri, operation);
                AndroidGgufImportPolicy.Admission admission = AndroidGgufImportPolicy.admit(size, usableSpace());
                finish(operation, () -> {
                    if (operation.canceled.get()) status.setText(R.string.gguf_models_canceled);
                    else if (admission != AndroidGgufImportPolicy.Admission.READY) showAdmission(admission);
                    else confirmSelection(uri, size);
                });
            } catch (RuntimeException error) {
                reportError(operation);
                logFailure(error);
            }
        });
    }

    private void confirmSelection(Uri uri, long size) {
        confirmation = new AlertDialog.Builder(this)
                .setTitle(R.string.gguf_models_confirm_title)
                .setMessage(getString(R.string.gguf_models_confirm, fileSize(size), size))
                .setNegativeButton(android.R.string.cancel, (dialog, which) ->
                        status.setText(R.string.gguf_models_canceled))
                .setPositiveButton(R.string.gguf_models_import, (dialog, which) -> importSelection(uri, size))
                .create();
        confirmation.setOnDismissListener(dialog -> {
            confirmation = null;
            updateControls();
            refreshIfDue();
        });
        confirmation.show();
        updateControls();
    }

    private void importSelection(Uri uri, long size) {
        Operation operation = begin();
        if (operation == null) return;
        status.setText(R.string.gguf_models_importing);
        worker.execute(() -> {
            try {
                long available = usableSpace();
                AndroidGgufImportPolicy.Admission admission = AndroidGgufImportPolicy.admit(size, available);
                if (admission != AndroidGgufImportPolicy.Admission.READY) {
                    finish(operation, () -> showAdmission(admission));
                    return;
                }
                File directory = modelDirectory();
                AssetFileDescriptor descriptor = getContentResolver().openAssetFileDescriptor(uri, "r", operation.signal);
                if (descriptor == null) throw new IOException("No model descriptor");
                InputStream source;
                try {
                    source = descriptor.createInputStream();
                } catch (IOException | RuntimeException failure) {
                    try {
                        descriptor.close();
                    } catch (IOException closing) {
                        failure.addSuppressed(closing);
                    }
                    throw failure;
                }
                // The store owns and closes this stream and publishes only after EOF.
                AndroidGgufModelStore.Result imported = AndroidGgufModelStore.stage(
                        AndroidGgufImportPolicy.exactLength(source, size), directory,
                        AndroidGgufImportPolicy.MAXIMUM_BYTES, available,
                        AndroidGgufImportPolicy.RESERVE_BYTES, operation.canceled::get,
                        AndroidGgufModelsActivity::publishWithoutReplace);
                finish(operation, () -> {
                    showResult(imported.status);
                    refreshInventory();
                });
            } catch (IOException | RuntimeException error) {
                logFailure(error);
                finish(operation, () -> {
                    status.setText(operation.canceled.get()
                            ? R.string.gguf_models_canceled : R.string.gguf_models_import_error);
                    // Publication may have completed before temporary-name cleanup failed.
                    refreshInventory();
                });
            }
        });
    }

    // Android API 21+: link creates the final name atomically, or fails if any entry exists.
    // The store then removes its temporary name; never fall back to an overwriting rename.
    private static void publishWithoutReplace(File temporary, File destination) throws IOException {
        try {
            Os.link(temporary.getAbsolutePath(), destination.getAbsolutePath());
        } catch (ErrnoException error) {
            throw new IOException("Could not publish staged model without replacing an entry", error);
        }
    }

    private void confirmRemoval(AndroidGgufModelInventory.Candidate candidate) {
        confirmation = new AlertDialog.Builder(this)
                .setTitle(R.string.gguf_models_remove_title)
                .setMessage(getString(R.string.gguf_models_remove_confirm,
                        candidate.modelId, fileSize(candidate.sizeBytes)))
                .setNegativeButton(android.R.string.cancel, (dialog, which) ->
                        status.setText(R.string.gguf_models_canceled))
                .setNeutralButton(R.string.gguf_models_verify, (dialog, which) -> verifySelection(candidate))
                .setPositiveButton(R.string.gguf_models_remove, (dialog, which) -> removeSelection(candidate))
                .create();
        confirmation.setOnDismissListener(dialog -> {
            confirmation = null;
            updateControls();
            refreshIfDue();
        });
        confirmation.show();
        updateControls();
    }

    private void verifySelection(AndroidGgufModelInventory.Candidate candidate) {
        Operation operation = begin();
        if (operation == null) return;
        status.setText(R.string.gguf_models_verifying);
        worker.execute(() -> {
            try {
                AndroidGgufModelStore.verifyStored(modelDirectory(), candidate.modelId,
                        candidate.sizeBytes, operation.canceled::get);
                finish(operation, () -> {
                    if (operation.canceled.get()) status.setText(R.string.gguf_models_canceled);
                    else status.setText(getString(R.string.gguf_models_verified, candidate.modelId));
                });
            } catch (IOException | RuntimeException error) {
                logFailure(error);
                finish(operation, () -> status.setText(operation.canceled.get()
                        ? R.string.gguf_models_canceled : R.string.gguf_models_verify_error));
            }
        });
    }

    private void removeSelection(AndroidGgufModelInventory.Candidate candidate) {
        Operation operation = begin();
        if (operation == null) return;
        status.setText(R.string.gguf_models_removing);
        worker.execute(() -> {
            try {
                boolean removed;
                // Serialize with the existing publication/duplicate check in this process.
                synchronized (AndroidGgufModelStore.class) {
                    removed = AndroidGgufModelInventory.removeStored(modelDirectory(),
                            candidate, operation.canceled::get);
                }
                finish(operation, () -> {
                    status.setText(removed ? R.string.gguf_models_removed : R.string.gguf_models_canceled);
                    refreshInventory();
                });
            } catch (IOException | RuntimeException error) {
                logFailure(error);
                finish(operation, () -> {
                    status.setText(R.string.gguf_models_remove_error);
                    refreshInventory();
                });
            }
        });
    }

    private void showAdmission(AndroidGgufImportPolicy.Admission admission) {
        switch (admission) {
            case UNKNOWN_SIZE: status.setText(R.string.gguf_models_unknown_size); break;
            case INVALID_SIZE: status.setText(R.string.gguf_models_invalid); break;
            case TOO_LARGE: status.setText(R.string.gguf_models_too_large); break;
            case LOW_STORAGE: status.setText(R.string.gguf_models_low_storage); break;
            default: status.setText(R.string.gguf_models_idle);
        }
    }

    private void showResult(AndroidGgufModelStore.Status result) {
        switch (result) {
            case IMPORTED: status.setText(R.string.gguf_models_imported); break;
            case ALREADY_PRESENT: status.setText(R.string.gguf_models_duplicate); break;
            case CANCELED: status.setText(R.string.gguf_models_canceled); break;
            case TOO_LARGE: status.setText(R.string.gguf_models_too_large); break;
            case LOW_STORAGE: status.setText(R.string.gguf_models_low_storage); break;
            case INVALID_GGUF: status.setText(R.string.gguf_models_invalid); break;
        }
    }

    private void reportError(Operation operation) {
        finish(operation, () -> status.setText(operation.canceled.get()
                ? R.string.gguf_models_canceled : R.string.gguf_models_import_error));
    }

    private static void logFailure(Exception error) {
        // Do not log selected URIs, paths, provider errors or model contents.
        Log.w(TAG, "Local model operation failed: " + error.getClass().getSimpleName());
    }
}
