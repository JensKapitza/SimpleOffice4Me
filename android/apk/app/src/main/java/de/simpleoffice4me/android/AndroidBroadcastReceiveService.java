package de.simpleoffice4me.android;

import android.app.Activity;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.SystemClock;
import java.net.InetAddress;
import java.util.Objects;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ScheduledThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import javax.net.ssl.SSLContext;

/** A deliberately armed receiver, visible and stoppable even while the screen is locked. */
public final class AndroidBroadcastReceiveService extends Service {
    private static final String CHANNEL = "live_audio_receiver";
    private static final String START = "live-audio-receiver.START";
    private static final String STOP = "live-audio-receiver.STOP";
    private static final String TICKET = "live-audio-receiver.ticket";
    private static final int NOTICE_ID = 4211;
    private static final int TICKET_MILLIS = 5000;
    private static final Handler MAIN = new Handler(Looper.getMainLooper());
    private static final java.util.concurrent.atomic.AtomicBoolean RUNNING = new java.util.concurrent.atomic.AtomicBoolean();

    static boolean activeLocally() { return RUNNING.get(); }
    private static final AndroidBroadcastStartGate<Setup> CONSENT = new AndroidBroadcastStartGate<>(
            SystemClock::elapsedRealtime, TICKET_MILLIS, Setup::close);

    // Stored in private process memory only. Neither WebView nor platform intents receive credentials.
    record Setup(SSLContext paired, InetAddress address, int port, AndroidBroadcastRecipientPolicy policy,
                 String verifiedLocalOwner, Set<String> reviewedSenderPins, AndroidBroadcastRuntimeLease lease) {
        Setup {
            Objects.requireNonNull(paired);
            Objects.requireNonNull(address);
            Objects.requireNonNull(policy);
            Objects.requireNonNull(verifiedLocalOwner);
            Objects.requireNonNull(lease);
            reviewedSenderPins = java.util.Collections.unmodifiableSet(new java.util.HashSet<>(reviewedSenderPins));
            if (reviewedSenderPins.isEmpty() || port < 1024 || port > 65_535 || !address.isSiteLocalAddress()) {
                throw new IllegalArgumentException("Invalid visible audio setup");
            }
        }

        void close() {
            lease.close();
            policy.close();
        }
    }

    /** Only the authorized native confirmation flow should call this, directly from its foreground click. */
    static boolean startConfirmed(Activity screen, Setup approved) {
        if (Looper.myLooper() != Looper.getMainLooper() || screen.isFinishing() || screen.isDestroyed()
                || !screen.hasWindowFocus() || RUNNING.get() || !canShowNotification(screen)) return false;
        String ticket = UUID.randomUUID().toString();
        if (!CONSENT.begin(ticket, approved)) return false;
        MAIN.postDelayed(() -> CONSENT.cancel(ticket), TICKET_MILLIS);
        Intent open = new Intent(screen, AndroidBroadcastReceiveService.class).setAction(START).putExtra(TICKET, ticket);
        try {
            if (Build.VERSION.SDK_INT >= 26) screen.startForegroundService(open);
            else screen.startService(open);
            return true;
        } catch (RuntimeException unavailable) {
            CONSENT.cancel(ticket);
            return false;
        }
    }

    static void stopLocally(Context context) {
        CONSENT.cancelAll();
        context.stopService(new Intent(context, AndroidBroadcastReceiveService.class));
    }

    private final ScheduledThreadPoolExecutor worker = new ScheduledThreadPoolExecutor(1);
    private final Object lifecycle = new Object();
    private Setup armed;
    private AndroidBroadcastListener listener;
    private boolean closed;

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        String action = intent == null ? "" : intent.getAction();
        if (STOP.equals(action)) {
            CONSENT.cancelAll();
            disarmAndStop();
            return START_NOT_STICKY;
        }
        Setup approved = START.equals(action) ? CONSENT.consume(intent.getStringExtra(TICKET)) : null;
        if (armed != null) {
            if (approved != null && approved != armed) approved.close();
            return START_NOT_STICKY;
        }
        if (approved == null) {
            stopSelf();
            return START_NOT_STICKY;
        }
        armed = approved;
        RUNNING.set(true);
        if (!canShowNotification(this)
                || !approved.policy().activate(approved.verifiedLocalOwner(), approved.reviewedSenderPins())) {
            disarmAndStop();
            return START_NOT_STICKY;
        }
        try {
            Notification shown = notification();
            if (Build.VERSION.SDK_INT >= 29) startForeground(NOTICE_ID, shown, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK);
            else startForeground(NOTICE_ID, shown);
            worker.execute(() -> listen(approved));
        } catch (RuntimeException couldNotStart) {
            disarmAndStop();
        }
        return START_NOT_STICKY; // No audio or listening after an OS restart/crash without new consent.
    }

    private void listen(Setup approved) {
        try {
            if (!approved.lease().renew()) {
                MAIN.post(this::disarmAndStop);
                return;
            }
            AndroidBroadcastListener opened = AndroidBroadcastListener.start(approved.paired(), approved.address(),
                    approved.port(), approved.policy(), (active, disconnect) -> {
                        if (!canShowNotification(this)) throw new java.io.IOException("Notification is disabled");
                        return AndroidBroadcastPlayback.open(this, () -> approved.lease().active() && active.getAsBoolean()
                                && canShowNotification(this),
                                disconnect);
                    }, () -> MAIN.post(this::disarmAndStop));
            synchronized (lifecycle) {
                if (!closed) {
                    listener = opened;
                    worker.scheduleWithFixedDelay(() -> {
                        if (!approved.lease().renew() || !canShowNotification(this)) {
                            approved.close();
                            MAIN.post(this::disarmAndStop);
                        }
                    }, AndroidBroadcastRuntimeLease.RENEW_EVERY_MILLIS,
                            AndroidBroadcastRuntimeLease.RENEW_EVERY_MILLIS, TimeUnit.MILLISECONDS);
                    return;
                }
            }
            opened.close();
        } catch (java.io.IOException | RuntimeException unavailable) {
            MAIN.post(this::disarmAndStop);
        }
    }

    private void disarmAndStop() {
        if (armed != null) armed.close();
        stopSelf();
    }

    @Override public void onDestroy() {
        if (armed != null) armed.close();
        AndroidBroadcastListener active;
        synchronized (lifecycle) {
            closed = true;
            active = listener;
        }
        if (active != null) worker.execute(active::close);
        worker.shutdown();
        if (armed != null) RUNNING.set(false);
        stopForeground(STOP_FOREGROUND_REMOVE);
        super.onDestroy();
    }

    @Override public IBinder onBind(Intent intent) { return null; }

    private static boolean canShowNotification(Context context) {
        NotificationManager manager = context.getSystemService(NotificationManager.class);
        if (manager == null || !manager.areNotificationsEnabled()) return false;
        if (Build.VERSION.SDK_INT < 26) return true;
        NotificationChannel current = manager.getNotificationChannel(CHANNEL);
        return current == null || current.getImportance() != NotificationManager.IMPORTANCE_NONE;
    }

    @SuppressWarnings("deprecation") // Android 7 uses the notification builder without a channel.
    private Notification notification() {
        String title = "Live-Audio: Empfang aktiv";
        Intent end = new Intent(this, AndroidBroadcastReceiveService.class).setAction(STOP);
        PendingIntent stop = PendingIntent.getService(this, NOTICE_ID, end,
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        Notification.Builder builder;
        if (Build.VERSION.SDK_INT >= 26) {
            var service = getSystemService(NotificationManager.class);
            service.createNotificationChannel(new NotificationChannel(CHANNEL, "Live-Audio-Empfang",
                    NotificationManager.IMPORTANCE_LOW));
            builder = new Notification.Builder(this, CHANNEL);
        } else {
            builder = new Notification.Builder(this);
        }
        return builder.setSmallIcon(android.R.drawable.ic_lock_silent_mode_off)
                .setContentTitle(title).setContentText("Nur für freigegebene Absender. Kein Mikrofon.")
                .setVisibility(Notification.VISIBILITY_PRIVATE).setOngoing(true).setOnlyAlertOnce(true)
                .addAction(new Notification.Action.Builder(null, "Empfang stoppen", stop).build()).build();
    }
}
