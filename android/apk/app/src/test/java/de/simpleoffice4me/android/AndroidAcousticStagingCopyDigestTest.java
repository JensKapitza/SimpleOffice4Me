package de.simpleoffice4me.android;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.RandomAccessFile;
import java.nio.file.Files;
import java.security.MessageDigest;
import java.util.Arrays;
import java.util.HexFormat;
import org.junit.Test;

public class AndroidAcousticStagingCopyDigestTest {
    @Test
    public void equalLengthCorruptionAtStartWritesNoBytes() throws Exception {
        verifyCorruption(0);
    }

    @Test
    public void equalLengthCorruptionAtEndWritesNoBytes() throws Exception {
        verifyCorruption(AndroidAcousticStaging.CHUNK);
    }

    private static void verifyCorruption(int offset) throws Exception {
        byte[] bytes = new byte[AndroidAcousticStaging.CHUNK + 1];
        var path = Files.createTempFile("acoustic-copy-digest-", ".part");
        try {
            Files.write(path, bytes);
            String hash = HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes));
            var entry = new AndroidAcousticStaging.Entry("test", "image/png", bytes.length, hash, path.toFile());
            var destination = new ByteArrayOutputStream();
            entry.copyTo(destination);
            if (!Arrays.equals(bytes, destination.toByteArray())) throw new AssertionError("valid copy failed");
            destination.reset();
            try (var file = new RandomAccessFile(path.toFile(), "rw")) {
                file.seek(offset);
                file.write(1);
            }
            try {
                entry.copyTo(destination);
                throw new AssertionError("corrupted spool accepted");
            } catch (IOException expected) {
                if (destination.size() != 0) throw new AssertionError("partial bytes written before rejecting digest");
            }
        } finally {
            Files.deleteIfExists(path);
        }
    }
}
