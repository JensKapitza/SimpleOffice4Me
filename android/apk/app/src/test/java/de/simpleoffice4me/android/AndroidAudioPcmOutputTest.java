package de.simpleoffice4me.android;

import static org.junit.Assert.assertArrayEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertThrows;
import static org.junit.Assert.assertTrue;

import java.io.ByteArrayOutputStream;
import java.util.concurrent.atomic.AtomicBoolean;

import org.junit.Test;

public final class AndroidAudioPcmOutputTest {
    @Test
    public void partialWritesDeliverEachByteExactlyOnce() {
        byte[] pcm = {1, 2, 3, 4};
        ByteArrayOutputStream output = new ByteArrayOutputStream();
        assertTrue(AndroidAudioPcmOutput.writeFully(pcm, (data, offset, count) -> {
            int accepted = Math.min(2, count);
            output.write(data, offset, accepted);
            return accepted;
        }, () -> true));
        assertArrayEquals(pcm, output.toByteArray());
    }

    @Test
    public void failureAfterPartialOutputCannotClaimSuccess() {
        for (int result : new int[]{0, -6, 9}) {
            assertThrows(IllegalStateException.class, () -> AndroidAudioPcmOutput.writeFully(
                    new byte[4], (data, offset, count) -> offset == 0 ? 2 : result, () -> true));
        }
    }

    @Test
    public void explicitStopCancelsPartialOutput() {
        AtomicBoolean running = new AtomicBoolean(true);
        assertFalse(AndroidAudioPcmOutput.writeFully(new byte[4], (data, offset, count) -> {
            running.set(false);
            return 2;
        }, running::get));
    }
}
