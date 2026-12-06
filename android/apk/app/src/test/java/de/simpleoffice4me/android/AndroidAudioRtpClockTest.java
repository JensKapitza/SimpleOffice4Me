package de.simpleoffice4me.android;

import static org.junit.Assert.assertArrayEquals;
import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNull;

import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.SocketAddress;
import java.nio.ByteBuffer;
import org.junit.Test;

public final class AndroidAudioRtpClockTest {
    private static final InetAddress LOOPBACK = InetAddress.getLoopbackAddress();
    private static final SocketAddress FIRST = new InetSocketAddress(LOOPBACK, 11001);
    private static final SocketAddress SECOND = new InetSocketAddress(LOOPBACK, 11002);

    @Test
    public void extendsWrappedTimestampWithoutReplayingDuplicateOrLatePackets() {
        var clock = new AndroidAudioRtpClock();
        int nearWrap = 0xfffffe20;
        assertEquals(new AndroidAudioRtpClock.Frame(0, false), clock.accept(FIRST, 1, nearWrap, 100));
        assertEquals(new AndroidAudioRtpClock.Frame(20000, false), clock.accept(FIRST, 1, 480, 120));
        assertNull(clock.accept(FIRST, 1, 480, 121));
        assertNull(clock.accept(FIRST, 1, nearWrap, 122));
        assertEquals(new AndroidAudioRtpClock.Frame(40000, false), clock.accept(FIRST, 1, 1440, 140));
    }

    @Test
    public void differentSsrcOnSameEndpointOnlyReplacesAnIdleStream() {
        var clock = new AndroidAudioRtpClock();
        assertEquals(new AndroidAudioRtpClock.Frame(0, false), clock.accept(FIRST, 8, 82000, 50));
        assertNull(clock.accept(FIRST, 9, 0, 1299));
        assertEquals(new AndroidAudioRtpClock.Frame(0, true), clock.accept(FIRST, 9, 960, 1300));
        assertEquals(new AndroidAudioRtpClock.Frame(20000, false), clock.accept(FIRST, 9, 1920, 1320));
        assertNull(clock.accept(FIRST, 8, 82960, 1321));
        assertNull(clock.accept(SECOND, 9, 2880, 1322));
    }

    @Test
    public void restartedSenderRecoversOnSameListeningSocketAfterIdle() throws Exception {
        var clock = new AndroidAudioRtpClock();
        try (var receiver = new DatagramSocket(0, LOOPBACK);
             var first = new DatagramSocket(0, LOOPBACK);
             var replacement = new DatagramSocket(0, LOOPBACK)) {
            receiver.setSoTimeout(2000);
            assertEquals(new AndroidAudioRtpClock.Frame(0, false),
                    transmit(clock, receiver, first, 11, 192000, 100));
            assertNull(transmit(clock, receiver, replacement, 12, 0, 110));
            assertEquals(new AndroidAudioRtpClock.Frame(20000, false),
                    transmit(clock, receiver, first, 11, 192960, 120));
            assertNull(transmit(clock, receiver, first, 11, 192960, 1330)); // Duplicate cannot extend lease.
            assertEquals(new AndroidAudioRtpClock.Frame(0, true),
                    transmit(clock, receiver, replacement, 12, 960, 1370));
            assertEquals(new AndroidAudioRtpClock.Frame(20000, false),
                    transmit(clock, receiver, replacement, 12, 1920, 1390));
            assertNull(transmit(clock, receiver, first, 11, 193920, 1391));
        }
    }

    private static AndroidAudioRtpClock.Frame transmit(AndroidAudioRtpClock clock, DatagramSocket receiver,
            DatagramSocket sender, int sourceId, int timestamp, long arrival) throws Exception {
        byte[] fixture = ByteBuffer.allocate(15).put((byte) 0x80)
                .put((byte) AndroidAudioSender.RTP_PAYLOAD_TYPE).putShort((short) 2)
                .putInt(timestamp).putInt(sourceId).put(new byte[]{1, 2, 3}).array();
        sender.send(new DatagramPacket(fixture, fixture.length, receiver.getLocalSocketAddress()));
        var received = new DatagramPacket(new byte[64], 5, 59);
        receiver.receive(received);
        var parsed = AndroidAudioReceiver.parseRtp(received.getData(), received.getOffset(), received.getLength());
        assertEquals(sourceId, parsed.ssrc());
        assertEquals(timestamp, parsed.timestamp());
        assertArrayEquals(new byte[]{1, 2, 3}, parsed.data());
        return clock.accept(received.getSocketAddress(), parsed.ssrc(), parsed.timestamp(), arrival);
    }
}
