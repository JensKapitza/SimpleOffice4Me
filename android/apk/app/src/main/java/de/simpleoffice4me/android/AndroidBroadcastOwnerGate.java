package de.simpleoffice4me.android;

import java.io.IOException;
import java.util.Objects;
import java.util.UUID;
import java.util.function.BooleanSupplier;
import java.util.function.Supplier;
import java.util.regex.Pattern;

/** Native process-only authority. Never put this token in an Intent, WebView or preferences. */
final class AndroidBroadcastOwnerGate {
    private static final String UUID_TEXT = "[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}";
    private static final Pattern NATIVE_SECRET = Pattern.compile("(?:" + UUID_TEXT + "){2}");
    static final AndroidBroadcastOwnerGate PROCESS = new AndroidBroadcastOwnerGate();

    @FunctionalInterface interface Lookup<T> {
        T current(String bootstrap, String cookie, String csrf) throws IOException;
    }
    static final class Bootstrap {
        private Bootstrap() {}
    }

    private Bootstrap attempt;
    private Credential ready;
    private record Credential(String bootstrap, String screenGeneration) {}

    synchronized Bootstrap begin() {
        ready = null;
        return attempt = new Bootstrap();
    }

    synchronized boolean activate(Bootstrap expected, String secret) {
        if (expected == null || attempt != expected || secret == null
                || !NATIVE_SECRET.matcher(secret).matches()) return false;
        // A non-secret correlation ID, never a bootstrap credential.
        // ScreenCaptureService uses it only to reject stale session callbacks.
        ready = new Credential(secret, UUID.randomUUID().toString());
        attempt = null;
        return true;
    }

    synchronized void clear() {
        attempt = null;
        ready = null;
    }

    synchronized void abandon(Bootstrap expected) {
        if (attempt == expected) attempt = null;
    }

    synchronized boolean available() { return ready != null; }

    synchronized boolean pending(Bootstrap expected) {
        return expected != null && attempt == expected;
    }

    synchronized String screenGeneration() { return ready == null ? "" : ready.screenGeneration(); }

    synchronized boolean currentScreenGeneration(String generation) {
        return ready != null && generation != null && ready.screenGeneration().equals(generation);
    }

    synchronized BooleanSupplier lifetime() {
        Credential started = ready;
        return () -> {
            synchronized (this) { return started != null && ready == started; }
        };
    }

    AndroidBroadcastOwnerClient.Owner confirm(
            BooleanSupplier samePage, Supplier<String> currentCookie, String pageCsrf
    ) throws IOException {
        return confirm(samePage, currentCookie, pageCsrf, AndroidBroadcastOwnerClient::lookup);
    }

    <T> T confirm(
            BooleanSupplier samePage, Supplier<String> currentCookie, String pageCsrf, Lookup<T> lookup
    ) throws IOException {
        Credential started;
        synchronized (this) { started = ready; }
        if (started == null || !samePage.getAsBoolean()) throw denied();
        String cookie = currentCookie.get();
        var owner = lookup.current(started.bootstrap(), cookie, pageCsrf);
        // A server-side owner response from the previous page/session cannot
        // authorize a native operation after navigation or a session-cookie replacement.
        if (owner == null || !samePage.getAsBoolean() || !Objects.equals(cookie, currentCookie.get())) throw denied();
        synchronized (this) {
            if (ready != started) throw denied();
        }
        return owner;
    }

    private static IOException denied() {
        return new IOException("The current native session could not be verified");
    }
}
