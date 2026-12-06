package de.simpleoffice4me.android;

import android.Manifest;
import android.content.Context;
import android.content.pm.PackageManager;
import android.os.SystemClock;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.InetAddress;
import java.nio.ByteBuffer;
import java.util.function.BooleanSupplier;

/** AVD-only acceptance: packaged RTP receiver, native Opus and AudioTrack, no microphone. */
final class AndroidAudioRtpAcceptance {
    // Mono 440 Hz sine converted to stereo, 48 kHz, Opus 16 kbit/s CBR by FFmpeg.
    private static final String[] TONE = {
        "789a532bb0671994584d6a0f26f065509b624b8b0a039a11e9a5688147a5ce5d516e9cf1efa8e282",
        "789ba35f759cfc459e721d2b98b2fbb4db90088d5ea1db6a1afb6a4df4791c272c9973086991c662",
        "789b712a2f80d987c59877b80dc9179b076251324b228b11a2fbc289ec1155307507ada9cb4b1c8d",
        "789b508c9a97bfaab34faabc70c20cddf3550293f62cef5dc1f3aeea2130084283620b74d8fbe24b",
    };

    private AndroidAudioRtpAcceptance() {}

    static void verify(Context context) throws Exception {
        require(context.checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED,
                "Audio acceptance requires an ungranted microphone permission");
        InetAddress loopback = InetAddress.getByAddress(new byte[]{127, 0, 0, 1});
        int port;
        try (var reservation = new DatagramSocket(0, loopback)) {
            port = reservation.getLocalPort();
        }

        var receiver = new AndroidAudioReceiver(port);
        receiver.start();
        try (var original = new DatagramSocket(0, loopback);
             var restarted = new DatagramSocket(0, loopback)) {
            await(receiver::isReady, receiver, "Receiver did not open the native codec, playback and socket");
            playTone(original, loopback, port, 41, 96_000, receiver, "First stream");
            await(() -> !receiver.hasOutput() && !receiver.isDecoding() && !receiver.isReceiving(),
                    receiver, "Old stream diagnostics did not expire");
            playTone(restarted, loopback, port, 42, 0, receiver, "Restarted stream");
        } finally {
            receiver.stop();
        }
    }

    private static void playTone(DatagramSocket sender, InetAddress target, int port, int ssrc,
                                 int startTimestamp, AndroidAudioReceiver receiver, String label) throws Exception {
        byte[][] payloads = tonePayloads();
        for (int frame = 0; frame < 60 && !receiver.hasOutput(); frame++) {
            byte[] data = payloads[frame % payloads.length];
            byte[] packet = ByteBuffer.allocate(12 + data.length)
                    .put((byte) 0x80).put((byte) (AndroidAudioSender.RTP_PAYLOAD_TYPE | (frame == 0 ? 0x80 : 0)))
                    .putShort((short) frame).putInt(startTimestamp + 960 * frame).putInt(ssrc).put(data).array();
            sender.send(new DatagramPacket(packet, packet.length, target, port));
            SystemClock.sleep(20);
        }
        await(() -> receiver.isReceiving() && receiver.isDecoding() && receiver.hasOutput(),
                receiver, label + ": RTP, Opus decode or PCM output missing");
    }

    static byte[][] tonePayloads() {
        byte[][] payloads = new byte[TONE.length][];
        for (int i = 0; i < payloads.length; i++) payloads[i] = decodeHex(TONE[i]);
        return payloads;
    }

    private static byte[] decodeHex(String hex) {
        byte[] bytes = new byte[hex.length() / 2];
        for (int i = 0; i < bytes.length; i++) {
            bytes[i] = (byte) Integer.parseInt(hex.substring(2 * i, 2 * i + 2), 16);
        }
        return bytes;
    }

    private static void await(BooleanSupplier done, AndroidAudioReceiver receiver, String failure) {
        long end = SystemClock.elapsedRealtime() + 6000;
        while (receiver.isRunning() && SystemClock.elapsedRealtime() < end) {
            if (done.getAsBoolean()) return;
            SystemClock.sleep(25);
        }
        throw new AssertionError(failure);
    }

    private static void require(boolean valid, String failure) {
        if (!valid) throw new AssertionError(failure);
    }
}
