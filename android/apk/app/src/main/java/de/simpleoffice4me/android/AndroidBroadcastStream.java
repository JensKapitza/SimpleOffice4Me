package de.simpleoffice4me.android;

import java.io.EOFException;
import java.io.IOException;
import java.io.InputStream;
import java.net.SocketTimeoutException;
import java.nio.ByteBuffer;
import java.security.GeneralSecurityException;
import java.security.MessageDigest;
import java.security.cert.X509Certificate;
import java.util.UUID;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import javax.net.ssl.SSLSocket;

/** One authenticated live stream; neither the wire nor the receiver queues missed audio. */
final class AndroidBroadcastStream {
    static final int MAGIC_V1 = 0x534F4201;
    private static final int START_BYTES = 28;
    private static final int FRAME_BYTES = 14;
    private static final int START_BUDGET_MS = 2200;
    private static final int FRAME_BUDGET_MS = 1200;
    private static final int MAX_PACKET_BYTES = 4096;
    private static final int MAX_STREAM_FRAMES = 3000;
    private static final long MAX_STREAM_MILLIS = 60_000;
    private static final long MAX_LATE_MILLIS = 1000;
    private static final long MAX_EARLY_MILLIS = 500;

    interface Policy {
        boolean permits(String pin);
        boolean claimStream(String pin, UUID id, long expiresAtMillis);
        // Caller serializes the live permission check and a nonblocking handoff with revocation.
        boolean forwardIfAllowed(String pin, Runnable handoff);
    }

    interface Output extends AutoCloseable {
        void offer(byte[] opus, int sequence, long sentAtMillis);
        @Override void close();
    }

    interface OpenOutput {
        Output open() throws IOException;
    }

    private AndroidBroadcastStream() {}

    // Server socket must come from an SSLContext provisioned with the locally selected CA.
    // The owner supplies a scheduler that is independent of audio decoding and socket reads.
    static int receive(SSLSocket channel, Policy policy, OpenOutput sinkFactory, ScheduledExecutorService deadlines)
            throws IOException, GeneralSecurityException {
        if (channel.getUseClientMode() || !channel.getNeedClientAuth()) return 0;
        long startDeadline = deadline(START_BUDGET_MS);
        var watchdog = deadlines.schedule(() -> closeQuietly(channel), START_BUDGET_MS, TimeUnit.MILLISECONDS);
        try {
            channel.setSoTimeout(START_BUDGET_MS);
            String pin = authenticatedClientPin(channel);
            if (pin == null || !policy.permits(pin)) return 0;
            ByteBuffer start = ByteBuffer.wrap(read(channel.getInputStream(), channel, START_BYTES, startDeadline));
            if (start.getInt() != MAGIC_V1) return 0;
            var streamId = new UUID(start.getLong(), start.getLong());
            long began = start.getLong();
            if (!recent(began) || !policy.claimStream(pin, streamId, began + MAX_LATE_MILLIS)) return 0;
            if (!watchdog.cancel(false) || channel.isClosed() || !policy.permits(pin)) return 0;
            return frames(channel, pin, policy, sinkFactory);
        } catch (EOFException | SocketTimeoutException disconnected) {
            return 0;
        } finally {
            watchdog.cancel(false);
        }
    }

    private static int frames(SSLSocket channel, String pin, Policy policy, OpenOutput sinkFactory) throws IOException {
        var input = channel.getInputStream();
        long limit = deadline(MAX_STREAM_MILLIS);
        long previousTime = 0;
        int played = 0;
        Output output = null;
        try {
            while (played < MAX_STREAM_FRAMES && policy.permits(pin)) {
                long frameDeadline = Math.min(limit, deadline(FRAME_BUDGET_MS));
                var frame = ByteBuffer.wrap(read(input, channel, FRAME_BYTES, frameDeadline));
                int sequence = frame.getInt();
                long sentAt = frame.getLong();
                int size = frame.getShort() & 0xffff;
                if (sequence != played || sentAt < previousTime || !recent(sentAt) || size > MAX_PACKET_BYTES) return played;
                if (size == 0) return played;
                byte[] opus = read(input, channel, size, frameDeadline);
                if (!recent(sentAt) || !policy.permits(pin)) return played;
                if (output == null) output = sinkFactory.open();
                Output sink = output;
                if (!policy.forwardIfAllowed(pin, () -> sink.offer(opus, sequence, sentAt))) return played;
                previousTime = sentAt;
                played++;
            }
        } catch (EOFException | SocketTimeoutException disconnected) {
            return played;
        } finally {
            if (output != null) output.close();
        }
        return played;
    }

    private static String authenticatedClientPin(SSLSocket channel) throws IOException, GeneralSecurityException {
        channel.startHandshake();
        var chain = channel.getSession().getPeerCertificates();
        return chain.length > 0 && chain[0] instanceof X509Certificate verified ? certificatePin(verified) : null;
    }

    static String certificatePin(X509Certificate certificate) throws GeneralSecurityException {
        byte[] digest = MessageDigest.getInstance("SHA-256").digest(certificate.getEncoded());
        StringBuilder encoded = new StringBuilder(digest.length * 2);
        for (byte value : digest) {
            encoded.append(Character.forDigit((value >>> 4) & 15, 16));
            encoded.append(Character.forDigit(value & 15, 16));
        }
        return encoded.toString();
    }

    private static byte[] read(InputStream source, SSLSocket channel, int size, long deadline) throws IOException {
        byte[] bytes = new byte[size];
        int offset = 0;
        while (offset < size) {
            long left = deadline - System.nanoTime();
            if (left <= 0) throw new SocketTimeoutException("audio stream deadline expired");
            channel.setSoTimeout((int) Math.max(1, TimeUnit.NANOSECONDS.toMillis(left)));
            int count = source.read(bytes, offset, size - offset);
            if (count < 0) throw new EOFException("incomplete audio frame");
            offset += count;
        }
        return bytes;
    }

    private static boolean recent(long timestamp) {
        long now = System.currentTimeMillis();
        return timestamp >= now - MAX_LATE_MILLIS && timestamp <= now + MAX_EARLY_MILLIS;
    }

    private static long deadline(long millis) {
        return System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(millis);
    }

    private static void closeQuietly(SSLSocket channel) {
        try { channel.close(); } catch (IOException ignored) { /* Connection is being discarded. */ }
    }
}
