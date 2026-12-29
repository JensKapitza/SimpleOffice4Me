package de.simpleoffice4me.android;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.ContentResolver;
import android.content.Intent;
import android.net.Uri;
import android.os.Handler;
import android.os.Looper;
import android.util.Log;
import android.webkit.CookieManager;
import android.webkit.URLUtil;
import android.widget.Toast;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.Locale;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** Save authenticated local WebView downloads through Android's Storage Access Framework. */
final class AndroidDownloadHandler {
    // Activity results share MainActivity's request namespace.
    static final int SAVE_DOCUMENT_REQUEST = 708;
    private static final String DEBUG_TAG = "SO4MEDownload";
    private static final int BUFFER_SIZE = 64 * 1024;

    private final Activity activity;
    private final ExecutorService executor = Executors.newSingleThreadExecutor();
    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private PendingDownload pending;
    private final AndroidAcousticStaging acousticStaging;
    private volatile boolean closed;

    AndroidDownloadHandler(Activity activity) {
        this.activity = activity;
        this.acousticStaging = new AndroidAcousticStaging(activity.getCacheDir());
    }

    boolean begin(String url, String userAgent, String contentDisposition, String mimeType) {
        if (!isTrustedLocalUrl(url)) {
            if (isAllowedExternalUrl(url)) return false;
            Toast.makeText(activity, "Download mit nicht unterstütztem Link-Schema wurde blockiert.", Toast.LENGTH_LONG).show();
            return true;
        }
        if (pending != null) {
            debugStage("busy");
            Toast.makeText(activity, "Bitte den laufenden Download zuerst abschließen.", Toast.LENGTH_SHORT).show();
            return true;
        }
        String mime = safeMimeType(mimeType);
        String filename = URLUtil.guessFileName(url, contentDisposition, mime);
        return beginSave(new PendingDownload(url, userAgent, mime, null), filename);
    }

    void beginAcousticMedia(String mime, String encoded) {
        if (mime == null || encoded == null || encoded.length() > 21848) return;
        String name = switch (mime) {
            case "image/jpeg" -> "foto.jpg";
            case "image/png" -> "bild.png";
            case "image/webp" -> "bild.webp";
            case "audio/mpeg" -> "audio.mp3";
            case "audio/ogg" -> "audio.ogg";
            default -> "";
        };
        if (name.isEmpty()) return;
        byte[] bytes;
        try {
            bytes = android.util.Base64.decode(encoded, android.util.Base64.NO_WRAP);
        } catch (IllegalArgumentException error) {
            return;
        }
        if (bytes.length == 0 || bytes.length > 16 * 1024) return;
        if (pending != null) {
            Toast.makeText(activity, "Bitte den laufenden Download zuerst abschließen.", Toast.LENGTH_SHORT).show();
            return;
        }
        beginSave(new PendingDownload(null, "", mime, bytes), name);
    }

    String beginAcousticStream(String mime, int size, String hash) {
        if (closed) return "";
        String id = acousticStaging.begin(mime, size, hash);
        if (!id.isEmpty() && (closed || !mainHandler.postDelayed(
                () -> acousticStaging.cancel(id), 15 * 60 * 1000L))) {
            acousticStaging.cancel(id);
            return "";
        }
        return id;
    }

    boolean appendAcousticStream(String id, int offset, String encoded) {
        if (closed || encoded == null || encoded.length() > 21848) {
            acousticStaging.cancel(id);
            return false;
        }
        try {
            return acousticStaging.append(id, offset,
                    android.util.Base64.decode(encoded, android.util.Base64.NO_WRAP));
        } catch (IllegalArgumentException error) {
            acousticStaging.cancel(id);
            return false;
        }
    }

    boolean completeAcousticStream(String id) {
        return !closed && acousticStaging.complete(id);
    }

    void presentAcousticStream(String id) {
        if (closed || pending != null) {
            acousticStaging.cancel(id);
            if (!closed) Toast.makeText(activity, "Bitte den laufenden Download zuerst abschließen.", Toast.LENGTH_SHORT).show();
            return;
        }
        AndroidAcousticStaging.Entry entry = acousticStaging.claim(id);
        if (entry != null) {
            beginSave(new PendingDownload(null, "", entry.mime, null, entry),
                    AndroidAcousticStaging.filename(entry.mime));
        }
    }

    void cancelAcousticStream(String id) {
        acousticStaging.cancel(id);
    }

    void cancelAcousticPage() {
        acousticStaging.cancelUnclaimed();
        if (pending != null && pending.localStream != null) {
            pending.cancelled = true;
            acousticStaging.release(pending.localStream.id);
        }
    }

    private void releaseStream(PendingDownload item) {
        if (item != null && item.localStream != null) acousticStaging.release(item.localStream.id);
    }

    private boolean beginSave(PendingDownload item, String filename) {
        pending = item;
        String mime = item.mimeType;
        Intent save = new Intent(Intent.ACTION_CREATE_DOCUMENT);
        save.addCategory(Intent.CATEGORY_OPENABLE);
        save.setType(mime);
        save.putExtra(Intent.EXTRA_TITLE, filename);
        try {
            activity.startActivityForResult(save, SAVE_DOCUMENT_REQUEST);
            debugStage("picker-opened");
        } catch (ActivityNotFoundException | SecurityException error) {
            releaseStream(item);
            pending = null;
            debugStage("picker-unavailable");
            Toast.makeText(activity, "Keine Android-Dateiverwaltung zum Speichern verfügbar.", Toast.LENGTH_LONG).show();
        }
        return true;
    }

    boolean onActivityResult(int requestCode, int resultCode, Intent data) {
        if (requestCode != SAVE_DOCUMENT_REQUEST) return false;
        PendingDownload download = pending;
        pending = null;
        if (download == null || download.cancelled || resultCode != Activity.RESULT_OK || data == null || data.getData() == null) {
            releaseStream(download);
            debugStage(resultCode == Activity.RESULT_CANCELED ? "picker-canceled" : "picker-result-incomplete");
            return true;
        }
        debugStage("picker-confirmed");
        Uri destination = data.getData();
        if (!"content".equalsIgnoreCase(destination.getScheme())) {
            releaseStream(download);
            Toast.makeText(activity, "Unsicheres Speicherziel wurde abgelehnt.", Toast.LENGTH_LONG).show();
            return true;
        }
        if (download.localStream != null) {
            executor.execute(() -> saveAcousticStream(download, destination));
            return true;
        }
        if (download.localBytes != null) {
            executor.execute(() -> saveAcousticMedia(download, destination));
            return true;
        }
        // Use the current session, not a cookie captured before the document picker.
        String cookie = CookieManager.getInstance().getCookie(download.url);
        executor.execute(() -> downloadTo(download, destination, cookie));
        return true;
    }

    private void saveAcousticStream(PendingDownload download, Uri destination) {
        try {
            try (OutputStream output = activity.getContentResolver().openOutputStream(destination, "wt")) {
                if (output == null) throw new IOException("destination is not writable");
                download.localStream.copyTo(output);
            }
            mainHandler.post(() -> showCompleted(destination, download.mimeType));
        } catch (IOException | SecurityException error) {
            mainHandler.post(() -> Toast.makeText(activity,
                    "Datei konnte nicht vollständig gespeichert werden. Bitte ggf. unvollständige Zieldatei entfernen.",
                    Toast.LENGTH_LONG).show());
        } finally {
            releaseStream(download);
        }
    }

    private void saveAcousticMedia(PendingDownload download, Uri destination) {
        try (OutputStream output = activity.getContentResolver().openOutputStream(destination, "w")) {
            if (output == null) throw new IOException("destination is not writable");
            output.write(download.localBytes);
            output.flush();
            mainHandler.post(() -> showCompleted(destination, download.mimeType));
        } catch (IOException | SecurityException error) {
            mainHandler.post(() -> Toast.makeText(
                    activity, "Datei konnte nicht gespeichert werden.", Toast.LENGTH_LONG).show());
        }
    }

    private static void debugStage(String phase) {
        if (BuildConfig.DEBUG) Log.i(DEBUG_TAG, phase);
    }

    void close() {
        closed = true;
        pending = null;
        executor.shutdownNow();
        acousticStaging.close();
        mainHandler.removeCallbacksAndMessages(null);
    }

    private void downloadTo(PendingDownload download, Uri destination, String cookie) {
        HttpURLConnection connection = null;
        try {
            URL parsed = new URL(download.url);
            if (!isTrustedLocalUrl(download.url)) throw new IOException("download origin changed");
            connection = (HttpURLConnection) parsed.openConnection();
            connection.setConnectTimeout(10_000);
            connection.setReadTimeout(30_000);
            connection.setInstanceFollowRedirects(false);
            connection.setUseCaches(false);
            connection.setRequestProperty("Accept", "*/*");
            connection.setRequestProperty("Connection", "close");
            if (!download.userAgent.isEmpty()) connection.setRequestProperty("User-Agent", download.userAgent);
            if (cookie != null && !cookie.isEmpty()) connection.setRequestProperty("Cookie", cookie);
            int status = connection.getResponseCode();
            if (status < 200 || status >= 300) throw new IOException("unexpected download status");
            ContentResolver resolver = activity.getContentResolver();
            try (InputStream input = connection.getInputStream();
                 OutputStream output = resolver.openOutputStream(destination, "w")) {
                if (output == null) throw new IOException("destination is not writable");
                byte[] buffer = new byte[BUFFER_SIZE];
                int read;
                while ((read = input.read(buffer)) != -1) {
                    if (Thread.currentThread().isInterrupted()) throw new IOException("download interrupted");
                    output.write(buffer, 0, read);
                }
                output.flush();
            }
            mainHandler.post(() -> showCompleted(destination, download.mimeType));
        } catch (IOException | SecurityException error) {
            try {
                activity.getContentResolver().delete(destination, null, null);
            } catch (Exception ignored) {
            }
            mainHandler.post(() -> Toast.makeText(
                    activity, "Datei konnte nicht gespeichert werden.", Toast.LENGTH_LONG).show());
        } finally {
            if (connection != null) connection.disconnect();
        }
    }

    private void showCompleted(Uri uri, String mimeType) {
        if (activity.isFinishing()) return;
        new AlertDialog.Builder(activity)
                .setTitle("Download abgeschlossen")
                .setMessage("Die Datei wurde über die Android-Dateiverwaltung gespeichert.")
                .setNegativeButton("Fertig", null)
                .setPositiveButton("Öffnen", (dialog, which) -> openDocument(uri, mimeType))
                .show();
    }

    private void openDocument(Uri uri, String mimeType) {
        Intent open = new Intent(Intent.ACTION_VIEW);
        open.setDataAndType(uri, mimeType);
        open.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
        try {
            activity.startActivity(Intent.createChooser(open, "Datei öffnen mit"));
        } catch (ActivityNotFoundException error) {
            Toast.makeText(activity, "Keine passende App zum Öffnen gefunden.", Toast.LENGTH_LONG).show();
        }
    }

    static boolean isTrustedLocalUrl(String value) {
        try {
            Uri uri = Uri.parse(value);
            String host = uri.getHost();
            return "http".equalsIgnoreCase(uri.getScheme())
                    && ("127.0.0.1".equals(host) || "localhost".equalsIgnoreCase(host))
                    && uri.getPort() == 8765;
        } catch (Exception error) {
            return false;
        }
    }

    static boolean isAllowedExternalUrl(String value) {
        try {
            String scheme = Uri.parse(value).getScheme();
            if (scheme == null) return false;
            String normalized = scheme.toLowerCase(Locale.ROOT);
            return "http".equals(normalized) || "https".equals(normalized);
        } catch (Exception error) {
            return false;
        }
    }

    private static String safeMimeType(String value) {
        String mime = value == null ? "" : value.trim().toLowerCase(Locale.ROOT);
        if (mime.matches("[a-z0-9!#$&^_.+-]+/[a-z0-9!#$&^_.+*+-]+")) return mime;
        return "application/octet-stream";
    }

    private static final class PendingDownload {
        final String url;
        final String userAgent;
        final String mimeType;

        final byte[] localBytes;
        final AndroidAcousticStaging.Entry localStream;
        boolean cancelled;

        PendingDownload(String url, String userAgent, String mimeType, byte[] localBytes) {
            this(url, userAgent, mimeType, localBytes, null);
        }

        PendingDownload(String url, String userAgent, String mimeType, byte[] localBytes,
                        AndroidAcousticStaging.Entry localStream) {
            this.url = url;
            this.userAgent = userAgent == null ? "" : userAgent;
            this.mimeType = mimeType;
            this.localBytes = localBytes;
            this.localStream = localStream;
        }
    }
}
