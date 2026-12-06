package de.simpleoffice4me.android;

import static org.junit.Assert.assertArrayEquals;
import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertTrue;

import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.InetAddress;
import java.nio.ByteBuffer;
import java.util.Arrays;
import java.util.List;

import org.junit.Test;

public final class AndroidAudioSenderTransportTest {
    @Test public void manualRtpKeepsHeadersAndOpusAcrossTwoReceivers() throws Exception {
        InetAddress local = InetAddress.getLoopbackAddress();
        try (DatagramSocket first = new DatagramSocket(0, local);
             DatagramSocket second = new DatagramSocket(0, local);
             DatagramSocket outgoing = new DatagramSocket(0, local)) {
            first.setSoTimeout(1000);
            second.setSoTimeout(1000);
            AndroidAudioSender.RtpOutput transport = new AndroidAudioSender.RtpOutput(outgoing, List.of(
                    new AndroidAudioSender.ResolvedTarget(local, first.getLocalPort()),
                    new AndroidAudioSender.ResolvedTarget(local, second.getLocalPort())));
            byte[] opus = {(byte) 0xf8, (byte) 0xff, (byte) 0xfe};
            assertTrue(transport.send(opus, 20_000));
            assertTrue(transport.send(opus, 40_000));
            byte[] a = receive(first), b = receive(first);
            assertArrayEquals(a, receive(second));
            assertArrayEquals(b, receive(second));
            assertEquals(0x80, Byte.toUnsignedInt(a[0]));
            assertEquals(0x80 | 111, Byte.toUnsignedInt(a[1]));
            assertEquals(111, Byte.toUnsignedInt(b[1]));
            ByteBuffer start = ByteBuffer.wrap(a), next = ByteBuffer.wrap(b);
            assertEquals((Short.toUnsignedInt(start.getShort(2)) + 1) & 0xffff,
                    Short.toUnsignedInt(next.getShort(2)));
            assertEquals(960, start.getInt(4));
            assertEquals(1920, next.getInt(4));
            assertEquals(start.getInt(8), next.getInt(8));
            assertArrayEquals(opus, Arrays.copyOfRange(a, 12, a.length));
            assertArrayEquals(opus, Arrays.copyOfRange(b, 12, b.length));
        }
    }

    private static byte[] receive(DatagramSocket socket) throws Exception {
        DatagramPacket packet = new DatagramPacket(new byte[64], 64);
        socket.receive(packet);
        return Arrays.copyOf(packet.getData(), packet.getLength());
    }
}
