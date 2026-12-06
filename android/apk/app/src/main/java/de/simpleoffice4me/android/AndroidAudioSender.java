package de.simpleoffice4me.android;

import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.InetAddress;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicBoolean;

/** Captures Android microphone audio and sends Opus packets over RTP/UDP. */
final class AndroidAudioSender {
    static final int SAMPLE_RATE = AndroidMicrophoneOpus.SAMPLE_RATE;
    static final int CHANNELS = AndroidMicrophoneOpus.CHANNELS;
    static final int RTP_PAYLOAD_TYPE = 111;

    static final class Target {
        final String host;
        final int port;

        Target(String host, int port) {
            this.host = host;
            this.port = port;
        }
    }

    static final class ResolvedTarget {
        final InetAddress address;
        final int port;

        ResolvedTarget(InetAddress address, int port) {
            this.address = address;
            this.port = port;
        }
    }

    private final AtomicBoolean running = new AtomicBoolean(false);
    private final List<Target> targets;
    private final int bitrateKbps;
    private volatile DatagramSocket socket;
    private volatile Thread thread;
    private volatile String error = "";
    private volatile boolean ready;

    AndroidAudioSender(List<Target> targets, int bitrateKbps) {
        this.targets = new ArrayList<>(targets);
        this.bitrateKbps = Math.max(16, Math.min(bitrateKbps, 256));
    }

    boolean isRunning() {
        return running.get();
    }

    boolean isReady() { return ready && running.get(); }

    String error() {
        return error;
    }

    void start() {
        if (!running.compareAndSet(false, true)) return;
        error = "";
        ready = false;
        thread = new Thread(this::run, "simpleoffice-android-audio-send");
        thread.start();
    }

    void stop() {
        running.set(false);
        DatagramSocket activeSocket = socket;
        if (activeSocket != null) activeSocket.close();
        Thread activeThread = thread;
        if (activeThread != null) activeThread.interrupt();
    }

    private void run() {
        DatagramSocket datagramSocket = null;
        String stage = "Das Empfängerziel konnte nicht aufgelöst werden.";
        try {
            List<ResolvedTarget> resolvedTargets = resolveTargets(targets);
            if (!running.get()) return;
            stage = "Die UDP-Verbindung konnte nicht vorbereitet werden.";
            datagramSocket = new DatagramSocket();
            socket = datagramSocket;
            if (!running.get()) return;
            stage = "Der Live-Stream wurde unterbrochen. Prüfe Mikrofon, WLAN und Empfänger.";
            DatagramSocket transport = datagramSocket;
            AndroidMicrophoneOpus.run(bitrateKbps, running::get, () -> ready = true,
                    new RtpOutput(transport, resolvedTargets)::send);
        } catch (AndroidMicrophoneOpus.CaptureFailure exception) {
            if (running.get()) error = exception.getMessage();
        } catch (SecurityException exception) {
            if (running.get()) error = "Mikrofonberechtigung fehlt oder wurde entzogen.";
        } catch (Exception exception) {
            if (running.get()) error = stage;
        } finally {
            ready = false;
            running.set(false);
            if (datagramSocket != null) datagramSocket.close();
            socket = null;
            thread = null;
        }
    }

    static final class RtpOutput {
        private final DatagramSocket socket;
        private final List<ResolvedTarget> targets;
        private final int ssrc;
        private int sequence;
        private boolean first = true;

        RtpOutput(DatagramSocket socket, List<ResolvedTarget> targets) {
            this.socket = socket;
            this.targets = targets;
            SecureRandom random = new SecureRandom();
            sequence = random.nextInt(0x10000);
            ssrc = random.nextInt();
        }

        boolean send(byte[] opus, long presentationTimeUs) throws Exception {
            long timestamp = (presentationTimeUs * SAMPLE_RATE / 1_000_000L) & 0xffffffffL;
            byte[] rtp = rtpPacket(opus, sequence++, timestamp, ssrc, first);
            first = false;
            for (ResolvedTarget target : targets) {
                socket.send(new DatagramPacket(rtp, rtp.length, target.address, target.port));
            }
            return true;
        }
    }

    private static List<ResolvedTarget> resolveTargets(List<Target> targets) throws Exception {
        List<ResolvedTarget> result = new ArrayList<>();
        for (Target target : targets) {
            result.add(new ResolvedTarget(InetAddress.getByName(target.host), target.port));
        }
        return result;
    }

    private static byte[] rtpPacket(byte[] payload, int sequence, long timestamp, int ssrc, boolean marker) {
        ByteBuffer packet = ByteBuffer.allocate(12 + payload.length).order(ByteOrder.BIG_ENDIAN);
        packet.put((byte) 0x80);
        packet.put((byte) ((marker ? 0x80 : 0) | RTP_PAYLOAD_TYPE));
        packet.putShort((short) sequence);
        packet.putInt((int) timestamp);
        packet.putInt(ssrc);
        packet.put(payload);
        return packet.array();
    }

}
