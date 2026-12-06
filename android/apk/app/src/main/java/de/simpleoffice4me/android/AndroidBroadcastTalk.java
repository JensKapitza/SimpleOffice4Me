package de.simpleoffice4me.android;

import android.os.SystemClock;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.BooleanSupplier;
import java.util.function.Consumer;

/** Foreground-only native transmission started by one explicit click, never by a receive grant. */
final class AndroidBroadcastTalk implements AutoCloseable {
    private static final long LIMIT_MILLIS = 60_000;
    private static final java.util.concurrent.ExecutorService CAPTURE = Executors.newSingleThreadExecutor();
    private static final AtomicBoolean IN_USE = new AtomicBoolean();
    private final AndroidBroadcastRuntimeLease lease;
    private final List<AndroidBroadcastFanout.Target> destinations;
    private final BooleanSupplier localDialog;
    record State(boolean finished, String message) {}
    private final Consumer<State> status;
    private final AtomicBoolean working = new AtomicBoolean();
    private final ScheduledThreadPoolExecutor timers = new ScheduledThreadPoolExecutor(1);
    private volatile long until;

    AndroidBroadcastTalk(AndroidBroadcastRuntimeLease lease, List<AndroidBroadcastFanout.Target> destinations,
                         BooleanSupplier localDialog, Consumer<State> status) {
        this.lease = lease;
        this.destinations = Collections.unmodifiableList(new ArrayList<>(destinations));
        this.localDialog = localDialog;
        this.status = status;
    }

    static boolean activeLocally() { return IN_USE.get(); }

    /** Called only by the native button, after the existing Android microphone permission is granted. */
    boolean start() {
        if (!localDialog.getAsBoolean() || !IN_USE.compareAndSet(false, true)) return false;
        until = SystemClock.elapsedRealtime() + LIMIT_MILLIS;
        working.set(true);
        CAPTURE.execute(() -> {
            String result = "Senden beendet.";
            try {
                if (!requested() || !lease.renew()) {
                    result = "Lokale Freigabe nicht mehr gültig.";
                    return;
                }
                timers.scheduleWithFixedDelay(() -> {
                    if (!requested() || !lease.renew()) working.set(false);
                }, AndroidBroadcastRuntimeLease.RENEW_EVERY_MILLIS,
                        AndroidBroadcastRuntimeLease.RENEW_EVERY_MILLIS, TimeUnit.MILLISECONDS);
                AndroidBroadcastCapture.send(destinations, 64, this::authorized,
                        () -> status.accept(new State(false, "Mikrofon geöffnet. Empfänger entscheiden selbst über die Wiedergabe.")));
            } catch (Exception unavailable) {
                result = "Senden nicht möglich. Mikrofon oder gekoppelte Empfänger prüfen.";
            } finally {
                close();
                IN_USE.set(false);
                status.accept(new State(true, result));
            }
        });
        return true;
    }

    private boolean requested() {
        return working.get() && SystemClock.elapsedRealtime() < until && localDialog.getAsBoolean();
    }

    private boolean authorized() { return requested() && lease.active(); }

    @Override public void close() {
        working.set(false);
        lease.close();
        timers.shutdownNow();
    }
}
