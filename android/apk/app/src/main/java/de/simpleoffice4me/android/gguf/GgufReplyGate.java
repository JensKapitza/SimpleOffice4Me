// SPDX-License-Identifier: GPL-3.0-or-later
package de.simpleoffice4me.android.gguf;

import java.util.Objects;
import java.util.concurrent.TimeUnit;
import java.util.function.Consumer;

/** Single outstanding reply; a failed connection can never be reused. */
public final class GgufReplyGate<T> {
    private final Consumer<? super T> discard;
    private boolean failed;
    private boolean pending;
    private boolean awaiting;
    private long awaitDeadline;
    private int sequence;
    private T reply;

    /** Discard callback must be nonblocking and must not throw or reenter this gate. */
    public GgufReplyGate(Consumer<? super T> discard) {
        this.discard = Objects.requireNonNull(discard);
    }

    public synchronized void begin(int id) {
        if (failed || pending || id <= sequence) {
            throw new IllegalStateException("GGUF connection unavailable or invalid sequence");
        }
        sequence = id;
        pending = true;
    }

    /** On success the gate owns the reply; on rejection the caller still owns it. */
    public synchronized boolean offer(int id, T value) {
        if (failed || !pending || sequence != id || reply != null || value == null) return false;
        if (awaiting && awaitDeadline - System.nanoTime() <= 0) {
            fail();
            return false;
        }
        reply = value;
        notifyAll();
        return true;
    }

    public synchronized void fail() {
        failed = true;
        T abandoned = reply;
        reply = null;
        notifyAll();
        if (abandoned != null) discard.accept(abandoned);
    }

    /** A successful return transfers ownership to the sole waiting caller. */
    public synchronized T await(long duration, TimeUnit unit) throws InterruptedException {
        if (!pending || awaiting) throw new IllegalStateException("No available pending GGUF request");
        if (duration <= 0 || unit == null) throw new IllegalArgumentException("Invalid GGUF wait duration");
        awaitDeadline = System.nanoTime() + unit.toNanos(duration);
        awaiting = true;
        try {
            if (Thread.interrupted()) throw new InterruptedException();
            while (!failed && reply == null) {
                long remaining = awaitDeadline - System.nanoTime();
                if (remaining <= 0) {
                    fail();
                    break;
                }
                TimeUnit.NANOSECONDS.timedWait(this, remaining);
            }
            if (Thread.interrupted()) throw new InterruptedException();
            if (failed) throw new IllegalStateException("GGUF connection lost or timed out");
            return reply;
        } catch (InterruptedException interrupted) {
            fail();
            throw interrupted;
        } finally {
            awaiting = false;
            pending = false;
            reply = null;
        }
    }
}
