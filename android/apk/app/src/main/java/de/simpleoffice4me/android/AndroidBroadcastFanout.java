package de.simpleoffice4me.android;

import java.io.DataOutputStream;
import java.io.IOException;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.security.GeneralSecurityException;
import java.security.cert.X509Certificate;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.regex.Pattern;
import javax.net.ssl.SSLContext;
import javax.net.ssl.SSLSocket;

/** Fan out live Opus from one capture; only each receiver decides whether to play it. */
final class AndroidBroadcastFanout implements AutoCloseable {
    private static final Pattern PIN = Pattern.compile("[0-9a-f]{64}");
    private static final int CONNECT_MILLIS = 1400;
    private static final int MAX_TARGETS = 8;
    private static final int MAX_BYTES = 4096;
    private static final int MAX_FRAMES = 3000;
    private static final int MAX_QUEUE = 24;
    private static final int MAX_IDLE_MILLIS = 900;

    // Initialized only from fixed, locally saved and individually verified destinations.
    record Target(InetAddress address, int port, String hostname, String certificatePin, SSLContext tls) {
        Target {
            if (address == null || address.isAnyLocalAddress() || address.isMulticastAddress()
                    || port < 1024 || port > 65535 || hostname == null || hostname.trim().isEmpty()
                    || certificatePin == null || !PIN.matcher(certificatePin).matches() || tls == null) {
                throw new IllegalArgumentException("Invalid trusted audio target");
            }
        }
    }

    private record Frame(int sequence, long captured, byte[] opus) {}
    private record Route(InetAddress address, int port) {}
    private final UUID streamId = UUID.randomUUID();
    private final List<Sender> targets;
    private final ScheduledExecutorService deadlines;
    private final AtomicBoolean closed = new AtomicBoolean();
    private final AtomicInteger next = new AtomicInteger();

    AndroidBroadcastFanout(List<Target> endpoints, ScheduledExecutorService deadlines) {
        List<Target> selected = java.util.Collections.unmodifiableList(new ArrayList<>(endpoints));
        if (selected.isEmpty() || selected.size() > MAX_TARGETS) throw new IllegalArgumentException("Invalid target count");
        var seen = new HashSet<Route>();
        for (Target choice : selected) {
            if (!seen.add(new Route(choice.address, choice.port))) throw new IllegalArgumentException("Duplicate target");
        }
        this.deadlines = deadlines;
        List<Sender> ready = new ArrayList<>();
        for (Target choice : selected) ready.add(new Sender(choice));
        this.targets = java.util.Collections.unmodifiableList(ready);
        targets.forEach(Sender::start);
    }

    // One recording thread. Does not wait for a receiver or contain a recording queue.
    boolean offer(byte[] opus) {
        if (closed.get() || opus == null || opus.length == 0 || opus.length > MAX_BYTES) return false;
        int sequence = next.getAndIncrement();
        if (sequence >= MAX_FRAMES) return false;
        Frame one = new Frame(sequence, System.currentTimeMillis(), opus.clone());
        boolean accepted = false;
        for (Sender target : targets) {
            if (target.stopped.get()) continue;
            if (target.queue.offer(one)) accepted = true;
            else target.stop();
        }
        return accepted;
    }

    @Override public void close() {
        if (closed.compareAndSet(false, true)) targets.forEach(Sender::stop);
    }

    private final class Sender {
        private final Target target;
        private final ArrayBlockingQueue<Frame> queue = new ArrayBlockingQueue<>(MAX_QUEUE);
        private final AtomicBoolean stopped = new AtomicBoolean();
        private final Thread worker;
        private volatile Socket handle;

        private Sender(Target target) {
            this.target = target;
            worker = new Thread(this::run, "simpleoffice-broadcast-sender");
        }

        private void start() { worker.start(); }

        private void stop() {
            if (stopped.compareAndSet(false, true)) {
                queue.clear();
                worker.interrupt();
                // Close on the independent scheduler so capture never waits on TLS.
                Socket socket = handle;
                if (socket != null) deadlines.execute(() -> closeSocket(socket));
            }
        }

        private void run() {
            try {
                Frame first = queue.poll(MAX_IDLE_MILLIS, TimeUnit.MILLISECONDS);
                if (first == null || stopped.get()) return;
                try (Socket plain = new Socket()) {
                    handle = plain;
                    if (stopped.get() || closed.get()) return;
                    plain.connect(new InetSocketAddress(target.address, target.port), CONNECT_MILLIS);
                    try (SSLSocket tls = (SSLSocket) target.tls.getSocketFactory()
                            .createSocket(plain, target.hostname, target.port, true)) {
                        var parameters = tls.getSSLParameters();
                        parameters.setEndpointIdentificationAlgorithm("HTTPS");
                        tls.setSSLParameters(parameters);
                        tls.setSoTimeout(CONNECT_MILLIS);
                        var deadline = deadlines.schedule(() -> closeSocket(plain), CONNECT_MILLIS, TimeUnit.MILLISECONDS);
                        try {
                            tls.startHandshake();
                        } finally {
                            deadline.cancel(false);
                        }
                        var cert = tls.getSession().getPeerCertificates()[0];
                        if (!(cert instanceof X509Certificate verified)
                                || !target.certificatePin.equals(AndroidBroadcastStream.certificatePin(verified))) return;
                        var expiry = deadlines.schedule(() -> closeSocket(plain), 60_000, TimeUnit.MILLISECONDS);
                        try {
                            write(tls, first);
                        } finally {
                            expiry.cancel(false);
                        }
                    }
                }
            } catch (IOException | GeneralSecurityException unavailable) {
                // A failed destination stops independently; callers can detect that no frame was queued.
            } catch (InterruptedException stoppedBySender) {
                Thread.currentThread().interrupt();
            } finally {
                stopped.set(true);
                queue.clear();
                handle = null;
            }
        }

        private void write(SSLSocket tls, Frame first) throws IOException, InterruptedException {
            var out = new DataOutputStream(tls.getOutputStream());
            out.writeInt(AndroidBroadcastStream.MAGIC_V1);
            out.writeLong(streamId.getMostSignificantBits());
            out.writeLong(streamId.getLeastSignificantBits());
            out.writeLong(first.captured);
            int nextSequence = 0;
            Frame frame = first;
            while (!stopped.get() && !closed.get() && frame != null) {
                if (frame.sequence != nextSequence || System.currentTimeMillis() - frame.captured > MAX_IDLE_MILLIS) return;
                out.writeInt(frame.sequence);
                out.writeLong(frame.captured);
                out.writeShort(frame.opus.length);
                out.write(frame.opus);
                out.flush();
                nextSequence++;
                frame = queue.poll(MAX_IDLE_MILLIS, TimeUnit.MILLISECONDS);
            }
            if (!closed.get() && !stopped.get() && frame == null) {
                out.writeInt(nextSequence);
                out.writeLong(System.currentTimeMillis());
                out.writeShort(0);
                out.flush();
            }
        }
    }

    private static void closeSocket(Socket socket) {
        try { socket.close(); } catch (IOException ignored) { /* Stop is best-effort socket cleanup. */ }
    }
}
