package de.simpleoffice4me.android;

import android.media.AudioDeviceInfo;
import android.media.AudioFormat;
import android.media.AudioManager;
import android.media.AudioTrack;
import android.media.MediaCodec;
import android.media.MediaFormat;
import android.os.SystemClock;

import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.SocketTimeoutException;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.atomic.AtomicBoolean;

/** Receives RTP/Opus over UDP and plays it through the Android system output. */
final class AndroidAudioReceiver {
    private static final int SAMPLE_RATE = AndroidAudioSender.SAMPLE_RATE;
    private static final int CHANNELS = AndroidAudioSender.CHANNELS;
    private static final int RTP_PAYLOAD_TYPE = AndroidAudioSender.RTP_PAYLOAD_TYPE;
    private static final int STEREO_FRAME_BYTES = 960 * CHANNELS * 2;

    record RtpPayload(byte[] data, int timestamp, int ssrc) {}

    private final AtomicBoolean running = new AtomicBoolean(false);
    private final int port;
    private volatile DatagramSocket socket;
    private volatile Thread thread;
    private volatile String error = "";
    private volatile boolean ready;
    private volatile long lastPacketAt;
    private volatile long lastDecodedAt;
    private volatile long lastOutputAt;
    private volatile String outputRoute = "";
    private long routeCheckedAt; // Owned by the receive worker while running.

    AndroidAudioReceiver(int port) {
        this.port = port;
    }

    int port() {
        return port;
    }

    boolean isRunning() {
        return running.get();
    }

    boolean isReady() { return ready && running.get(); }

    boolean isReceiving() { return recent(lastPacketAt); }

    boolean isDecoding() { return recent(lastDecodedAt); }

    boolean hasOutput() { return recent(lastOutputAt); }

    String outputRoute() { return outputRoute; }

    private boolean recent(long at) {
        return isReady() && at > 0 && SystemClock.elapsedRealtime() - at < 2500;
    }

    String error() {
        return error;
    }

    void start() {
        if (!running.compareAndSet(false, true)) return;
        error = "";
        ready = false;
        lastPacketAt = 0;
        lastDecodedAt = 0;
        lastOutputAt = 0;
        outputRoute = "";
        routeCheckedAt = 0;
        thread = new Thread(this::run, "simpleoffice-android-audio-receive");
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
        Decoder decoder = new Decoder();
        AudioTrack track = null;
        DatagramSocket datagramSocket = null;
        String stage = "Der Android-Opus-Decoder konnte nicht starten.";
        try {
            decoder.open();
            stage = "Die Android-Audioausgabe konnte nicht geöffnet werden.";
            track = createTrack();
            if (!running.get()) return;
            stage = "Der RTP-Port ist nicht verfügbar. Stoppe einen vorhandenen Empfänger oder wähle einen anderen Port.";
            datagramSocket = new DatagramSocket(port);
            datagramSocket.setSoTimeout(200);
            socket = datagramSocket;
            if (!running.get()) return;
            ready = true;
            stage = "Der Audioempfang wurde unterbrochen. Prüfe den Sender und die Android-Audioausgabe.";
            receive(decoder, track, datagramSocket);
        } catch (OutputFailure detached) {
            if (running.get()) error = "Die Android-Audioausgabe nimmt keine Audiodaten an. Prüfe das Ausgabegerät.";
        } catch (Exception exception) {
            if (running.get()) error = stage;
        } finally {
            ready = false;
            running.set(false);
            if (datagramSocket != null) datagramSocket.close();
            decoder.close();
            if (track != null) {
                try { track.stop(); } catch (IllegalStateException ignored) { }
                track.release();
            }
            socket = null;
            thread = null;
        }
    }

    private static MediaCodec createDecoder() throws Exception {
        MediaFormat format = MediaFormat.createAudioFormat(
                MediaFormat.MIMETYPE_AUDIO_OPUS, SAMPLE_RATE, CHANNELS);
        format.setByteBuffer("csd-0", opusHead());
        format.setByteBuffer("csd-1", nativeLong(0));
        format.setByteBuffer("csd-2", nativeLong(80_000_000L));
        MediaCodec decoder = MediaCodec.createDecoderByType(MediaFormat.MIMETYPE_AUDIO_OPUS);
        try {
            decoder.configure(format, null, null, 0);
            decoder.start();
            return decoder;
        } catch (RuntimeException error) {
            decoder.release();
            throw error;
        }
    }

    private static AudioTrack createTrack() {
        int minBuffer = AudioTrack.getMinBufferSize(
                SAMPLE_RATE, AudioFormat.CHANNEL_OUT_STEREO, AudioFormat.ENCODING_PCM_16BIT);
        if (minBuffer <= 0) throw new IllegalStateException("audio-track-buffer");
        AudioTrack track = new AudioTrack(
                AudioManager.STREAM_MUSIC,
                SAMPLE_RATE,
                AudioFormat.CHANNEL_OUT_STEREO,
                AudioFormat.ENCODING_PCM_16BIT,
                Math.max(minBuffer, STEREO_FRAME_BYTES * 4),
                AudioTrack.MODE_STREAM);
        if (track.getState() != AudioTrack.STATE_INITIALIZED) {
            track.release();
            throw new IllegalStateException("audio-track-init");
        }
        track.play();
        return track;
    }

    private void receive(Decoder decoder, AudioTrack track, DatagramSocket datagramSocket) throws Exception {
        byte[] packetBuffer = new byte[4096];
        MediaCodec.BufferInfo info = new MediaCodec.BufferInfo();
        AndroidAudioRtpClock clock = new AndroidAudioRtpClock();

        while (running.get() && !Thread.currentThread().isInterrupted()) {
            try {
                DatagramPacket datagram = new DatagramPacket(packetBuffer, packetBuffer.length);
                datagramSocket.receive(datagram);
                RtpPayload payload = parseRtp(datagram.getData(), datagram.getOffset(), datagram.getLength());
                if (payload != null) {
                    long now = SystemClock.elapsedRealtime();
                    var frame = clock.accept(datagram.getSocketAddress(), payload.ssrc(), payload.timestamp(), now);
                    if (frame != null) {
                        if (frame.sourceChanged()) restartOutput(decoder, track);
                        lastPacketAt = now;
                        queueDecoder(decoder.codec, payload.data(), frame.presentationTimeUs());
                    }
                }
            } catch (SocketTimeoutException ignored) {
            }
            drainDecoder(decoder.codec, track, info);
        }
    }

    private void restartOutput(Decoder decoder, AudioTrack track) throws Exception {
        lastDecodedAt = 0;
        lastOutputAt = 0;
        outputRoute = "";
        routeCheckedAt = 0;
        track.pause();
        track.flush();
        decoder.open();
        track.play();
    }

    private static final class Decoder {
        private MediaCodec codec;

        void open() throws Exception {
            close();
            codec = createDecoder();
        }

        void close() {
            MediaCodec previous = codec;
            codec = null;
            stopCodec(previous);
        }
    }

    private static void queueDecoder(MediaCodec decoder, byte[] payload, long ptsUs) {
        int inputIndex = decoder.dequeueInputBuffer(10000);
        if (inputIndex < 0) return;
        ByteBuffer input = decoder.getInputBuffer(inputIndex);
        if (input == null || input.capacity() < payload.length) {
            decoder.queueInputBuffer(inputIndex, 0, 0, ptsUs, 0);
            return;
        }
        input.clear();
        input.put(payload);
        decoder.queueInputBuffer(inputIndex, 0, payload.length, ptsUs, 0);
    }

    private void drainDecoder(MediaCodec decoder, AudioTrack track, MediaCodec.BufferInfo info) {
        int outputIndex;
        while (running.get() && (outputIndex = decoder.dequeueOutputBuffer(info, 0)) >= 0) {
            try {
                ByteBuffer output = decoder.getOutputBuffer(outputIndex);
                if (output == null || info.size <= 0 || (info.flags & MediaCodec.BUFFER_FLAG_CODEC_CONFIG) != 0) continue;
                byte[] pcm = new byte[info.size];
                output.position(info.offset);
                output.limit(info.offset + info.size);
                output.get(pcm);
                lastDecodedAt = SystemClock.elapsedRealtime();
                if (writePcm(track, pcm)) {
                    long now = SystemClock.elapsedRealtime();
                    if (routeCheckedAt == 0 || now - routeCheckedAt >= 1000) {
                        outputRoute = routeLabel(track.getRoutedDevice());
                        routeCheckedAt = now;
                    }
                    lastOutputAt = now;
                }
            } finally {
                decoder.releaseOutputBuffer(outputIndex, false);
            }
        }
    }

    private boolean writePcm(AudioTrack track, byte[] pcm) {
        try {
            return AndroidAudioPcmOutput.writeFully(pcm,
                    (bytes, offset, size) -> track.write(bytes, offset, size, AudioTrack.WRITE_BLOCKING),
                    running::get);
        } catch (IllegalStateException | IllegalArgumentException failed) {
            throw new OutputFailure(failed);
        }
    }

    private static String routeLabel(AudioDeviceInfo device) {
        if (device == null) return "";
        return switch (device.getType()) {
            case AudioDeviceInfo.TYPE_BUILTIN_SPEAKER, AudioDeviceInfo.TYPE_BUILTIN_SPEAKER_SAFE -> "Lautsprecher";
            case AudioDeviceInfo.TYPE_BUILTIN_EARPIECE -> "Hörmuschel";
            case AudioDeviceInfo.TYPE_WIRED_HEADSET, AudioDeviceInfo.TYPE_WIRED_HEADPHONES -> "Kopfhörer (Kabel)";
            case AudioDeviceInfo.TYPE_BLUETOOTH_A2DP, AudioDeviceInfo.TYPE_BLUETOOTH_SCO,
                    AudioDeviceInfo.TYPE_BLE_HEADSET, AudioDeviceInfo.TYPE_BLE_SPEAKER -> "Bluetooth";
            case AudioDeviceInfo.TYPE_USB_DEVICE, AudioDeviceInfo.TYPE_USB_HEADSET,
                    AudioDeviceInfo.TYPE_USB_ACCESSORY -> "USB-Audio";
            case AudioDeviceInfo.TYPE_HDMI, AudioDeviceInfo.TYPE_HDMI_ARC, AudioDeviceInfo.TYPE_HDMI_EARC -> "HDMI";
            default -> "Android-Audiogerät";
        };
    }

    private static final class OutputFailure extends RuntimeException {
        OutputFailure(RuntimeException cause) { super(cause); }
    }

    static RtpPayload parseRtp(byte[] packet, int offset, int length) {
        if (length < 12 || (packet[offset] & 0xc0) != 0x80) return null;
        if ((packet[offset + 1] & 0x7f) != RTP_PAYLOAD_TYPE) return null;
        int header = 12 + (packet[offset] & 0x0f) * 4;
        if (header > length) return null;
        if ((packet[offset] & 0x10) != 0) {
            if (header + 4 > length) return null;
            int words = ((packet[offset + header + 2] & 0xff) << 8)
                    | (packet[offset + header + 3] & 0xff);
            header += 4 + words * 4;
            if (header > length) return null;
        }
        int payloadLength = length - header;
        if ((packet[offset] & 0x20) != 0) {
            int padding = packet[offset + length - 1] & 0xff;
            if (padding < 1 || padding > payloadLength) return null;
            payloadLength -= padding;
        }
        if (payloadLength <= 0) return null;
        int timestamp = networkInt(packet, offset + 4);
        int ssrc = networkInt(packet, offset + 8);
        byte[] payload = new byte[payloadLength];
        System.arraycopy(packet, offset + header, payload, 0, payloadLength);
        return new RtpPayload(payload, timestamp, ssrc);
    }

    private static int networkInt(byte[] bytes, int offset) {
        return ((bytes[offset] & 0xff) << 24) | ((bytes[offset + 1] & 0xff) << 16)
                | ((bytes[offset + 2] & 0xff) << 8) | (bytes[offset + 3] & 0xff);
    }

    private static ByteBuffer opusHead() {
        ByteBuffer buffer = ByteBuffer.allocate(19).order(ByteOrder.LITTLE_ENDIAN);
        buffer.put("OpusHead".getBytes(StandardCharsets.US_ASCII));
        buffer.put((byte) 1).put((byte) CHANNELS).putShort((short) 0);
        buffer.putInt(SAMPLE_RATE).putShort((short) 0).put((byte) 0);
        buffer.flip();
        return buffer;
    }

    private static ByteBuffer nativeLong(long value) {
        ByteBuffer buffer = ByteBuffer.allocate(8).order(ByteOrder.nativeOrder());
        buffer.putLong(value);
        buffer.flip();
        return buffer;
    }

    private static void stopCodec(MediaCodec codec) {
        if (codec == null) return;
        try { codec.stop(); } catch (IllegalStateException ignored) { }
        codec.release();
    }
}
