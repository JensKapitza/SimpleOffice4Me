// SPDX-License-Identifier: GPL-3.0-or-later
package de.simpleoffice4me.android;

import static org.junit.Assert.assertArrayEquals;
import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;
import static de.simpleoffice4me.android.AndroidGgufImportPolicy.*;

import java.io.ByteArrayInputStream;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.file.Files;
import org.junit.Rule;
import org.junit.Test;
import org.junit.rules.TemporaryFolder;

public class AndroidGgufImportPolicyTest {
    @Rule public final TemporaryFolder temporary = new TemporaryFolder();

    @Test public void metadataAndStorageLimitsAreExplicitAndOverflowSafe() {
        assertEquals(Admission.UNKNOWN_SIZE, admit(-1, Long.MAX_VALUE));
        assertEquals(Admission.INVALID_SIZE, admit(23, Long.MAX_VALUE));
        assertEquals(Admission.TOO_LARGE, admit(MAXIMUM_BYTES + 1, Long.MAX_VALUE));
        assertEquals(Admission.LOW_STORAGE, admit(MAXIMUM_BYTES, MAXIMUM_BYTES + RESERVE_BYTES - 1));
        assertEquals(Admission.READY, admit(MAXIMUM_BYTES, MAXIMUM_BYTES + RESERVE_BYTES));
        assertEquals(Admission.LOW_STORAGE, admit(24, Long.MIN_VALUE));
    }

    @Test public void exactSelectedBytesCanBePublishedAndReused() throws Exception {
        File root = temporary.newFolder("models");
        byte[] fixture = fixture(48);
        AndroidGgufModelStore.Result first = stage(root, fixture, 48);
        assertEquals(AndroidGgufModelStore.Status.IMPORTED, first.status);
        assertArrayEquals(fixture, Files.readAllBytes(new File(root, first.modelId + ".gguf").toPath()));
        assertEquals(AndroidGgufModelStore.Status.ALREADY_PRESENT, stage(root, fixture, 48).status);
    }

    @Test public void truncatedAndGrowingSelectionsCannotPublishOrReplaceAnOldModel() throws Exception {
        File root = temporary.newFolder("models");
        byte[] previous = fixture(48);
        String modelId = stage(root, previous, 48).modelId;
        for (int length : new int[]{47, 49}) {
            try {
                stage(root, fixture(length), 48);
                fail("Expected declared-length mismatch");
            } catch (IOException expected) {
                assertEquals(1, root.listFiles().length);
                assertArrayEquals(previous, Files.readAllBytes(new File(root, modelId + ".gguf").toPath()));
            }
        }
    }

    @Test public void wrapperChecksSingleByteReadsAndClosesSource() throws Exception {
        boolean[] closed = {false};
        try (InputStream input = exactLength(new ByteArrayInputStream(fixture(25)) {
            @Override public void close() { closed[0] = true; }
        }, 24)) {
            for (int i = 0; i < 24; i++) assertTrue(input.read() >= 0);
            try {
                input.read();
                fail("Expected extra byte rejection");
            } catch (IOException expected) {
                assertFalse(closed[0]);
            }
        }
        assertTrue(closed[0]);
    }

    private static AndroidGgufModelStore.Result stage(File root, byte[] bytes, long declared) throws IOException {
        return AndroidGgufModelStore.stage(exactLength(new ByteArrayInputStream(bytes), declared),
                root, MAXIMUM_BYTES, 10000, 0, () -> false);
    }

    private static byte[] fixture(int size) {
        byte[] bytes = new byte[size];
        ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN)
                .put(new byte[]{'G', 'G', 'U', 'F'}).putInt(3).putLong(1).putLong(0);
        return bytes;
    }
}
