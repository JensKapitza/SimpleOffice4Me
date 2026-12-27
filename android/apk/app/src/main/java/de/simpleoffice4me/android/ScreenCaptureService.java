package de.simpleoffice4me.android;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.graphics.Bitmap;
import android.graphics.PixelFormat;
import android.hardware.display.DisplayManager;
import android.hardware.display.VirtualDisplay;
import android.media.Image;
import android.media.ImageReader;
import android.media.projection.MediaProjection;
import android.media.projection.MediaProjectionManager;
import android.os.Build;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.IBinder;
import android.util.Base64;
import android.util.DisplayMetrics;
import android.view.WindowManager;

import java.io.ByteArrayOutputStream;
import java.nio.ByteBuffer;
import java.util.concurrent.atomic.AtomicBoolean;

/** User-approved MediaProjection capture exposed as bounded JPEG frames to the local WebView. */
public final class ScreenCaptureService extends Service {
    interface Listener {
        void onScreenEvent(String state, int width, int height, String data, String message,
                           java.util.function.BooleanSupplier stillCurrent);
    }

    private static final String ACTION_START = "de.simpleoffice4me.screen.START";
    private static final String ACTION_STOP = "de.simpleoffice4me.screen.STOP";
    private static final String EXTRA_RESULT_CODE = "result-code";
    private static final String EXTRA_RESULT_DATA = "result-data";
    private static final String EXTRA_SCREEN_GENERATION = "screen-generation";
    private static final String CHANNEL_ID = "screen-share";
    private static final int NOTIFICATION_ID = 4102;
    private static final AtomicBoolean RUNNING = new AtomicBoolean(false);
    private static final AndroidScreenCaptureOwnerGate<Listener> OWNER =
            new AndroidScreenCaptureOwnerGate<>(AndroidBroadcastOwnerGate.PROCESS::currentScreenGeneration);
    private static volatile boolean cleanupFailed;
    private static volatile ScreenCaptureService activeService;
    private static volatile Object lastProcessEpoch;

    private HandlerThread captureThread;
    private Handler captureHandler;
    private MediaProjection projection;
    private VirtualDisplay virtualDisplay;
    private ImageReader imageReader;
    private long lastFrameAt;
    private int captureWidth;
    private int captureHeight;
    private volatile Object captureEpoch;
    private volatile String captureGeneration = "";
    private volatile Object stoppingEpoch;
    private final java.util.concurrent.atomic.AtomicReference<Object> queuedRetirement =
            new java.util.concurrent.atomic.AtomicReference<>();
    private int latestStartId;
    private volatile int ignoredStartId;

    static void attachListener(String generation, Object attachment, Listener value) {
        OWNER.attach(generation, attachment, value);
    }
    static void detachListener(Object attachment) { OWNER.detach(attachment); }
    static boolean listenerAttached(String generation, Object attachment) {
        return OWNER.attached(generation, attachment);
    }
    static boolean isRunning() { return RUNNING.get(); }
    static boolean captureQuiescent() { return !isRunning() && !cleanupFailed; }

    /** Deliberate session replacement: signal only the matching old capture, off main. */
    static boolean retireGeneration(String generation) {
        ScreenCaptureService service = activeService;
        if (service == null) return captureQuiescent();
        return service.requestRetirement(generation);
    }

    private boolean requestRetirement(String generation) {
        Object epoch = captureEpoch;
        if (epoch == null || generation == null || !generation.equals(captureGeneration)) return false;
        stoppingEpoch = epoch;
        if (!queuedRetirement.compareAndSet(null, epoch)) return queuedRetirement.get() == epoch;
        Runnable cleanup = () -> {
            try { stopCaptureAndSelf(epoch); }
            finally { queuedRetirement.compareAndSet(epoch, null); }
        };
        Handler handler = captureHandler;
        try {
            if (handler != null && handler.post(cleanup)) return true;
        } catch (RuntimeException unavailable) { /* use the isolated cleanup worker below */ }
        try {
            new Thread(cleanup, "SimpleOfficeScreenRetirement").start();
            return true;
        } catch (RuntimeException unavailable) {
            queuedRetirement.compareAndSet(epoch, null);
            // RUNNING stays true; the launcher cannot claim cleanup.
            return false;
        }
    }

    static Intent startIntent(Context context, int resultCode, Intent resultData, String generation) {
        return new Intent(context, ScreenCaptureService.class).setAction(ACTION_START)
                .putExtra(EXTRA_RESULT_CODE, resultCode).putExtra(EXTRA_RESULT_DATA, resultData)
                .putExtra(EXTRA_SCREEN_GENERATION, generation);
    }

    static Intent stopIntent(Context context) {
        // Explicit system notification action, not an authenticated view.
        return new Intent(context, ScreenCaptureService.class).setAction(ACTION_STOP);
    }

    static Intent stopIntent(Context context, String generation) {
        return stopIntent(context).putExtra(EXTRA_SCREEN_GENERATION, generation);
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        // Reject a queued old permission result without waiting for a
        // potentially slow capture cleanup on its worker.
        if (intent != null && ACTION_START.equals(intent.getAction())
                && OWNER.listenerFor(intent.getStringExtra(EXTRA_SCREEN_GENERATION)) == null) {
            ignoredStartId = startId;
            if (!RUNNING.get()) stopSelf(startId);
            return START_NOT_STICKY;
        }
        if (intent != null && ACTION_STOP.equals(intent.getAction())
                && stoppingEpoch != null && stoppingEpoch == captureEpoch && RUNNING.get()) {
            ignoredStartId = startId;
            String generation = intent.getStringExtra(EXTRA_SCREEN_GENERATION);
            if (generation == null || generation.equals(captureGeneration)) requestRetirement(captureGeneration);
            return START_NOT_STICKY;
        }
        return startOrStop(intent, startId);
    }

    private synchronized int startOrStop(Intent intent, int startId) {
        latestStartId = startId;
        if (intent == null) return START_NOT_STICKY;
        String generation = intent.getStringExtra(EXTRA_SCREEN_GENERATION);
        if (ACTION_STOP.equals(intent.getAction())) {
            if (generation == null || generation.equals(captureGeneration)) {
                if (captureEpoch != null) stopCaptureAndSelf(captureEpoch);
                else stopSelfResult(latestStartId);
            }
            return START_NOT_STICKY;
        }
        if (!ACTION_START.equals(intent.getAction()) || RUNNING.get()) return START_NOT_STICKY;
        if (!captureQuiescent() || OWNER.listenerFor(generation) == null) {
            stopSelf(startId);
            return START_NOT_STICKY;
        }
        createNotificationChannel();
        startForeground(NOTIFICATION_ID, notification());
        Intent data = intent.getParcelableExtra(EXTRA_RESULT_DATA);
        MediaProjectionManager manager = getSystemService(MediaProjectionManager.class);
        Object epoch = new Object();
        captureEpoch = epoch;
        lastProcessEpoch = epoch;
        captureGeneration = generation;
        stoppingEpoch = null;
        activeService = this;
        RUNNING.set(true); // Remains true until projection/display cleanup is confirmed.
        if (manager == null || data == null) {
            emit(generation, epoch, "error", "MediaProjection ist nicht verfügbar.");
            stopCaptureAndSelf(epoch);
            return START_NOT_STICKY;
        }
        try {
            projection = manager.getMediaProjection(intent.getIntExtra(EXTRA_RESULT_CODE, 0), data);
            if (projection == null) throw new IllegalStateException("Keine MediaProjection erhalten");
            startCapture(epoch, generation);
        } catch (RuntimeException error) {
            emit(generation, epoch, "error", "Bildschirmaufnahme konnte nicht gestartet werden.");
            stopCaptureAndSelf(epoch);
        }
        return START_NOT_STICKY;
    }

    private void startCapture(Object epoch, String generation) {
        DisplayMetrics metrics = new DisplayMetrics();
        WindowManager windowManager = getSystemService(WindowManager.class);
        if (windowManager == null) throw new IllegalStateException("WindowManager fehlt");
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            android.graphics.Rect bounds = windowManager.getCurrentWindowMetrics().getBounds();
            metrics.widthPixels = bounds.width(); metrics.heightPixels = bounds.height();
            metrics.densityDpi = getResources().getDisplayMetrics().densityDpi;
        } else {
            windowManager.getDefaultDisplay().getRealMetrics(metrics);
        }
        double scale = Math.min(1.0, 1280.0 / Math.max(metrics.widthPixels, metrics.heightPixels));
        captureWidth = Math.max(2, ((int) (metrics.widthPixels * scale)) & ~1);
        captureHeight = Math.max(2, ((int) (metrics.heightPixels * scale)) & ~1);
        captureThread = new HandlerThread("SimpleOfficeScreenCapture"); captureThread.start();
        captureHandler = new Handler(captureThread.getLooper());
        imageReader = ImageReader.newInstance(captureWidth, captureHeight, PixelFormat.RGBA_8888, 2);
        int width = captureWidth, height = captureHeight;
        imageReader.setOnImageAvailableListener(
                reader -> onImageAvailable(reader, epoch, generation, width, height), captureHandler);
        projection.registerCallback(new MediaProjection.Callback() {
            @Override public void onStop() { stopCaptureAndSelf(epoch); }
        }, captureHandler);
        virtualDisplay = projection.createVirtualDisplay("SimpleOffice Screen Share", captureWidth, captureHeight,
                metrics.densityDpi, DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR,
                imageReader.getSurface(), null, captureHandler);
        Listener current = OWNER.listenerFor(generation);
        if (current != null) current.onScreenEvent("active", captureWidth, captureHeight, "", "",
                () -> captureEpoch == epoch && stoppingEpoch != epoch && lastProcessEpoch == epoch);
        scheduleOwnerCheck(epoch, generation);
    }

    private void scheduleOwnerCheck(Object epoch, String generation) {
        Handler handler = captureHandler;
        if (handler == null || captureEpoch != epoch) return;
        if (!handler.postDelayed(() -> {
            if (captureEpoch != epoch) return;
            if (!OWNER.valid(generation) || stoppingEpoch == epoch) {
                stopCaptureAndSelf(epoch);
                if (captureEpoch == epoch) scheduleOwnerCheck(epoch, generation);
            } else {
                scheduleOwnerCheck(epoch, generation);
            }
        }, 250)) stopCaptureAndSelf(epoch);
    }

    private void onImageAvailable(ImageReader reader, Object epoch, String generation, int width, int height) {
        if (captureEpoch != epoch || stoppingEpoch == epoch || !OWNER.valid(generation)) return;
        try (Image image = reader.acquireLatestImage()) {
            long now = System.currentTimeMillis();
            if (image == null || now - lastFrameAt < 80) return;
            lastFrameAt = now;
            Image.Plane plane = image.getPlanes()[0];
            int pixelStride = plane.getPixelStride();
            int rowStride = plane.getRowStride();
            int rowPadding = rowStride - pixelStride * width;
            Bitmap padded = Bitmap.createBitmap(width + rowPadding / pixelStride, height, Bitmap.Config.ARGB_8888);
            ByteBuffer buffer = plane.getBuffer(); padded.copyPixelsFromBuffer(buffer);
            Bitmap frame = Bitmap.createBitmap(padded, 0, 0, width, height); padded.recycle();
            ByteArrayOutputStream bytes = new ByteArrayOutputStream(); frame.compress(Bitmap.CompressFormat.JPEG, 70, bytes); frame.recycle();
            Listener current = captureEpoch == epoch && stoppingEpoch != epoch ? OWNER.listenerFor(generation) : null;
            if (current != null) current.onScreenEvent("frame", width, height,
                    Base64.encodeToString(bytes.toByteArray(), Base64.NO_WRAP), "",
                    () -> captureEpoch == epoch && stoppingEpoch != epoch && lastProcessEpoch == epoch);
        } catch (RuntimeException ignored) {
            if (captureEpoch == epoch && stoppingEpoch != epoch) emit(generation, epoch, "error", "Ein Bildschirmbild konnte nicht verarbeitet werden.");
        }
    }

    private synchronized void stopCaptureAndSelf(Object epoch) {
        // The latest observed start ID protects a newer queued start command.
        if (stopCapture(epoch)) stopSelfResult(Math.max(latestStartId, ignoredStartId));
    }

    private synchronized boolean stopCapture(Object epoch) {
        if (epoch == null || captureEpoch != epoch) return false;
        String generation = captureGeneration;
        stoppingEpoch = epoch; // immediately blocks only these frames, even if cleanup must be retried
        boolean clean = true;
        try {
            if (virtualDisplay != null) virtualDisplay.release();
            virtualDisplay = null;
        } catch (RuntimeException error) { clean = false; }
        try {
            if (imageReader != null) imageReader.close();
            imageReader = null;
        } catch (RuntimeException error) { clean = false; }
        try {
            if (projection != null) projection.stop();
            projection = null;
        } catch (RuntimeException error) { clean = false; }
        // Keep the notification and worker available for an explicit retry
        // while any capture resource could still be active.
        if (clean) {
            try {
                if (captureThread != null && captureThread.isAlive() && !captureThread.quitSafely()) clean = false;
                if (clean) { captureThread = null; captureHandler = null; }
            } catch (RuntimeException error) { clean = false; }
        }
        if (clean) {
            try {
                stopForeground(STOP_FOREGROUND_REMOVE);
            } catch (RuntimeException error) { clean = false; }
        }
        if (!clean) {
            cleanupFailed = true;
            emit(generation, epoch, "error", "Bildschirmfreigabe konnte nicht vollständig beendet werden.");
            return false;
        }
        captureEpoch = null;
        captureGeneration = "";
        queuedRetirement.compareAndSet(epoch, null);
        if (activeService == this) activeService = null;
        cleanupFailed = false;
        RUNNING.set(false);
        emit(generation, epoch, "stopped", "");
        return true;
    }

    private void emit(String generation, Object epoch, String state, String message) {
        Listener current = OWNER.listenerFor(generation);
        if (current != null) current.onScreenEvent(state, captureWidth, captureHeight, "", message,
                () -> lastProcessEpoch == epoch);
    }

    private void createNotificationChannel() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return;
        NotificationChannel channel = new NotificationChannel(CHANNEL_ID, "Bildschirmfreigabe", NotificationManager.IMPORTANCE_LOW);
        channel.setDescription("Zeigt eine aktive SimpleOffice-Bildschirmfreigabe an");
        getSystemService(NotificationManager.class).createNotificationChannel(channel);
    }

    private Notification notification() {
        Intent stop = stopIntent(this);
        PendingIntent stopAction = PendingIntent.getService(this, 0, stop, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        Notification.Builder builder = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
                ? new Notification.Builder(this, CHANNEL_ID) : new Notification.Builder(this);
        return builder.setSmallIcon(android.R.drawable.ic_menu_view).setContentTitle("Bildschirmfreigabe aktiv")
                .setContentText("SimpleOffice überträgt den Bildschirm").setOngoing(true)
                .addAction(new Notification.Action.Builder(android.R.drawable.ic_menu_close_clear_cancel, "Beenden", stopAction).build()).build();
    }

    @Override public void onDestroy() { stopCapture(captureEpoch); super.onDestroy(); }
    @Override public IBinder onBind(Intent intent) { return null; }
}
