package de.simpleoffice4me.android;

import java.util.function.BooleanSupplier;
import java.util.function.LongSupplier;

/** One authorized live playout. Dropped samples are not buffered for later. */
final class AndroidBroadcastPlayout implements AndroidBroadcastStream.Output {
    private static final long MAX_LATE_MILLIS = 1000;
    private static final long MAX_EARLY_MILLIS = 500;

    interface Device {
        void decodeAndWrite(byte[] opus, long ptsUs);
        void stopAndDiscard();
    }

    private final Device device;
    private final BooleanSupplier active;
    private final LongSupplier nowMillis;
    private boolean closed;

    AndroidBroadcastPlayout(Device device, BooleanSupplier active, LongSupplier nowMillis) {
        this.device = device;
        this.active = active;
        this.nowMillis = nowMillis;
    }

    @Override public synchronized void offer(byte[] opus, int sequence, long sentAtMillis) {
        if (closed) return;
        if (!active.getAsBoolean()) {
            close();
            return;
        }
        long now = nowMillis.getAsLong();
        if (sentAtMillis < now - MAX_LATE_MILLIS || sentAtMillis > now + MAX_EARLY_MILLIS) return;
        try {
            device.decodeAndWrite(opus, (long) sequence * 20_000);
        } catch (RuntimeException failed) {
            close();
            throw failed;
        }
    }

    @Override public synchronized void close() {
        if (closed) return;
        closed = true;
        device.stopAndDiscard();
    }
}
