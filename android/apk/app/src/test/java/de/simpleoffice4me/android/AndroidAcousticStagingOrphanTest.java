package de.simpleoffice4me.android;

import java.io.File;
import java.nio.file.Files;
import org.junit.Test;

public class AndroidAcousticStagingOrphanTest {
    private static final int SIZE = AndroidAcousticStaging.CHUNK + 1;
    private static final String HASH = "0".repeat(64);

    private static void check(boolean value, String message) {
        if (!value) throw new AssertionError(message);
    }

    @Test
    public void orphanThatCannotBeDeletedBlocksNewReservationUntilCleanup() throws Exception {
        File dir = Files.createTempDirectory("acoustic-orphan").toFile();
        AndroidAcousticStaging staging = new AndroidAcousticStaging(dir);
        File orphan = new File(dir, "acoustic-save-stale.part");
        File child = new File(orphan, "keep");
        try {
            check(orphan.mkdir() && child.createNewFile(), "nonempty orphan fixture");
            check(staging.begin("image/png", SIZE, HASH).isEmpty(), "must not reserve beside undeletable orphan");
            check(dir.list().length == 1 && child.exists(), "must not recurse or create another spool");
            check(child.delete(), "remove fixture obstruction");
            check(!staging.begin("image/png", SIZE, HASH).isEmpty(), "retry cleans orphan and reserves");
            check(!orphan.exists() && dir.list().length == 1, "only the new spool remains");
        } finally {
            staging.close();
            child.delete();
            orphan.delete();
            dir.delete();
        }
    }

    @Test
    public void orphanCreatedAfterConstructionIsRemovedBeforeReservation() throws Exception {
        File dir = Files.createTempDirectory("acoustic-retry").toFile();
        AndroidAcousticStaging staging = new AndroidAcousticStaging(dir);
        File orphan = new File(dir, "acoustic-save-stale.part");
        File unrelated = new File(dir, "other-cache.part");
        try {
            check(orphan.createNewFile() && unrelated.createNewFile(), "fixture files");
            check(!staging.begin("image/png", SIZE, HASH).isEmpty(), "new reservation");
            check(!orphan.exists() && unrelated.exists() && dir.list().length == 2,
                    "only matching orphan is removed");
        } finally {
            staging.close();
            orphan.delete();
            unrelated.delete();
            dir.delete();
        }
    }
}
