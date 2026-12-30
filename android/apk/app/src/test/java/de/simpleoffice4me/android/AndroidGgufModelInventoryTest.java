// SPDX-License-Identifier: GPL-3.0-or-later
package de.simpleoffice4me.android;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import java.io.ByteArrayInputStream;
import java.io.File;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import org.junit.Rule;
import org.junit.Test;
import org.junit.rules.TemporaryFolder;

public class AndroidGgufModelInventoryTest {
    @Rule public final TemporaryFolder temporary = new TemporaryFolder();

    @Test public void missingDirectoryDoesNotCreateStorage() throws Exception {
        File root = new File(temporary.getRoot(), "models");
        assertTrue(AndroidGgufModelInventory.listStored(root, 1000).isEmpty());
        assertFalse(root.exists());
    }

    @Test public void publishedImportCanBeRediscoveredWithoutLoading() throws Exception {
        File root = temporary.newFolder("models");
        byte[] fixture = new byte[48];
        ByteBuffer.wrap(fixture).order(ByteOrder.LITTLE_ENDIAN)
                .put(new byte[] {'G', 'G', 'U', 'F'}).putInt(3).putLong(1).putLong(0);
        AndroidGgufModelStore.Result imported = AndroidGgufModelStore.stage(
                new ByteArrayInputStream(fixture), root, 1000, 10000, 0, () -> false);
        assertEquals(AndroidGgufModelStore.Status.IMPORTED, imported.status);
        List<AndroidGgufModelInventory.Candidate> candidates =
                AndroidGgufModelInventory.listStored(root, 1000);
        assertEquals(1, candidates.size());
        assertEquals(imported.modelId, candidates.get(0).modelId);
        assertEquals(48, candidates.get(0).sizeBytes);
        // Inventory does not pretend to verify GGUF metadata or tensor contents.
        assertEquals(1, root.listFiles().length);
    }

    @Test public void inventoryExcludesPartialsUnknownNamesAndOutOfBoundsSizes() throws Exception {
        File root = temporary.newFolder("models");
        String a = id('a'), b = id('b');
        Files.write(root.toPath().resolve(b + ".gguf"), new byte[48]);
        Files.write(root.toPath().resolve(a + ".gguf"), new byte[24]);
        Files.write(root.toPath().resolve("import-test.part"), new byte[48]);
        Files.write(root.toPath().resolve("unknown.gguf"), new byte[48]);
        Files.write(root.toPath().resolve(id('c') + ".gguf"), new byte[23]);
        Files.write(root.toPath().resolve(id('d') + ".gguf"), new byte[101]);
        Files.createDirectory(root.toPath().resolve(id('e') + ".gguf"));
        List<AndroidGgufModelInventory.Candidate> candidates =
                AndroidGgufModelInventory.listStored(root, 100);
        assertEquals(2, candidates.size());
        assertEquals(a, candidates.get(0).modelId);
        assertEquals(24, candidates.get(0).sizeBytes);
        assertEquals(b, candidates.get(1).modelId);
        try {
            candidates.clear();
            fail("Expected immutable inventory");
        } catch (UnsupportedOperationException expected) {
            assertEquals(7, root.listFiles().length);
        }
    }

    @Test public void symbolicLinksAreNotModelCandidatesOrInventoryRoots() throws Exception {
        File root = temporary.newFolder("models");
        Path real = Files.write(root.toPath().resolve(id('a') + ".gguf"), new byte[48]);
        Path alias = root.toPath().resolve(id('b') + ".gguf");
        try {
            Files.createSymbolicLink(alias, real.getFileName());
            Files.createSymbolicLink(temporary.getRoot().toPath().resolve("alias"), root.toPath());
        } catch (UnsupportedOperationException | java.nio.file.FileSystemException unsupported) {
            org.junit.Assume.assumeNoException(unsupported);
        }
        assertEquals(1, AndroidGgufModelInventory.listStored(root, 100).size());
        assertTrue(Files.isSymbolicLink(alias));
        try {
            AndroidGgufModelInventory.listStored(new File(temporary.getRoot(), "alias"), 100);
            fail("Expected aliased root rejection");
        } catch (IOException expected) {
            assertTrue(Files.isSymbolicLink(alias));
        }
    }

    @Test public void excessiveDirectoryIsAnExplicitFailureNotASilentPartialList() throws Exception {
        File root = temporary.newFolder("models");
        for (int i = 0; i < 4097; i++) Files.createFile(root.toPath().resolve("other-" + i));
        try {
            AndroidGgufModelInventory.listStored(root, 100);
            fail("Expected inventory limit failure");
        } catch (IOException expected) {
            assertEquals(4097, root.listFiles().length);
        }
    }

    private static String id(char character) {
        char[] chars = new char[64];
        java.util.Arrays.fill(chars, character);
        return new String(chars);
    }
}
