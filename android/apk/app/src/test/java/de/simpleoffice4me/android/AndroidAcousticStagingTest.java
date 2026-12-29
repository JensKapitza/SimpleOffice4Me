package de.simpleoffice4me.android;

import java.io.File;
import java.io.FileInputStream;
import java.io.OutputStream;
import java.io.IOException;
import java.nio.file.Files;
import java.security.MessageDigest;
import java.util.Arrays;
import org.junit.Test;

public class AndroidAcousticStagingTest {
    private static final int CHUNK = 16 * 1024;
    private static final byte[] PNG = {(byte) 137, 80, 78, 71, 13, 10, 26, 10};

    private static void check(boolean value, String message) {
        if (!value) throw new AssertionError(message);
    }

    private static byte[] block(int offset, int length) {
        byte[] bytes = new byte[length];
        Arrays.fill(bytes, (byte) (offset / CHUNK));
        if (offset == 0) System.arraycopy(PNG, 0, bytes, 0, PNG.length);
        return bytes;
    }

    private static String hash(int size) throws Exception {
        MessageDigest sha = MessageDigest.getInstance("SHA-256");
        for (int at = 0; at < size; at += CHUNK) sha.update(block(at, Math.min(CHUNK, size - at)));
        return java.util.HexFormat.of().formatHex(sha.digest());
    }

    private static void empty(File dir) {
        check(dir.list().length == 0, "private spool should be empty");
    }

    @Test
    public void preservesExactBytesAtOneTenAndHundredMiB() throws Exception {
        File dir = Files.createTempDirectory("acoustic-stage-test").toFile();
        try {
            for (int size : new int[]{CHUNK + 1, 1024 * 1024, 10 * 1024 * 1024, 100 * 1024 * 1024}) {
                AndroidAcousticStaging spool = new AndroidAcousticStaging(dir);
                String expected = hash(size), id = spool.begin("image/png", size, expected);
                check(!id.isEmpty(), "begin");
                check(spool.claim(id) == null, "not ready");
                check(spool.begin("image/png", size, expected).isEmpty(), "single lease");
                for (int at = 0; at < size; at += CHUNK) {
                    check(spool.append(id, at, block(at, Math.min(CHUNK, size - at))), "append");
                }
                check(spool.complete(id), "complete");
                AndroidAcousticStaging.Entry entry = spool.claim(id);
                check(entry != null && entry.file.length() == size, "exact size");
                check(spool.claim(id) == null, "claim once");
                spool.cancelUnclaimed();
                check(entry.file.isFile(), "claimed spool must survive until picker/write ends");
                MessageDigest sha = MessageDigest.getInstance("SHA-256");
                try (FileInputStream in = new FileInputStream(entry.file)) {
                    byte[] buf = new byte[CHUNK];
                    for (int n; (n = in.read(buf)) != -1;) sha.update(buf, 0, n);
                }
                check(expected.equals(java.util.HexFormat.of().formatHex(sha.digest())), "actual file digest");
                MessageDigest copied = MessageDigest.getInstance("SHA-256");
                entry.copyTo(new java.security.DigestOutputStream(OutputStream.nullOutputStream(), copied));
                check(expected.equals(java.util.HexFormat.of().formatHex(copied.digest())), "destination digest");
                spool.release(id);
                empty(dir);
            }
        } finally { dir.delete(); }
    }

    @Test
    public void rejectsWrongSizeTypeHashOffsetAndTruncation() throws Exception {
        File dir = Files.createTempDirectory("acoustic-stage-invalid").toFile();
        try {
            AndroidAcousticStaging spool = new AndroidAcousticStaging(dir);
            int size = CHUNK + 1;
            String hash = hash(size);
            check(spool.begin("image/png", CHUNK, hash).isEmpty(), "small bridge remains separate");
            check(spool.begin("image/png", AndroidAcousticStaging.MAX_BYTES + 1, hash).isEmpty(), "maximum");
            check(spool.begin("text/html", size, hash).isEmpty(), "MIME");
            check(spool.begin("image/png", size, "bad").isEmpty(), "digest syntax");
            String id = spool.begin("image/png", size, hash);
            check(!spool.append("other", 0, block(0, CHUNK)), "foreign session");
            check(spool.append(id, 0, block(0, CHUNK)), "valid session retained");
            check(!spool.append(id, 0, block(0, CHUNK)), "duplicate offset");
            empty(dir);
            id = spool.begin("image/png", size, hash);
            check(!spool.append(id, 0, new byte[CHUNK]), "wrong signature");
            empty(dir);
            id = spool.begin("image/png", size, hash);
            check(spool.append(id, 0, block(0, CHUNK)), "first chunk");
            check(!spool.complete(id), "truncated");
            empty(dir);
            id = spool.begin("image/png", size, "0".repeat(64));
            check(spool.append(id, 0, block(0, CHUNK)), "first chunk");
            check(spool.append(id, CHUNK, block(CHUNK, 1)), "last chunk");
            check(!spool.complete(id) && spool.claim(id) == null, "digest mismatch");
            empty(dir);
            id = spool.begin("image/png", size, hash);
            spool.cancel(id);
            empty(dir);
            check(!spool.append(id, 0, block(0, CHUNK)), "cancelled id");
        } finally { dir.delete(); }
    }

    @Test
    public void cleanupAndDestinationFailuresNeverValidateIncompleteCopies() throws Exception {
        File dir = Files.createTempDirectory("acoustic-stage-cleanup").toFile();
        try {
            File stale = File.createTempFile("acoustic-save-", ".part", dir);
            AndroidAcousticStaging spool = new AndroidAcousticStaging(dir);
            check(!stale.exists(), "stale spool cleanup");
            int size = CHUNK + 1;
            String id = spool.begin("image/png", size, hash(size));
            check(spool.append(id, 0, block(0, CHUNK)), "first chunk");
            new AndroidAcousticStaging(dir); // An overlapping activity must not delete live data.
            check(dir.list().length == 1, "live spool kept");
            check(spool.append(id, CHUNK, block(CHUNK, 1)) && spool.complete(id), "complete");
            AndroidAcousticStaging.Entry entry = spool.claim(id);
            try {
                entry.copyTo(new OutputStream() {
                    @Override public void write(int value) throws IOException { throw new IOException("destination failed"); }
                });
                throw new AssertionError("destination failure must propagate");
            } catch (IOException expected) { }
            try (java.io.RandomAccessFile file = new java.io.RandomAccessFile(entry.file, "rw")) {
                file.setLength(size - 1);
            }
            try {
                entry.copyTo(OutputStream.nullOutputStream());
                throw new AssertionError("changed private file must be rejected");
            } catch (IOException expected) { }
            spool.close();
            empty(dir);
        } finally { dir.delete(); }
    }

    public static void main(String[] args) throws Exception {
        AndroidAcousticStagingTest tests = new AndroidAcousticStagingTest();
        tests.preservesExactBytesAtOneTenAndHundredMiB();
        tests.rejectsWrongSizeTypeHashOffsetAndTruncation();
        tests.cleanupAndDestinationFailuresNeverValidateIncompleteCopies();
        System.out.println("3 staging tests passed");
    }
}
