package de.simpleoffice4me.android;

import java.io.IOException;
import java.util.Objects;
import java.util.function.BooleanSupplier;
import java.util.function.LongSupplier;

/** A fail-closed, short in-memory playout lease, independent of the lifetime of the screen. */
final class AndroidBroadcastRuntimeLease {
    static final long RENEW_EVERY_MILLIS = 4000;
    private static final long VALID_MILLIS = 8000;
    private final AndroidBroadcastOwnerClient.Owner expected;
    private final BooleanSupplier runtime;
    private final AndroidBroadcastReceiverScreen.OwnerLookup lookup;
    private final LongSupplier now;
    private volatile long until = -1;
    private volatile boolean closed;

    AndroidBroadcastRuntimeLease(AndroidBroadcastOwnerClient.Owner expected, BooleanSupplier runtime,
                                 AndroidBroadcastReceiverScreen.OwnerLookup lookup, LongSupplier now) {
        this.expected = Objects.requireNonNull(expected);
        this.runtime = Objects.requireNonNull(runtime);
        this.lookup = Objects.requireNonNull(lookup);
        this.now = Objects.requireNonNull(now);
    }

    boolean renew() {
        if (closed || !runtime.getAsBoolean()) return false;
        long started = now.getAsLong();
        try {
            if (!expected.matches(lookup.current()) || closed || !runtime.getAsBoolean()
                    || now.getAsLong() - started >= VALID_MILLIS) {
                close();
                return false;
            }
            until = started + VALID_MILLIS;
            return true;
        } catch (IOException | RuntimeException unavailable) {
            close();
            return false;
        }
    }

    boolean active() { return !closed && now.getAsLong() < until && runtime.getAsBoolean(); }

    void close() {
        closed = true;
        until = -1;
    }
}
