package de.simpleoffice4me.android;

import java.util.Objects;
import java.util.function.Consumer;
import java.util.function.LongSupplier;

/** One single-use, bounded, in-process consent handoff. */
final class AndroidBroadcastStartGate<T> {
    private record Pending<T>(String ticket, T setup, long created) {}
    private final LongSupplier elapsed;
    private final long ttl;
    private final Consumer<T> discard;
    private Pending<T> current;

    AndroidBroadcastStartGate(LongSupplier elapsed, long ttl, Consumer<T> discard) {
        this.elapsed = Objects.requireNonNull(elapsed);
        if (ttl <= 0) throw new IllegalArgumentException("Invalid consent lifetime");
        this.ttl = ttl;
        this.discard = Objects.requireNonNull(discard);
    }

    synchronized boolean begin(String ticket, T setup) {
        Objects.requireNonNull(ticket);
        Objects.requireNonNull(setup);
        expire();
        if (current != null) return false;
        current = new Pending<>(ticket, setup, elapsed.getAsLong());
        return true;
    }

    synchronized T consume(String ticket) {
        expire();
        if (current == null || !current.ticket().equals(ticket)) return null;
        T setup = current.setup();
        current = null;
        return setup;
    }

    synchronized void cancel(String ticket) {
        if (current != null && current.ticket().equals(ticket)) cancelAll();
    }

    synchronized void cancelAll() {
        if (current == null) return;
        T setup = current.setup();
        current = null;
        discard.accept(setup);
    }

    private void expire() {
        if (current == null) return;
        long age = elapsed.getAsLong() - current.created();
        if (age < 0 || age >= ttl) cancelAll();
    }
}
