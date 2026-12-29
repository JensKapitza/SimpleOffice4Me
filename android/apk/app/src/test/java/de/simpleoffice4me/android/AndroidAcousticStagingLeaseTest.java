package de.simpleoffice4me.android;

import java.io.File;
import java.nio.file.Files;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.Test;

public class AndroidAcousticStagingLeaseTest {
    private static final int SIZE = AndroidAcousticStaging.CHUNK + 1;
    private static final String HASH = "0".repeat(64);

    private static void check(boolean value, String message) {
        if (!value) throw new AssertionError(message);
    }

    @Test
    public void overlappingActivitiesShareOneLease() throws Exception {
        File dir = Files.createTempDirectory("acoustic-overlap").toFile();
        AndroidAcousticStaging first = new AndroidAcousticStaging(dir);
        AndroidAcousticStaging second = new AndroidAcousticStaging(dir);
        try {
            String id = first.begin("image/png", SIZE, HASH);
            check(!id.isEmpty(), "first lease");
            check(second.begin("image/png", SIZE, HASH).isEmpty(), "second lease must be refused");
            second.close();
            check(dir.list().length == 1, "second instance must not delete first spool");
            first.cancel(id);
            check(dir.list().length == 0, "first spool removed");
            check(!second.begin("image/png", SIZE, HASH).isEmpty(), "lease becomes available again");
        } finally {
            first.close();
            second.close();
            dir.delete();
        }
    }

    @Test
    public void simultaneousBeginsCannotBothReserveSpace() throws Exception {
        File dir = Files.createTempDirectory("acoustic-race").toFile();
        AndroidAcousticStaging first = new AndroidAcousticStaging(dir);
        AndroidAcousticStaging second = new AndroidAcousticStaging(dir);
        try {
            CountDownLatch start = new CountDownLatch(1);
            AtomicReference<String> a = new AtomicReference<>(""), b = new AtomicReference<>("");
            Thread one = new Thread(() -> begin(first, start, a));
            Thread two = new Thread(() -> begin(second, start, b));
            one.start();
            two.start();
            start.countDown();
            one.join();
            two.join();
            check(a.get().isEmpty() != b.get().isEmpty(), "exactly one concurrent lease");
            check(dir.list().length == 1, "exactly one live spool");
        } finally {
            first.close();
            second.close();
            dir.delete();
        }
    }

    private static void begin(AndroidAcousticStaging staging, CountDownLatch start,
                              AtomicReference<String> result) {
        try {
            start.await();
            result.set(staging.begin("image/png", SIZE, HASH));
        } catch (InterruptedException error) {
            Thread.currentThread().interrupt();
        }
    }
}
