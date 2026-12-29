package de.simpleoffice4me.android;

import java.io.File;
import java.nio.file.Files;
import org.junit.Test;

public class AndroidAcousticStagingSpaceTest {
    private static final int SIZE = AndroidAcousticStaging.CHUNK + 1;
    private static final String HASH = "0".repeat(64);

    private static void check(boolean value, String message) {
        if (!value) throw new AssertionError(message);
    }

    private static File cacheWithSpaceAfterCleanup(File dir, File orphan, long freeAfterCleanup) {
        return new File(dir.getPath()) {
            @Override public long getUsableSpace() {
                return orphan.exists() ? 0 : freeAfterCleanup;
            }
        };
    }

    @Test
    public void reclaimsOrphanBeforeCheckingFreeSpace() throws Exception {
        File dir = Files.createTempDirectory("acoustic-space").toFile();
        File orphan = new File(dir, "acoustic-save-stale.part");
        AndroidAcousticStaging staging = new AndroidAcousticStaging(cacheWithSpaceAfterCleanup(dir, orphan, SIZE));
        try {
            check(orphan.createNewFile(), "late orphan fixture");
            check(!staging.begin("image/png", SIZE, HASH).isEmpty(), "cleanup frees enough space");
            check(!orphan.exists() && dir.list().length == 1, "only the new spool remains");
        } finally {
            staging.close();
            orphan.delete();
            dir.delete();
        }
    }

    @Test
    public void stillRefusesReservationWhenSpaceRemainsInsufficient() throws Exception {
        File dir = Files.createTempDirectory("acoustic-low-space").toFile();
        File orphan = new File(dir, "acoustic-save-stale.part");
        AndroidAcousticStaging staging = new AndroidAcousticStaging(cacheWithSpaceAfterCleanup(dir, orphan, SIZE - 1));
        try {
            check(orphan.createNewFile(), "late orphan fixture");
            check(staging.begin("image/png", SIZE, HASH).isEmpty(), "insufficient space must still reject");
            check(!orphan.exists() && dir.list().length == 0, "cleanup without creating a spool");
        } finally {
            staging.close();
            orphan.delete();
            dir.delete();
        }
    }
}
