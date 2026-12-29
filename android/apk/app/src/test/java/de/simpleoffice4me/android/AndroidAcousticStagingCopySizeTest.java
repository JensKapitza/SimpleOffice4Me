package de.simpleoffice4me.android;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.RandomAccessFile;
import java.nio.file.Files;
import java.security.MessageDigest;
import java.util.HexFormat;
import org.junit.Test;

public class AndroidAcousticStagingCopySizeTest {
    @Test
    public void truncatedSpoolWritesNoBytes() throws Exception {
        verifyChangedLength(-1);
    }

    @Test
    public void extendedSpoolWritesNoBytes() throws Exception {
        verifyChangedLength(1);
    }

    private static void verifyChangedLength(int delta) throws Exception {
        byte[] bytes = new byte[AndroidAcousticStaging.CHUNK + 1];
        var path = Files.createTempFile("acoustic-copy-size-", ".part");
        try {
            Files.write(path, bytes);
            String hash = HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes));
            var entry = new AndroidAcousticStaging.Entry("test", "image/png", bytes.length, hash, path.toFile());
            var destination = new ByteArrayOutputStream();
            entry.copyTo(destination);
            if (destination.size() != bytes.length) throw new AssertionError("valid copy failed");
            destination.reset();
            try (var file = new RandomAccessFile(path.toFile(), "rw")) {
                file.setLength(bytes.length + delta);
            }
            try {
                entry.copyTo(destination);
                throw new AssertionError("changed length accepted");
            } catch (IOException expected) {
                if (destination.size() != 0) throw new AssertionError("partial bytes written before rejecting size");
            }
        } finally {
            Files.deleteIfExists(path);
        }
    }
}
