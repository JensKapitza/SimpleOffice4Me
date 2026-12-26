package de.simpleoffice4me.android;

import android.Manifest;
import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.ClipData;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.provider.MediaStore;
import android.webkit.ValueCallback;

import androidx.core.content.FileProvider;

import java.io.File;
import java.io.IOException;
import java.net.URI;
import java.net.URISyntaxException;
import java.util.function.Consumer;

/** One explicitly requested still image; the gallery remains a separate chooser. */
final class AndroidPhotoCapture {
    static final int CAPTURE_REQUEST = 728;
    static final int PERMISSION_REQUEST = 729;
    static final String DIRECTORY = "web-camera";
    private static final long MAX_BYTES = 25L * 1024 * 1024;
    private static final long CACHE_AGE_MS = 60 * 60 * 1000L;
    private static final int GRANTS = Intent.FLAG_GRANT_READ_URI_PERMISSION
            | Intent.FLAG_GRANT_WRITE_URI_PERMISSION;

    private final Activity activity;
    private final Consumer<String> status;
    private ValueCallback<Uri[]> callback;
    private boolean waitingForPermission;
    private boolean waitingForCamera;
    private Integer pendingResult;
    private File file;
    private Uri output;

    AndroidPhotoCapture(Activity activity, Consumer<String> status) {
        this.activity = activity;
        this.status = status;
    }

    static boolean requestedForCapturePage(String pageUrl, boolean capture, boolean single, String[] types) {
        if (!isPhotoCapturePage(pageUrl)) return false;
        return requested(capture, single, types);
    }

    static boolean isPhotoCapturePage(String pageUrl) {
        try {
            URI uri = new URI(pageUrl);
            return "http".equalsIgnoreCase(uri.getScheme())
                    && "127.0.0.1".equals(uri.getHost())
                    && uri.getPort() == 8765
                    && uri.getRawUserInfo() == null
                    && ("/inventory/capture".equals(uri.getRawPath())
                    || "/documents/images".equals(uri.getRawPath())
                    || "/documents/business/bookkeeping/finances/statements/scan-sample".equals(uri.getRawPath()));
        } catch (URISyntaxException | RuntimeException malformed) {
            return false;
        }
    }

    private static boolean requested(boolean capture, boolean single, String[] types) {
        if (!capture || !single || types == null || types.length == 0) return false;
        for (String type : types) {
            if (type == null || !type.matches("(?i)image/(?:\\*|jpeg|jpg|png|webp|heic|heif)")) return false;
        }
        return true;
    }

    void open(ValueCallback<Uri[]> next) {
        if (callback != null || waitingForCamera || waitingForPermission) {
            next.onReceiveValue(null);
            return;
        }
        callback = next;
        if (activity.checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
            launch();
            return;
        }
        try {
            waitingForPermission = true;
            activity.requestPermissions(new String[]{Manifest.permission.CAMERA}, PERMISSION_REQUEST);
        } catch (IllegalStateException | SecurityException unavailable) {
            waitingForPermission = false;
            fail("Die Kamerafreigabe ist nicht verfügbar.");
        }
    }

    void onPermissionResult(boolean trustedPage) {
        if (!waitingForPermission) return;
        waitingForPermission = false;
        if (!trustedPage || callback == null) { cancel(); return; }
        if (activity.checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
            fail("Kamerazugriff nicht erlaubt. Vorhandene Bilder kannst du weiterhin auswählen.");
        } else {
            launch();
        }
    }

    static Intent cameraIntent(Uri output) {
        Intent intent = new Intent(MediaStore.ACTION_IMAGE_CAPTURE);
        intent.putExtra(MediaStore.EXTRA_OUTPUT, output);
        intent.setClipData(ClipData.newRawUri("SimpleOffice photo", output));
        return intent.addFlags(GRANTS);
    }

    private void launch() {
        try {
            File directory = new File(activity.getCacheDir(), DIRECTORY);
            if (!directory.isDirectory() && !directory.mkdir()) throw new IOException("Cache unavailable");
            prune(directory);
            file = File.createTempFile("photo-", ".jpg", directory);
            output = FileProvider.getUriForFile(activity, activity.getPackageName() + ".web-camera", file);
            waitingForCamera = true;
            activity.startActivityForResult(cameraIntent(output), CAPTURE_REQUEST);
        } catch (IOException | ActivityNotFoundException | IllegalArgumentException | SecurityException unavailable) {
            waitingForCamera = false;
            fail("Die Kamera konnte nicht geöffnet werden. Vorhandene Bilder kannst du weiterhin auswählen.");
        }
    }

    void recordActivityResult(int result) {
        if (!waitingForCamera || pendingResult != null) return;
        pendingResult = result;
    }

    void deliverOnResume(boolean trustedPage) {
        if (pendingResult == null) return;
        int result = pendingResult;
        pendingResult = null;
        waitingForCamera = false;
        if (result != Activity.RESULT_OK || !trustedPage || callback == null) { cancel(); return; }
        long bytes = file == null ? 0 : file.length();
        if (bytes == 0 || bytes > MAX_BYTES) {
            fail("Die Kamera hat kein verwendbares Foto geliefert.");
            return;
        }
        // Ignore all URIs from external result intents; return only our exact output.
        ValueCallback<Uri[]> done = callback;
        Uri photo = output;
        callback = null;
        activity.revokeUriPermission(photo, GRANTS);
        output = null;
        file = null; // Still needed by the current web form; timed cache cleanup handles it.
        done.onReceiveValue(new Uri[]{photo});
    }

    void cancel() {
        ValueCallback<Uri[]> done = callback;
        callback = null;
        if (pendingResult != null) {
            pendingResult = null;
            waitingForCamera = false;
        }
        if (output != null) activity.revokeUriPermission(output, GRANTS);
        if (file != null) file.delete();
        output = null;
        file = null;
        if (done != null) done.onReceiveValue(null);
    }

    private void fail(String message) {
        cancel();
        status.accept(message);
    }

    private static void prune(File directory) {
        long cutoff = System.currentTimeMillis() - CACHE_AGE_MS;
        File[] photos = directory.listFiles();
        if (photos == null) return;
        for (File photo : photos) {
            if (photo.isFile() && photo.getName().startsWith("photo-") && photo.getName().endsWith(".jpg")
                    && photo.lastModified() < cutoff) photo.delete();
        }
    }
}
