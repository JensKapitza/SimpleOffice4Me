package de.simpleoffice4me.android;

import java.net.SocketAddress;

/** One audible RTP source at a time; endpoint and SSRC are not authentication. */
final class AndroidAudioRtpClock {
    static final long SOURCE_IDLE_MILLIS = 1250;
    private static final long OPUS_CLOCK_HZ = 48_000;
    private SocketAddress endpoint;
    private int ssrc;
    private int timestamp;
    private long position;
    private long lastAcceptedAt;

    record Frame(long presentationTimeUs, boolean sourceChanged) {}

    Frame accept(SocketAddress from, int sourceId, int timestamp, long nowMillis) {
        if (endpoint == null || !endpoint.equals(from) || ssrc != sourceId) {
            boolean changed = endpoint != null;
            if (changed && nowMillis - lastAcceptedAt < SOURCE_IDLE_MILLIS) return null;
            endpoint = from;
            ssrc = sourceId;
            this.timestamp = timestamp;
            lastAcceptedAt = nowMillis;
            position = 0;
            return new Frame(0, changed);
        }

        // Signed distance preserves small forward steps across the unsigned 32-bit wrap.
        int step = timestamp - this.timestamp;
        if (step <= 0) return null;
        this.timestamp = timestamp;
        position += step;
        lastAcceptedAt = nowMillis;
        return new Frame(position * 1_000_000L / OPUS_CLOCK_HZ, false);
    }
}
