// SPDX-License-Identifier: GPL-3.0-or-later
package de.simpleoffice4me.ggufsmoke;

import java.util.concurrent.TimeUnit;

/** Single outstanding reply; a failed connection can never be reused. */
final class GgufReplyGate<T> {
    private boolean failed;
    private boolean pending;
    private int sequence;
    private T reply;

    synchronized void begin(int id) {
        if (failed || pending) throw new IllegalStateException("GGUF connection unavailable");
        sequence = id;
        pending = true;
    }

    synchronized boolean offer(int id, T value) {
        if (failed || !pending || sequence != id || reply != null || value == null) return false;
        reply = value;
        notifyAll();
        return true;
    }

    synchronized void fail() {
        failed = true;
        reply = null;
        notifyAll();
    }

    synchronized T await(long duration, TimeUnit unit) throws InterruptedException {
        if (!pending) throw new IllegalStateException("No pending GGUF request");
        long deadline = System.nanoTime() + unit.toNanos(duration);
        try {
            while (!failed && reply == null) {
                long remaining = deadline - System.nanoTime();
                if (remaining <= 0) {
                    fail();
                    break;
                }
                TimeUnit.NANOSECONDS.timedWait(this, remaining);
            }
            if (failed) throw new IllegalStateException("GGUF connection lost or timed out");
            return reply;
        } catch (InterruptedException interrupted) {
            fail();
            throw interrupted;
        } finally {
            pending = false;
            reply = null;
        }
    }
}
