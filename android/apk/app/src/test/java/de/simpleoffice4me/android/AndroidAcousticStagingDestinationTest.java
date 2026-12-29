package de.simpleoffice4me.android;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.Arrays;
import java.util.HexFormat;
import org.junit.Test;

public class AndroidAcousticStagingDestinationTest {
    private static void check(boolean value, String message) {
        if (!value) throw new AssertionError(message);
    }

    private static AndroidAcousticStaging.Entry entry(Path path, byte[] original) throws Exception {
        String hash = HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(original));
        return new AndroidAcousticStaging.Entry("test", "image/png", original.length, hash, path.toFile());
    }

    @Test
    public void corruptSpoolDoesNotOpenDestination() throws Exception {
        Path path = Files.createTempFile("acoustic-destination", ".part");
        try {
            byte[] original = new byte[AndroidAcousticStaging.CHUNK + 1];
            AndroidAcousticStaging.Entry entry = entry(path, original);
            for (byte[] corrupt : new byte[][]{Arrays.copyOf(original, original.length - 1), original.clone()}) {
                if (corrupt.length == original.length) corrupt[0] = 1;
                Files.write(path, corrupt);
                boolean[] opened = {false};
                try {
                    entry.saveTo(() -> { opened[0] = true; return new ByteArrayOutputStream(); });
                    throw new AssertionError("corrupt spool accepted");
                } catch (IOException expected) { }
                check(!opened[0], "provider opened before spool verification");
            }
        } finally { Files.deleteIfExists(path); }
    }

    @Test
    public void validSpoolOpensOnceAndClosesDestination() throws Exception {
        Path path = Files.createTempFile("acoustic-destination", ".part");
        try {
            byte[] original = new byte[AndroidAcousticStaging.CHUNK + 1];
            original[0] = 7;
            Files.write(path, original);
            int[] opened = {0}, closed = {0};
            ByteArrayOutputStream destination = new ByteArrayOutputStream() {
                @Override public void close() { closed[0]++; }
            };
            entry(path, original).saveTo(() -> { opened[0]++; return destination; });
            check(opened[0] == 1 && closed[0] == 1, "provider lifecycle");
            check(Arrays.equals(original, destination.toByteArray()), "exact destination bytes");
        } finally { Files.deleteIfExists(path); }
    }

    @Test
    public void destinationClosesWhenCopyFails() throws Exception {
        Path path = Files.createTempFile("acoustic-destination", ".part");
        try {
            byte[] original = new byte[AndroidAcousticStaging.CHUNK + 1];
            Files.write(path, original);
            boolean[] closed = {false};
            try {
                entry(path, original).saveTo(() -> new java.io.OutputStream() {
                    @Override public void write(int value) throws IOException { throw new IOException("write failed"); }
                    @Override public void close() { closed[0] = true; }
                });
                throw new AssertionError("failed copy accepted");
            } catch (IOException expected) { }
            check(closed[0], "failed provider not closed");
        } finally { Files.deleteIfExists(path); }
    }
}
