package de.simpleoffice4me.android;

import java.io.File;
import java.io.IOException;
import java.io.OutputStream;
import java.nio.file.Files;
import java.security.MessageDigest;
import java.util.HexFormat;
import org.junit.Test;

public class AndroidAcousticStagingInterruptTest {
    @Test
    public void interruptedFinalWriteCannotReportSuccess() throws Exception {
        verifyInterruptedCopy(false);
    }

    @Test
    public void interruptedFlushCannotReportSuccess() throws Exception {
        verifyInterruptedCopy(true);
    }

    private static void verifyInterruptedCopy(boolean duringFlush) throws Exception {
        byte[] bytes = new byte[AndroidAcousticStaging.CHUNK + 1];
        File file = Files.createTempFile("acoustic-interrupt-", ".part").toFile();
        try {
            Files.write(file.toPath(), bytes);
            String hash = HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes));
            var entry = new AndroidAcousticStaging.Entry("test", "image/png", bytes.length, hash, file);
            int[] written = {0};
            boolean[] flushed = {false};
            try {
                entry.copyTo(new OutputStream() {
                    @Override public void write(int value) { throw new AssertionError("expected chunk write"); }
                    @Override public void write(byte[] data, int offset, int length) {
                        written[0] += length;
                        if (!duringFlush && written[0] == bytes.length) Thread.currentThread().interrupt();
                    }
                    @Override public void flush() {
                        flushed[0] = true;
                        if (duringFlush) Thread.currentThread().interrupt();
                    }
                });
                throw new AssertionError("interrupted copy reported success");
            } catch (IOException expected) {
                if (!Thread.currentThread().isInterrupted()) throw new AssertionError("interrupt lost");
                if (written[0] != bytes.length || flushed[0] != duringFlush) throw new AssertionError("wrong abort boundary");
            }
        } finally {
            Thread.interrupted();
            Files.deleteIfExists(file.toPath());
        }
    }
}
