// SPDX-License-Identifier: GPL-3.0-or-later
package de.simpleoffice4me.android;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import java.io.ByteArrayInputStream;
import java.io.File;
import java.io.IOException;
import java.io.InterruptedIOException;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.BooleanSupplier;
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
        AndroidGgufModelStore.Result imported = AndroidGgufTestFiles.stage(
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

    @Test public void explicitRemovalPreservesOtherFilesAndSource() throws Exception {
        File root = temporary.newFolder("models");
        Path selected = Files.write(root.toPath().resolve(id('a') + ".gguf"), new byte[48]);
        Path other = Files.write(root.toPath().resolve(id('b') + ".gguf"), new byte[49]);
        Path partial = Files.write(root.toPath().resolve("import-test.part"), new byte[24]);
        Path original = Files.write(temporary.getRoot().toPath().resolve("original.gguf"), new byte[48]);
        AndroidGgufModelInventory.Candidate candidate =
                AndroidGgufModelInventory.listStored(root, 100).get(0);
        assertFalse(AndroidGgufModelInventory.removeStored(root, candidate, () -> true));
        assertTrue(Files.exists(selected));
        assertTrue(AndroidGgufModelInventory.removeStored(root, candidate, () -> false));
        assertFalse(Files.exists(selected));
        assertTrue(Files.exists(other));
        assertTrue(Files.exists(partial));
        assertTrue(Files.exists(original));
        assertEquals(1, AndroidGgufModelInventory.listStored(root, 100).size());
    }

    @Test public void changedOrMissingSelectionCannotRemoveAnotherFile() throws Exception {
        File root = temporary.newFolder("models");
        Path selected = Files.write(root.toPath().resolve(id('a') + ".gguf"), new byte[48]);
        AndroidGgufModelInventory.Candidate candidate =
                AndroidGgufModelInventory.listStored(root, 100).get(0);
        Files.write(selected, new byte[50]);
        try {
            AndroidGgufModelInventory.removeStored(root, candidate, () -> false);
            fail("Expected stale selection rejection");
        } catch (IOException expected) {
            assertEquals(50, Files.size(selected));
        }
        Files.delete(selected);
        try {
            AndroidGgufModelInventory.removeStored(root, candidate, () -> false);
            fail("Expected missing selection rejection");
        } catch (IOException expected) {
            assertFalse(Files.exists(selected));
        }
    }

    @Test public void replacedSymlinkOrAliasedRootCannotRemoveOriginal() throws Exception {
        File root = temporary.newFolder("models");
        Path selected = Files.write(root.toPath().resolve(id('a') + ".gguf"), new byte[48]);
        Path original = Files.write(temporary.getRoot().toPath().resolve("original.gguf"), new byte[48]);
        AndroidGgufModelInventory.Candidate candidate =
                AndroidGgufModelInventory.listStored(root, 100).get(0);
        Path alias = temporary.getRoot().toPath().resolve("alias");
        try {
            Files.createSymbolicLink(alias, root.toPath());
            Files.delete(selected);
            Files.createSymbolicLink(selected, original);
        } catch (UnsupportedOperationException | java.nio.file.FileSystemException unsupported) {
            org.junit.Assume.assumeNoException(unsupported);
        }
        try {
            AndroidGgufModelInventory.removeStored(root, candidate, () -> false);
            fail("Expected symlink rejection");
        } catch (IOException expected) {
            assertTrue(Files.isSymbolicLink(selected));
            assertTrue(Files.exists(original));
        }
        Files.delete(selected);
        Files.write(selected, new byte[48]);
        try {
            AndroidGgufModelInventory.removeStored(alias.toFile(), candidate, () -> false);
            fail("Expected aliased root rejection");
        } catch (IOException expected) {
            assertTrue(Files.exists(selected));
        }
    }

    @Test public void canceledInventoryNeverReturnsAPartialSnapshot() throws Exception {
        File root = temporary.newFolder("models");
        Path first = Files.write(root.toPath().resolve(id('a') + ".gguf"), new byte[48]);
        Path second = Files.write(root.toPath().resolve(id('b') + ".gguf"), new byte[49]);
        assertCanceled(root, () -> true);
        AtomicInteger checks = new AtomicInteger();
        assertCanceled(root, () -> checks.incrementAndGet() >= 4);
        checks.set(0);
        assertCanceled(root, () -> checks.incrementAndGet() >= 5);
        assertEquals(2, AndroidGgufModelInventory.listStored(root, 100, () -> false).size());
        assertEquals(48, Files.size(first));
        assertEquals(49, Files.size(second));
    }

    @Test public void canceledMissingDirectoryIsNotReportedAsAnEmptyInventory() throws Exception {
        File root = new File(temporary.getRoot(), "missing");
        assertCanceled(root, () -> true);
        assertFalse(root.exists());
    }

    private static void assertCanceled(File root, BooleanSupplier canceled) throws IOException {
        try {
            AndroidGgufModelInventory.listStored(root, 100, canceled);
            fail("Canceled inventory returned a snapshot");
        } catch (InterruptedIOException expected) {
            assertTrue(canceled.getAsBoolean());
        }
    }

    private static String id(char character) {
        char[] chars = new char[64];
        java.util.Arrays.fill(chars, character);
        return new String(chars);
    }
}
