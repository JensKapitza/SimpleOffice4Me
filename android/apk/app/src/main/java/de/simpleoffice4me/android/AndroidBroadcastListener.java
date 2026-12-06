package de.simpleoffice4me.android;

import java.io.IOException;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.security.GeneralSecurityException;
import java.util.Objects;
import java.util.UUID;
import java.util.concurrent.ScheduledThreadPoolExecutor;
import java.util.function.BooleanSupplier;
import javax.net.ssl.SSLContext;
import javax.net.ssl.SSLServerSocket;
import javax.net.ssl.SSLSocket;

/** Runtime for the explicitly started receiver. No discovery, wildcard bind, pairing or storage here. */
final class AndroidBroadcastListener implements AutoCloseable {
    interface Playback {
        AndroidBroadcastStream.Output open(BooleanSupplier listening, Runnable disconnect) throws IOException;
    }
    interface Status {
        void stoppedBecauseListenerFailed();
    }
    private final SSLServerSocket server;
    private final AndroidBroadcastStream.Policy receiver;
    private final Playback playback;
    private final Status status;
    private final ScheduledThreadPoolExecutor deadlines;
    private final Object lifecycle = new Object();
    private SSLSocket current;
    private volatile boolean listening = true;

    private AndroidBroadcastListener(SSLServerSocket server, AndroidBroadcastStream.Policy receiver,
                                     Playback playback, Status status) {
        this.server = server;
        this.receiver = Objects.requireNonNull(receiver);
        this.playback = Objects.requireNonNull(playback);
        this.status = Objects.requireNonNull(status);
        deadlines = new ScheduledThreadPoolExecutor(1, task -> new Thread(task, "audio-receiver-deadline"));
        deadlines.setRemoveOnCancelPolicy(true);
    }

    static AndroidBroadcastListener start(SSLContext paired, InetAddress address, int port,
                                          AndroidBroadcastStream.Policy receiver, Playback playback,
                                          Status status) throws IOException {
        if (address == null || !(address.isSiteLocalAddress() || address.isLoopbackAddress())
                || address.isAnyLocalAddress() || port < 0 || port > 65_535 || (port != 0 && port < 1024)) {
            throw new IllegalArgumentException("Invalid local audio endpoint");
        }
        var socket = (SSLServerSocket) paired.getServerSocketFactory().createServerSocket();
        boolean started = false;
        try {
            socket.setUseClientMode(false);
            socket.setNeedClientAuth(true);
            socket.bind(new InetSocketAddress(address, port), 2);
            var active = new AndroidBroadcastListener(socket, receiver, playback, status);
            new Thread(active::serve, "audio-receiver").start();
            started = true;
            return active;
        } finally {
            if (!started) socket.close();
        }
    }

    int port() { return server.getLocalPort(); }

    // Serve one utterance at a time: do not stack audio or queue recordings from other people.
    private void serve() {
        try {
            while (listening) {
                try (var channel = (SSLSocket) server.accept()) {
                    channel.setNeedClientAuth(true);
                    synchronized (lifecycle) {
                        if (!listening) return;
                        current = channel;
                    }
                    try {
                        var local = new LocalPolicy();
                        AndroidBroadcastStream.receive(channel, local,
                                () -> playback.open(() -> local.streamStillAllowed() && !channel.isClosed(),
                                        () -> closeSocket(channel)), deadlines);
                    } catch (IOException | GeneralSecurityException rejectedOrDisconnected) {
                        // Reject one connection. No content/credentials in diagnostics.
                    } finally {
                        synchronized (lifecycle) { current = null; }
                    }
                }
            }
        } catch (IOException | RuntimeException listenerFailed) {
            if (listening) {
                close();
                status.stoppedBecauseListenerFailed();
            }
        }
    }

    private final class LocalPolicy implements AndroidBroadcastStream.Policy {
        private volatile String acceptedPin;
        @Override public boolean permits(String pin) { return listening && receiver.permits(pin); }

        @Override public boolean claimStream(String pin, UUID id, long expiresAtMillis) {
            if (!listening || !receiver.claimStream(pin, id, expiresAtMillis)) return false;
            acceptedPin = pin;
            return true;
        }

        boolean streamStillAllowed() {
            String pin = acceptedPin;
            return pin != null && permits(pin);
        }

        @Override public boolean forwardIfAllowed(String pin, Runnable handoff) {
            synchronized (lifecycle) {
                return listening && receiver.forwardIfAllowed(pin, handoff);
            }
        }
    }

    @Override public void close() {
        SSLSocket active;
        synchronized (lifecycle) {
            if (!listening) return;
            listening = false;
            active = current;
        }
        // Never hold the playback/authorization lock during network cleanup.
        try { server.close(); } catch (IOException ignored) { /* Stop is best-effort socket cleanup. */ }
        if (active != null) closeSocket(active);
        // Keep any already scheduled watchdog alive for sockets still unwinding TLS.
        deadlines.shutdown();
    }

    private static void closeSocket(Socket socket) {
        try { socket.close(); } catch (IOException ignored) { /* Stop is best-effort socket cleanup. */ }
    }
}
