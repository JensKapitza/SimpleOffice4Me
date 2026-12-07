package de.simpleoffice4me.android;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertTrue;

import java.util.Arrays;
import java.util.Collections;

import org.junit.Test;

public final class FolderImportModifiedTimesTest {
    @Test
    public void preservesOrderKnownTimesEpochAndUnknown() {
        assertEquals("[-62135596800000,-1,0,null,253402300799999]",
                FolderImportModifiedTimes.manifest(Arrays.asList(
                        -62_135_596_800_000L, -1L, 0L, null, 253_402_300_799_999L)));
        assertEquals("[1700000000123,null,42]",
                FolderImportModifiedTimes.manifest(Arrays.asList(1_700_000_000_123L, null, 42L)));
    }

    @Test
    public void outOfRangeProviderValuesRemainUnknown() {
        assertEquals("[null,null,null,null]",
                FolderImportModifiedTimes.manifest(Arrays.asList(
                        Long.MIN_VALUE, -62_135_596_800_001L, 253_402_300_800_000L, Long.MAX_VALUE)));
    }

    @Test
    public void maximumNativeBatchFitsServerManifestLimit() {
        String manifest = FolderImportModifiedTimes.manifest(
                Collections.nCopies(100, 253_402_300_799_999L));
        assertEquals(1601, manifest.length());
        assertTrue(manifest.length() <= 32000);
        assertEquals("[]", FolderImportModifiedTimes.manifest(Collections.emptyList()));
    }
}
