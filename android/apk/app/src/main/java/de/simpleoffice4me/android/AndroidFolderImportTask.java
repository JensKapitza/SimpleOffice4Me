package de.simpleoffice4me.android;

import android.content.ContentResolver;
import android.content.Context;
import android.database.Cursor;
import android.database.sqlite.SQLiteException;
import android.net.Uri;
import android.os.CancellationSignal;
import android.os.Handler;
import android.os.Looper;
import android.provider.DocumentsContract;
import android.util.Log;
import android.webkit.CookieManager;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedInputStream;
import java.io.BufferedOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.security.NoSuchAlgorithmException;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.atomic.AtomicBoolean;

/** Streams a user-selected SAF tree through the authenticated document upload route. */
final class AndroidFolderImportTask implements Runnable, AndroidFolderImportRetirements.Task {
    interface Listener {
        void onUpdate(String state, int completedFiles, int totalFiles, String message);
    }

    private static final String LOCAL_URL = "http://127.0.0.1:8765/";
    private static final String UPLOAD_URL = LOCAL_URL + "documents/upload";
    static final int MAX_TREES = 20;
    private static final int MAX_DEPTH = 64;
    private static final int MAX_PATH_BYTES = 4096;
    private static final int MAX_MANIFEST_BYTES = 400000;
    private static final int MAX_SOURCE_IDS_BYTES = 100000;
    private static final int MAX_MODIFIED_MANIFEST_BYTES = 32000;
    private static final int BUFFER_SIZE = 64 * 1024;

    private final Context context;
    private final List<Uri> treeUris;
    private final List<Uri> ownedGrantUris;
    private final String csrfToken;
    private final long maxRequestBytes;
    private final Listener listener;
    private volatile HttpURLConnection connection;
    private volatile InputStream activeInput;
    private volatile CancellationSignal activeQuery;
    private volatile boolean cancelled;
    private volatile boolean requestBodySent;
    private volatile boolean running;
    private volatile boolean confirmed;
    private volatile boolean finished;
    private volatile boolean preservingForActivityDestroy;
    private volatile boolean retryPending;
    private volatile String currentState = "queued";
    private volatile String currentMessage = "Ordnerimport vorgemerkt.";
    private volatile PreparedUpload preparedUpload;
    private String importId;
    private int completedFiles;
    private long completedBytes;
    private String completedSortKey = "";
    private final AtomicBoolean grantsReleased = new AtomicBoolean();
    private final AndroidFolderImportTeardown teardown = new AndroidFolderImportTeardown();

    AndroidFolderImportTask(Context context, List<Uri> treeUris, List<Uri> ownedGrantUris,
            String csrfToken, String importId, long maxRequestBytes, Listener listener) {
        this.context = context.getApplicationContext();
        this.treeUris = Collections.unmodifiableList(new ArrayList<>(treeUris));
        this.ownedGrantUris = Collections.unmodifiableList(new ArrayList<>(ownedGrantUris));
        this.csrfToken = csrfToken == null ? "" : csrfToken;
        this.importId = importId;
        this.maxRequestBytes = maxRequestBytes;
        this.listener = listener;
    }

    synchronized boolean cancel() {
        if (requestBodySent) return false;
        cancelled = true;
        cancelActiveWork();
        if (preparedUpload != null && !running && !finished) {
            finished = true;
            try {
                closePreparedInventory();
                releaseOwnedGrants();
                notifyListener("cancelled", 0, 0, "Ordnerimport abgebrochen.");
            } catch (RuntimeException error) {
                teardown.fail();
                throw error;
            }
        }
        return true;
    }

    synchronized boolean pauseForActivityDestroy() {
        return pauseForActivityDestroy(null);
    }

    /** Observe local resource cleanup on the Activity owner thread, not server commit. */
    synchronized boolean pauseForActivityDestroy(Runnable onQuiescent) {
        boolean alreadyRequested = teardown.paused();
        teardown.requestPause();
        if (onQuiescent != null && !teardown.register(
                new Handler(Looper.getMainLooper())::post, onQuiescent)) {
            throw new IllegalStateException("Folder teardown observer already registered");
        }
        if (alreadyRequested || teardown.quiescent()) return true;
        try {
            if (!finished) {
                preservingForActivityDestroy = true;
                cancelled = true;
                cancelActiveWork();
            }
            if (!teardown.active()) {
                if (!finished) closePreparedInventory();
                teardown.markQuiescent();
            }
        } catch (RuntimeException error) {
            teardown.fail();
            throw error;
        }
        return true;
    }

    @Override
    public synchronized AndroidFolderImportRetirements.State retirementState() {
        if (teardown.failed()) return AndroidFolderImportRetirements.State.FAILED;
        return finished && !teardown.active()
                ? AndroidFolderImportRetirements.State.CLEAN : AndroidFolderImportRetirements.State.PENDING;
    }

    @Override
    public void observePause(Runnable onQuiescent) {
        pauseForActivityDestroy(onQuiescent);
    }

    private void cancelActiveWork() {
        HttpURLConnection active = connection;
        if (active != null) active.disconnect();
        CancellationSignal query = activeQuery;
        if (query != null) query.cancel();
        InputStream input = activeInput;
        if (input != null) {
            try {
                input.close();
            } catch (IOException ignored) {
                // Closing an active SAF stream is best-effort cancellation cleanup.
            }
        }
    }

    synchronized boolean confirm() {
        if (preparedUpload == null || running || confirmed || finished || cancelled) return false;
        confirmed = true;
        return true;
    }

    boolean isPrepared() {
        return preparedUpload != null && !finished && !cancelled;
    }

    boolean isRunning() {
        return running;
    }

    boolean isRetryPending() {
        return retryPending;
    }

    String getCurrentState() {
        return currentState;
    }

    String getCurrentMessage() {
        return currentMessage;
    }

    int getTreeCount() {
        return treeUris.size();
    }

    List<Uri> getOwnedGrantUris() {
        return ownedGrantUris;
    }

    String getPreviewMessage() {
        PreparedUpload batch = preparedUpload;
        return batch == null ? "" : batch.previewMessage;
    }

    boolean matchesCsrf(String value) {
        return value != null && MessageDigest.isEqual(
                csrfToken.getBytes(StandardCharsets.UTF_8), value.getBytes(StandardCharsets.UTF_8));
    }

    @Override
    public void run() {
        synchronized (this) {
            if (finished || !teardown.enter()) return;
            running = true;
            retryPending = false;
        }
        boolean terminal = false;
        try {
            checkCancelled();
            if (treeUris.isEmpty() || treeUris.size() > MAX_TREES) {
                throw new ImportFailure("Bitte höchstens 20 Ordner pro Import auswählen.");
            }
            for (Uri uri : treeUris) {
                if (!uri.isHierarchical() || !"content".equalsIgnoreCase(uri.getScheme())
                        || !hasPersistedReadGrant(uri)) {
                    throw new ImportFailure("Eine Ordnerfreigabe ist ungültig oder wurde widerrufen.");
                }
            }
            if (preparedUpload == null) {
                notifyListener("scanning", 0, 0, "Ordner und Dateigrößen werden geprüft …");
                preparedUpload = prepareUpload();
                checkCancelled();
                // Publish the actionable preview only after run() has released its running state.
                return;
            }
            if (!confirmed) return;
            PreparedUpload batch = preparedUpload;
            if (!(batch.files instanceof AndroidFolderImportInventory)) {
                throw new ImportFailure("Die geprüfte Dateiliste ist nicht mehr verfügbar.");
            }
            AndroidFolderImportInventory inventory = (AndroidFolderImportInventory) batch.files;
            int totalFiles = batch.files.size();
            notifyListener("uploading", completedFiles, batch.files.size(),
                    String.format(Locale.ROOT, "%d von %d Dateien, %.1f von %.1f MiB werden importiert …",
                            completedFiles, batch.files.size(), completedBytes / 1048576.0,
                            batch.totalBytes / 1048576.0));
            if (importId == null || importId.isEmpty()) {
                importId = java.util.UUID.randomUUID().toString().replace("-", "");
            }
            while (completedFiles < totalFiles) {
                checkCancelled();
                List<AndroidFolderImportInventory.Entry> candidates = inventory.readRange(completedSortKey, 100);
                if (candidates.isEmpty()) {
                    throw new ImportFailure("Die geprüfte Dateiliste ist unvollständig.");
                }
                List<AndroidFolderImportInventory.Entry> partFiles = new ArrayList<>(candidates.size());
                long bytes = 0;
                int pathBytes = 2;
                for (AndroidFolderImportInventory.Entry entry : candidates) {
                    int nextPathBytes = entry.relativePath.getBytes(StandardCharsets.UTF_8).length * 2 + 8;
                    long nextBytes = entry.size + nextPathBytes + 4096;
                    if (!partFiles.isEmpty() && (bytes + nextBytes > maxRequestBytes
                            || pathBytes + nextPathBytes > MAX_MANIFEST_BYTES)) break;
                    if (nextBytes > maxRequestBytes || nextPathBytes > MAX_MANIFEST_BYTES) {
                        throw new ImportFailure("Eine einzelne Datei überschreitet das Upload-Limit.");
                    }
                    bytes += nextBytes;
                    pathBytes += nextPathBytes;
                    partFiles.add(entry);
                }
                int end = completedFiles + partFiles.size();
                PreparedUpload part = prepareUpload(partFiles, importId);
                upload(part.boundary, part.files, part.fileHeaders, part.folderField,
                        part.manifestField, part.sourceIdsField, part.modifiedField, part.closing, part.bodyLength);
                requestBodySent = false;
                for (AndroidFolderImportInventory.Entry entry : partFiles) {
                    completedBytes = Math.addExact(completedBytes, entry.size);
                }
                completedSortKey = partFiles.get(partFiles.size() - 1).sortKey;
                completedFiles = end;
                inventory.touch();
                notifyListener("uploading", completedFiles, batch.files.size(),
                        String.format(Locale.ROOT, "%d von %d Dateien, %.1f von %.1f MiB verarbeitet.",
                                completedFiles, batch.files.size(), completedBytes / 1048576.0,
                                batch.totalBytes / 1048576.0));
            }
            finished = true;
            terminal = true;
            notifyListener("done", batch.files.size(), batch.files.size(), "Ordnerimport abgeschlossen.");
        } catch (ImportFailure error) {
            if (preserveForActivityRestart()) return;
            finished = true;
            terminal = true;
            String message = cancelled && completedFiles > 0
                    ? completedFiles + " vollständig importierte Datei(en) bleiben im Importordner. "
                            + "Der laufende Import wurde abgebrochen."
                    : error.getMessage();
            notifyListener(cancelled ? "cancelled" : "error", completedFiles,
                    preparedUpload == null ? 0 : preparedUpload.files.size(), message);
        } catch (RetryableImportFailure error) {
            if (preserveForActivityRestart()) return;
            requestBodySent = false;
            confirmed = false;
            retryPending = true;
            notifyListener("retry", completedFiles, preparedUpload.files.size(), error.getMessage());
        } catch (ArithmeticException error) {
            if (preserveForActivityRestart()) return;
            finished = true;
            terminal = true;
            notifyListener("error", 0, 0, "Der Ordnerstapel überschreitet das zulässige Größenlimit.");
        } catch (SecurityException error) {
            if (preserveForActivityRestart()) return;
            finished = true;
            terminal = true;
            notifyListener("error", 0, 0, "Der Zugriff auf den ausgewählten Ordner wurde widerrufen.");
        } catch (IOException error) {
            if (preserveForActivityRestart()) return;
            requestBodySent = false;
            if (cancelled) {
                finished = true;
                terminal = true;
                notifyListener("cancelled", completedFiles,
                        preparedUpload == null ? 0 : preparedUpload.files.size(),
                        completedFiles > 0
                                ? completedFiles + " vollständig importierte Datei(en) bleiben im Importordner. "
                                        + "Der laufende Import wurde abgebrochen."
                                : "Ordnerimport abgebrochen.");
            } else if (preparedUpload == null) {
                finished = true;
                terminal = true;
                notifyListener("error", 0, 0,
                        "Ordner konnte nicht geprüft werden. Zugriff und Speicherplatz prüfen.");
            } else {
                confirmed = false;
                retryPending = true;
                notifyListener("retry", completedFiles, preparedUpload.files.size(),
                        "Import unterbrochen. Verbindung prüfen und Import fortsetzen.");
            }
        } catch (SQLiteException error) {
            if (preserveForActivityRestart()) return;
            finished = true;
            terminal = true;
            notifyListener("error", completedFiles,
                    preparedUpload == null ? 0 : preparedUpload.files.size(),
                    "Der temporäre Gerätespeicher reicht für die Dateiliste nicht aus.");
        } catch (RuntimeException error) {
            if (preserveForActivityRestart()) return;
            finished = true;
            terminal = true;
            Log.e("AndroidFolderImport", "Folder import failed: " + error.getClass().getSimpleName());
            notifyListener(cancelled ? "cancelled" : "error", 0, 0,
                    cancelled ? "Ordnerimport abgebrochen." : "Ordnerimport fehlgeschlagen. Bitte Ordnerzugriff prüfen.");
        } finally {
            synchronized (this) {
                boolean cleanupSucceeded = false;
                try {
                    // Keep the existing preview/confirm ordering while excluding
                    // pause/cancel from the inventory's final cleanup.
                    running = false;
                    HttpURLConnection active = connection;
                    if (active != null) active.disconnect();
                    if (terminal) releaseOwnedGrants();
                    if (terminal || preservingForActivityDestroy) closePreparedInventory();
                    if (!terminal && !retryPending && preparedUpload != null && !confirmed && !cancelled) {
                        notifyListener("preview", preparedUpload.files.size(), preparedUpload.files.size(),
                                preparedUpload.previewMessage);
                    }
                    cleanupSucceeded = true;
                } finally {
                    teardown.leave(cleanupSucceeded);
                    if (teardown.paused()) teardown.markQuiescent();
                }
            }
        }
    }

    private PreparedUpload prepareUpload() throws ImportFailure, IOException {
        AndroidFolderImportInventory files = collectFiles();
        try {
            checkCancelled();
            if (files.size() == 0) {
                throw new ImportFailure("Der ausgewählte Ordner enthält keine Dateien.");
            }
            long totalBytes = files.totalBytes();
            String preview = files.size() + " Datei(en), "
                    + String.format(Locale.ROOT, "%.1f", totalBytes / 1048576.0)
                    + " MiB aus " + treeUris.size()
                    + " Ordner(n). Import erfolgt in Teilpaketen. Bitte bestätigen.";
            return new PreparedUpload("", files, Collections.emptyList(), new byte[0],
                    new byte[0], new byte[0], new byte[0], new byte[0], 0, totalBytes, preview);
        } catch (IOException | RuntimeException error) {
            files.close();
            throw error;
        }
    }

    private PreparedUpload prepareUpload(
            List<AndroidFolderImportInventory.Entry> files, String importId)
            throws ImportFailure, IOException {
        if (files.isEmpty()) throw new ImportFailure("Der ausgewählte Ordner enthält keine Dateien.");
        String boundary = "----SimpleOfficeFolder" + java.util.UUID.randomUUID().toString().replace("-", "");
        byte[] folderField = formField(boundary, "folder_import", "1");
        if (!importId.isEmpty()) {
            byte[] idField = formField(boundary, "import_id", importId);
            byte[] combined = new byte[folderField.length + idField.length];
            System.arraycopy(folderField, 0, combined, 0, folderField.length);
            System.arraycopy(idField, 0, combined, folderField.length, idField.length);
            folderField = combined;
        }
        JSONArray paths = new JSONArray();
        JSONArray sourceIds = new JSONArray();
        List<Long> modifiedTimes = new ArrayList<>(files.size());
        long bodyLength = folderField.length;
        long totalBytes = 0;
        List<byte[]> fileHeaders = new ArrayList<>(files.size());
        for (AndroidFolderImportInventory.Entry entry : files) {
            paths.put(entry.relativePath);
            sourceIds.put(entry.sourceIdentity);
            modifiedTimes.add(entry.sourceModifiedMs);
            byte[] header = fileHeader(boundary, entry.fileName());
            fileHeaders.add(header);
            bodyLength = Math.addExact(bodyLength, header.length);
            bodyLength = Math.addExact(bodyLength, entry.size);
            bodyLength = Math.addExact(bodyLength, 2); // CRLF after the file body.
            totalBytes = Math.addExact(totalBytes, entry.size);
        }
        byte[] manifestField = formField(boundary, "relative_paths", paths.toString());
        byte[] sourceIdsField = formField(boundary, "source_ids", sourceIds.toString());
        String modifiedManifest = FolderImportModifiedTimes.manifest(modifiedTimes);
        if (modifiedManifest.getBytes(StandardCharsets.UTF_8).length > MAX_MODIFIED_MANIFEST_BYTES) {
            throw new ImportFailure("Die Dateiänderungszeit-Liste ist zu groß.");
        }
        byte[] modifiedField = formField(boundary, "source_modified_ms", modifiedManifest);
        byte[] closing = ascii("--" + boundary + "--\r\n");
        bodyLength = Math.addExact(bodyLength, manifestField.length);
        bodyLength = Math.addExact(bodyLength, sourceIdsField.length);
        bodyLength = Math.addExact(bodyLength, modifiedField.length);
        bodyLength = Math.addExact(bodyLength, closing.length);
        if (paths.toString().getBytes(StandardCharsets.UTF_8).length > MAX_MANIFEST_BYTES) {
            throw new ImportFailure("Die Pfadliste ist zu groß. Bitte einen kleineren Ordnerstapel auswählen.");
        }
        if (sourceIds.toString().getBytes(StandardCharsets.UTF_8).length > MAX_SOURCE_IDS_BYTES) {
            throw new ImportFailure("Die Herkunfts-ID-Liste ist zu groß. Bitte einen kleineren Ordnerstapel auswählen.");
        }
        if (maxRequestBytes <= 0 || bodyLength > maxRequestBytes) {
            throw new ImportFailure("Der Ordnerstapel überschreitet das konfigurierte Upload-Limit.");
        }
        String preview = files.size() + " Datei(en), "
                + String.format(Locale.ROOT, "%.1f", totalBytes / 1048576.0)
                + " MiB aus " + treeUris.size()
                + " Ordner(n). Ziel: neuer eindeutiger Importordner. Bitte bestätigen.";
        return new PreparedUpload(boundary, files, fileHeaders, folderField,
                manifestField, sourceIdsField, modifiedField, closing, bodyLength, totalBytes, preview);
    }

    private void releaseOwnedGrants() {
        if (!grantsReleased.compareAndSet(false, true)) return;
        for (Uri uri : ownedGrantUris) {
            AndroidFolderImportGrantStore.releaseOwnedReadGrant(context, uri);
        }
    }

    private AndroidFolderImportInventory collectFiles() throws ImportFailure, IOException {
        ContentResolver resolver = context.getContentResolver();
        AndroidFolderImportInventory result = new AndroidFolderImportInventory(context);
        Set<String> rootNames = new HashSet<>();
        try {
            result.beginScan();
            for (Uri treeUri : treeUris) {
                checkCancelled();
                String rootId;
                try {
                    rootId = DocumentsContract.getTreeDocumentId(treeUri);
                } catch (IllegalArgumentException error) {
                    throw new ImportFailure("Ein ausgewählter Ordner ist ungültig.");
                }
                String rootName = validateSegment(queryDisplayName(
                        DocumentsContract.buildDocumentUriUsingTree(treeUri, rootId), "Ordner"));
                String sourceIdentity = stableSourceIdentity(context, treeUri);
                String importRootName = FolderImportRootNames.reserve(rootName, sourceIdentity, rootNames);
                String treeKey = sourceIdentity;
                if (!result.markVisited(treeKey, rootId)) {
                    throw new ImportFailure("Der Ordneranbieter lieferte eine zyklische Verzeichnisstruktur.");
                }
                result.enqueueDirectory(treeUri, rootId, importRootName, sourceIdentity, treeKey, 0);
            }
            AndroidFolderImportInventory.Directory directory;
            while ((directory = result.nextDirectory()) != null) {
                collectDirectory(resolver, directory, result);
            }
            result.finishScan();
            return result;
        } catch (IOException | RuntimeException error) {
            result.close();
            throw error;
        }
    }

    private void collectDirectory(ContentResolver resolver,
            AndroidFolderImportInventory.Directory directory, AndroidFolderImportInventory result)
            throws ImportFailure, IOException {
        checkCancelled();
        if (directory.depth > MAX_DEPTH) throw new ImportFailure("Der Ordner ist zu tief verschachtelt.");
        Uri treeUri = Uri.parse(directory.treeUri);
        Uri childrenUri = DocumentsContract.buildChildDocumentsUriUsingTree(treeUri, directory.documentId);
        CancellationSignal querySignal = new CancellationSignal();
        activeQuery = querySignal;
        if (cancelled) querySignal.cancel();
        try (Cursor cursor = queryChildren(resolver, childrenUri, querySignal)) {
            if (cursor == null) throw new ImportFailure("Android konnte den Ordnerinhalt nicht lesen.");
            int idColumn = cursor.getColumnIndexOrThrow(DocumentsContract.Document.COLUMN_DOCUMENT_ID);
            int nameColumn = cursor.getColumnIndexOrThrow(DocumentsContract.Document.COLUMN_DISPLAY_NAME);
            int mimeColumn = cursor.getColumnIndexOrThrow(DocumentsContract.Document.COLUMN_MIME_TYPE);
            int sizeColumn = cursor.getColumnIndexOrThrow(DocumentsContract.Document.COLUMN_SIZE);
            int modifiedColumn = cursor.getColumnIndex(DocumentsContract.Document.COLUMN_LAST_MODIFIED);
            while (cursor.moveToNext()) {
                checkCancelled();
                String childId = cursor.getString(idColumn);
                String name = validateSegment(cursor.getString(nameColumn));
                String mime = cursor.getString(mimeColumn);
                long size = cursor.isNull(sizeColumn) ? -1 : cursor.getLong(sizeColumn);
                if (childId == null || childId.isEmpty()) {
                    throw new ImportFailure("Android hat einen ungültigen Dateieintrag geliefert.");
                }
                String path = directory.relativePath + "/" + name;
                if (path.getBytes(StandardCharsets.UTF_8).length > MAX_PATH_BYTES) {
                    throw new ImportFailure("Ein relativer Ordnerpfad ist zu lang.");
                }
                if (DocumentsContract.Document.MIME_TYPE_DIR.equals(mime)) {
                    if (!result.markVisited(directory.treeKey, childId)) {
                        throw new ImportFailure("Der Ordneranbieter lieferte eine zyklische Verzeichnisstruktur.");
                    }
                    result.enqueueDirectory(treeUri, childId, path, directory.sourceIdentity,
                            directory.treeKey, directory.depth + 1);
                    continue;
                }
                if (size < 0) {
                    throw new ImportFailure("Android kann die Größe einer Datei nicht bestimmen. Bitte einen anderen Ordneranbieter verwenden.");
                }
                Uri fileUri = DocumentsContract.buildDocumentUriUsingTree(treeUri, childId);
                Long modifiedMs = modifiedColumn >= 0
                        && cursor.getType(modifiedColumn) == Cursor.FIELD_TYPE_INTEGER
                        ? FolderImportModifiedTimes.normalize(cursor.getLong(modifiedColumn)) : null;
                result.addEntry(new AndroidFolderImportInventory.Entry(
                        fileUri, path, size, directory.sourceIdentity, modifiedMs));
            }
        } catch (IllegalArgumentException error) {
            throw new ImportFailure("Android konnte den Ordnerinhalt nicht lesen.");
        } finally {
            activeQuery = null;
        }
    }

    private static Cursor queryChildren(ContentResolver resolver, Uri childrenUri,
            CancellationSignal signal) {
        String[] required = {DocumentsContract.Document.COLUMN_DOCUMENT_ID,
                DocumentsContract.Document.COLUMN_DISPLAY_NAME,
                DocumentsContract.Document.COLUMN_MIME_TYPE, DocumentsContract.Document.COLUMN_SIZE};
        String[] withModified = java.util.Arrays.copyOf(required, required.length + 1);
        withModified[required.length] = DocumentsContract.Document.COLUMN_LAST_MODIFIED;
        try {
            return resolver.query(childrenUri, withModified, null, null, null, signal);
        } catch (IllegalArgumentException unsupportedProjection) {
            // An older or nonconforming provider may reject the optional timestamp column.
            Log.w("AndroidFolderImport", "Retrying SAF query without optional modification time.");
            return resolver.query(childrenUri, required, null, null, null, signal);
        }
    }

    private static String stableSourceIdentity(Context context, Uri treeUri) throws ImportFailure {
        try {
            MessageDigest sha256 = MessageDigest.getInstance("SHA-256");
            sha256.update(AndroidFolderImportGrantStore.sourceIdentitySalt(context));
            sha256.update((byte) 0);
            byte[] digest = sha256.digest(treeUri.toString().getBytes(StandardCharsets.UTF_8));
            char[] hex = "0123456789abcdef".toCharArray();
            StringBuilder result = new StringBuilder(digest.length * 2);
            for (byte item : digest) {
                int value = item & 0xff;
                result.append(hex[value >>> 4]).append(hex[value & 0x0f]);
            }
            return result.toString();
        } catch (NoSuchAlgorithmException error) {
            throw new ImportFailure("Die Herkunft des Android-Ordners konnte nicht sicher bestimmt werden.");
        }
    }

    private boolean hasPersistedReadGrant(Uri uri) {
        for (android.content.UriPermission permission
                : context.getContentResolver().getPersistedUriPermissions()) {
            if (uri.equals(permission.getUri()) && permission.isReadPermission()) return true;
        }
        return false;
    }

    private String queryDisplayName(Uri documentUri, String fallback) throws ImportFailure {
        CancellationSignal querySignal = new CancellationSignal();
        activeQuery = querySignal;
        if (cancelled) querySignal.cancel();
        try (Cursor cursor = context.getContentResolver().query(documentUri,
                new String[]{DocumentsContract.Document.COLUMN_DISPLAY_NAME}, null, null, null, querySignal)) {
            if (cursor != null && cursor.moveToFirst()) {
                String value = cursor.getString(0);
                if (value != null && !value.trim().isEmpty()) return value;
            }
            return fallback;
        } catch (RuntimeException error) {
            throw new ImportFailure("Android konnte den ausgewählten Ordner nicht lesen.");
        } finally {
            activeQuery = null;
        }
    }

    private static String validateSegment(String source) throws ImportFailure {
        String value = FolderImportPortableName.normalize(source);
        if (value == null) {
            throw new ImportFailure("Ein Datei- oder Ordnername ist ungültig oder nicht portabel.");
        }
        return value;
    }

    private void upload(String boundary, List<AndroidFolderImportInventory.Entry> files, List<byte[]> headers,
            byte[] folderField, byte[] manifestField, byte[] sourceIdsField,
            byte[] modifiedField, byte[] closing, long bodyLength)
            throws IOException, ImportFailure {
        checkCancelled();
        requestBodySent = false;
        String cookie = CookieManager.getInstance().getCookie(LOCAL_URL);
        if (cookie == null || cookie.trim().isEmpty()) {
            throw new ImportFailure("Sitzung abgelaufen. Bitte die Dokumentseite neu laden.");
        }
        HttpURLConnection request = (HttpURLConnection) new URL(UPLOAD_URL).openConnection();
        connection = request;
        request.setRequestMethod("POST");
        request.setConnectTimeout(15000);
        request.setReadTimeout(60000);
        request.setInstanceFollowRedirects(false);
        request.setDoOutput(true);
        request.setRequestProperty("Cookie", cookie);
        request.setRequestProperty("X-CSRF-Token", csrfToken);
        request.setRequestProperty("Content-Type", "multipart/form-data; boundary=" + boundary);
        request.setFixedLengthStreamingMode(bodyLength);
        long uploaded = 0;
        try (OutputStream output = new BufferedOutputStream(request.getOutputStream())) {
            output.write(folderField);
            output.write(manifestField);
            output.write(sourceIdsField);
            output.write(modifiedField);
            byte[] buffer = new byte[BUFFER_SIZE];
            for (int index = 0; index < files.size(); index++) {
                checkCancelled();
                AndroidFolderImportInventory.Entry entry = files.get(index);
                output.write(headers.get(index));
                long fileBytes = 0;
                InputStream opened = context.getContentResolver().openInputStream(entry.uri);
                if (opened == null) throw new ImportFailure("Eine Datei konnte nicht geöffnet werden.");
                activeInput = opened;
                try (InputStream input = new BufferedInputStream(opened)) {
                    checkCancelled();
                    int count;
                    while ((count = input.read(buffer)) != -1) {
                        checkCancelled();
                        fileBytes += count;
                        if (fileBytes > entry.size) {
                            throw new ImportFailure("Eine Datei wurde während des Imports verändert.");
                        }
                        output.write(buffer, 0, count);
                        uploaded += count;
                        if ((uploaded & 0x3ffff) < count) {
                            notifyListener("uploading", index, files.size(),
                                    "Datei " + (index + 1) + " von " + files.size() + " wird übertragen …");
                        }
                    }
                } finally {
                    activeInput = null;
                }
                if (fileBytes != entry.size) {
                    throw new ImportFailure("Eine Datei wurde während des Imports verändert.");
                }
                output.write(ascii("\r\n"));
                notifyListener("uploading", index + 1, files.size(),
                        (index + 1) + " von " + files.size() + " Dateien übertragen.");
            }
            synchronized (this) {
                if (cancelled) throw new ImportFailure("Ordnerimport abgebrochen.");
                requestBodySent = true;
            }
            output.write(closing);
            output.flush();
        } catch (IOException error) {
            if (cancelled) throw new ImportFailure("Ordnerimport abgebrochen.");
            throw error;
        }
        notifyListener("finishing", files.size(), files.size(),
                "Dateien übertragen; der Server schließt den Import ab …");
        checkCancelled();
        int responseCode = request.getResponseCode();
        updateCookies(request);
        String location = request.getHeaderField("Location");
        if (isLoginRedirect(location)) {
            throw new ImportFailure("Sitzung abgelaufen. Bitte erneut anmelden.");
        }
        if ((responseCode == HttpURLConnection.HTTP_MOVED_TEMP
                || responseCode == HttpURLConnection.HTTP_SEE_OTHER)
                && isDocumentsRedirect(location)) return;
        if (responseCode == 409) {
            requestBodySent = false;
            if (!serverAllowsRetry(request)) {
                throw new ImportFailure(
                        "Ein Dateipfad ist bereits mit anderem Inhalt belegt. Der Import wurde ohne Überschreiben beendet.");
            }
            throw new RetryableImportFailure(
                    "Ein Teilpaket wurde teilweise gespeichert. Import kann sicher fortgesetzt werden.");
        }
        if (responseCode == 413) {
            throw new ImportFailure("Der Upload ist größer als das konfigurierte Limit.");
        }
        if (responseCode == 401) {
            throw new ImportFailure("Sitzung abgelaufen. Bitte erneut anmelden.");
        }
        if (responseCode == 403) {
            throw new ImportFailure("Sitzung oder Sicherheitsprüfung abgelaufen. Bitte die Seite neu laden.");
        }
        if (responseCode == 408 || responseCode == 429 || responseCode >= 500) {
            requestBodySent = false;
            throw new RetryableImportFailure(
                    "Der Server ist vorübergehend nicht verfügbar. Import kann sicher fortgesetzt werden.");
        }
        if (responseCode < 200 || responseCode >= 300) {
            throw new ImportFailure("Der Server hat den Ordnerimport abgelehnt (HTTP " + responseCode + ").");
        }
    }

    private static byte[] fileHeader(String boundary, String filename) {
        return ascii("--" + boundary + "\r\nContent-Disposition: form-data; name=\"files\"; filename*=UTF-8''"
                + encodeFilename(filename) + "\r\nContent-Type: application/octet-stream\r\n\r\n");
    }

    private static byte[] formField(String boundary, String name, String value) {
        return ("--" + boundary + "\r\nContent-Disposition: form-data; name=\"" + name
                + "\"\r\nContent-Type: text/plain; charset=UTF-8\r\n\r\n" + value + "\r\n")
                .getBytes(StandardCharsets.UTF_8);
    }

    private static String encodeFilename(String value) {
        byte[] bytes = value.getBytes(StandardCharsets.UTF_8);
        StringBuilder result = new StringBuilder(bytes.length * 3);
        final char[] hex = "0123456789ABCDEF".toCharArray();
        for (byte item : bytes) {
            int valueByte = item & 0xff;
            if ((valueByte >= 'a' && valueByte <= 'z') || (valueByte >= 'A' && valueByte <= 'Z')
                    || (valueByte >= '0' && valueByte <= '9') || "!#$&+-.^_`|~".indexOf(valueByte) >= 0) {
                result.append((char) valueByte);
            } else {
                result.append('%').append(hex[valueByte >>> 4]).append(hex[valueByte & 15]);
            }
        }
        return result.toString();
    }

    private static byte[] ascii(String value) {
        return value.getBytes(StandardCharsets.US_ASCII);
    }

    private static void updateCookies(HttpURLConnection request) {
        List<String> cookies = null;
        for (java.util.Map.Entry<String, List<String>> header : request.getHeaderFields().entrySet()) {
            if (header.getKey() != null && "Set-Cookie".equalsIgnoreCase(header.getKey())) {
                cookies = header.getValue();
                break;
            }
        }
        if (cookies == null) return;
        CookieManager manager = CookieManager.getInstance();
        for (String cookie : cookies) manager.setCookie(LOCAL_URL, cookie);
        manager.flush();
    }

    private static boolean serverAllowsRetry(HttpURLConnection request) throws IOException {
        InputStream error = request.getErrorStream();
        if (error == null) return true;
        try (InputStream input = error) {
            byte[] buffer = new byte[4096];
            int count = input.read(buffer);
            if (count <= 0) return true;
            return new JSONObject(new String(buffer, 0, count, StandardCharsets.UTF_8))
                    .optBoolean("retryable", true);
        } catch (org.json.JSONException errorJson) {
            Log.w("AndroidFolderImport", "Folder-import error response was not valid JSON.");
            return true;
        }
    }

    private static boolean isLoginRedirect(String location) {
        if (location == null) return false;
        Uri uri = Uri.parse(location);
        return uri.getPath() != null && uri.getPath().startsWith("/auth/");
    }

    private static boolean isDocumentsRedirect(String location) {
        if (location == null) return false;
        Uri uri = Uri.parse(location);
        if (uri.getScheme() != null && (!"http".equalsIgnoreCase(uri.getScheme())
                || !"127.0.0.1".equals(uri.getHost()) || uri.getPort() != 8765)) return false;
        String path = uri.getPath();
        return "/documents".equals(path) || "/documents/".equals(path);
    }

    private void checkCancelled() throws ImportFailure {
        if (cancelled) throw new ImportFailure("Ordnerimport abgebrochen.");
    }

    private void notifyListener(String state, int completed, int total, String message) {
        currentState = state == null ? "error" : state;
        currentMessage = message == null ? "" : message;
        if (listener != null) listener.onUpdate(state, completed, total, message);
    }

    private boolean preserveForActivityRestart() {
        if (!preservingForActivityDestroy) return false;
        requestBodySent = false;
        confirmed = false;
        retryPending = true;
        notifyListener("retry", completedFiles,
                preparedUpload == null ? 0 : preparedUpload.files.size(),
                "Import nach App-Neustart sicher fortsetzbar.");
        return true;
    }

    private void closePreparedInventory() {
        PreparedUpload batch = preparedUpload;
        if (batch != null && batch.files instanceof AndroidFolderImportInventory) {
            ((AndroidFolderImportInventory) batch.files).close();
        }
    }

    private static final class PreparedUpload {
        final String boundary;
        final List<AndroidFolderImportInventory.Entry> files;
        final List<byte[]> fileHeaders;
        final byte[] folderField;
        final byte[] manifestField;
        final byte[] sourceIdsField;
        final byte[] modifiedField;
        final byte[] closing;
        final long bodyLength;
        final long totalBytes;
        final String previewMessage;

        PreparedUpload(String boundary, List<AndroidFolderImportInventory.Entry> files,
                List<byte[]> fileHeaders,
                byte[] folderField, byte[] manifestField, byte[] sourceIdsField, byte[] modifiedField, byte[] closing,
                long bodyLength, long totalBytes, String previewMessage) {
            this.boundary = boundary;
            this.files = files;
            this.fileHeaders = fileHeaders;
            this.folderField = folderField;
            this.manifestField = manifestField;
            this.sourceIdsField = sourceIdsField;
            this.modifiedField = modifiedField;
            this.closing = closing;
            this.bodyLength = bodyLength;
            this.totalBytes = totalBytes;
            this.previewMessage = previewMessage;
        }
    }

    static final class ImportFailure extends IOException {
        ImportFailure(String message) {
            super(message);
        }
    }

    private static final class RetryableImportFailure extends IOException {
        RetryableImportFailure(String message) {
            super(message);
        }
    }
}
