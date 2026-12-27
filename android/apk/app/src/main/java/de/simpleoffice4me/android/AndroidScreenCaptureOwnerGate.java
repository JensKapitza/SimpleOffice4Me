package de.simpleoffice4me.android;

import java.util.Objects;
import java.util.function.Predicate;

/** Scopes capture callbacks to a live native-session generation and one attached view. */
final class AndroidScreenCaptureOwnerGate<T> {
    private final Predicate<String> current;
    private String generation;
    private Object attachment;
    private T listener;

    AndroidScreenCaptureOwnerGate(Predicate<String> current) {
        this.current = Objects.requireNonNull(current);
    }

    synchronized boolean attach(String session, Object owner, T target) {
        if (owner == null || target == null || !valid(session)) return false;
        generation = session;
        attachment = owner;
        listener = target;
        return true;
    }

    synchronized void detach(Object owner) {
        if (attachment != owner) return;
        generation = null;
        attachment = null;
        listener = null;
    }

    synchronized boolean attached(String session, Object owner) {
        return owner != null && attachment == owner && Objects.equals(generation, session) && valid(session);
    }

    synchronized T listenerFor(String session) {
        return Objects.equals(generation, session) && valid(session) ? listener : null;
    }

    boolean valid(String session) {
        return session != null && !session.isEmpty() && current.test(session);
    }
}
