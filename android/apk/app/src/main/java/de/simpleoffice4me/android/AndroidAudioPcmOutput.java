package de.simpleoffice4me.android;

import java.util.function.BooleanSupplier;

/** Check the number of bytes accepted by the output, including partial blocking writes. */
final class AndroidAudioPcmOutput {
    interface Sink {
        int write(byte[] pcm, int offset, int count);
    }

    private AndroidAudioPcmOutput() {}

    static boolean writeFully(byte[] pcm, Sink sink, BooleanSupplier running) {
        for (int offset = 0; offset < pcm.length; ) {
            if (!running.getAsBoolean()) return false;
            int remaining = pcm.length - offset;
            int count = sink.write(pcm, offset, remaining);
            if (!running.getAsBoolean()) return false;
            if (count <= 0 || count > remaining) throw new IllegalStateException("PCM write incomplete");
            offset += count;
        }
        return pcm.length > 0;
    }
}
