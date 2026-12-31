// SPDX-License-Identifier: GPL-3.0-or-later
package de.simpleoffice4me.android;

import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.assertEquals;
import static org.junit.Assert.fail;

import java.io.File;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import org.junit.Rule;
import org.junit.Test;
import org.junit.rules.TemporaryFolder;

public class AndroidGgufPartialImportsTest {
    @Rule public final TemporaryFolder temporary = new TemporaryFolder();

    @Test public void recoveryPreservesActiveAndPublishedFiles() throws Exception {
        File root = temporary.newFolder("models");
        Path abandoned = Files.write(root.toPath().resolve("import-123456.part"), new byte[]{1});
        Path interrupted = Files.write(root.toPath().resolve("import-1234567890abcdef1234567890abcdef.part"), new byte[]{2});
        Path model = Files.write(root.toPath().resolve(new String(new char[64]).replace('\0', 'a') + ".gguf"), new byte[]{3});
        Path unrelated = Files.write(root.toPath().resolve("import-notours.part"), new byte[]{4});
        Path directory = Files.createDirectory(root.toPath().resolve("import-456.part"));
        File live = AndroidGgufPartialImports.create(root);
        try {
            AndroidGgufPartialImports.recoverAbandoned(root, () -> false);
            assertFalse(Files.exists(abandoned));
            assertFalse(Files.exists(interrupted));
            assertTrue(live.exists());
            assertEquals(3, Files.readAllBytes(model)[0]);
            assertTrue(Files.exists(unrelated));
            assertTrue(Files.isDirectory(directory));
        } finally {
            AndroidGgufPartialImports.release(live);
        }
        assertFalse(live.exists());
    }

    @Test public void recoveryAfterPublicationUnlinksOnlyTemporaryName() throws Exception {
        File root = temporary.newFolder("models");
        byte[] bytes = {1, 2, 3};
        Path partial = Files.write(root.toPath().resolve("import-123.part"), bytes);
        Path model = root.toPath().resolve(new String(new char[64]).replace('\0', 'a') + ".gguf");
        Files.createLink(model, partial);
        AndroidGgufPartialImports.recoverAbandoned(root, () -> false);
        assertFalse(Files.exists(partial));
        org.junit.Assert.assertArrayEquals(bytes, Files.readAllBytes(model));
        assertEquals(1, root.listFiles().length);
    }

    @Test public void cancellationAndMissingRootAreNonDestructive() throws Exception {
        File root = temporary.newFolder("models");
        Path abandoned = Files.write(root.toPath().resolve("import-123.part"), new byte[]{1});
        AndroidGgufPartialImports.recoverAbandoned(root, () -> true);
        assertTrue(Files.exists(abandoned));
        File missing = new File(root, "missing");
        AndroidGgufPartialImports.recoverAbandoned(missing, () -> false);
        assertFalse(missing.exists());
    }

    @Test public void aliasesAreNotRecovered() throws Exception {
        File root = temporary.newFolder("models");
        Path original = Files.write(temporary.getRoot().toPath().resolve("original.gguf"), new byte[]{7});
        Path alias = root.toPath().resolve("import-789.part");
        Path rootAlias = temporary.getRoot().toPath().resolve("alias");
        try {
            Files.createSymbolicLink(alias, original);
            Files.createSymbolicLink(rootAlias, root.toPath());
        } catch (UnsupportedOperationException | java.nio.file.FileSystemException unsupported) {
            org.junit.Assume.assumeNoException(unsupported);
        }
        AndroidGgufPartialImports.recoverAbandoned(root, () -> false);
        assertTrue(Files.isSymbolicLink(alias));
        assertEquals(7, Files.readAllBytes(original)[0]);
        try {
            AndroidGgufPartialImports.recoverAbandoned(rootAlias.toFile(), () -> false);
            fail("Expected alias root rejection");
        } catch (IOException expected) {
            assertTrue(Files.exists(original));
        }
    }
    @Test public void reservesFinalNameAndKeepsCrashRecoveryWithinInventoryLimit() throws Exception {
        File root = temporary.newFolder("full");
        fill(root, 4094);
        File active = AndroidGgufPartialImports.create(root);
        try {
            rejectCapacity(root);
            Path published = Files.createLink(root.toPath().resolve("final.gguf"), active.toPath());
            assertEquals(4096, root.list().length);
            AndroidGgufPartialImports.recoverAbandoned(root, () -> false);
            assertTrue(Files.exists(published));
            assertTrue(active.exists());
        } finally {
            AndroidGgufPartialImports.release(active);
        }
        rejectCapacity(root);
        Files.delete(root.toPath().resolve("other-0"));
        File again = AndroidGgufPartialImports.create(root);
        AndroidGgufPartialImports.release(again);
    }

    @Test public void reservationsArePerRootAndReleasedOnCompletion() throws Exception {
        File root = temporary.newFolder("crowded");
        fill(root, 4093);
        File first = AndroidGgufPartialImports.create(root);
        try {
            rejectCapacity(root);
            File independent = AndroidGgufPartialImports.create(temporary.newFolder("independent"));
            AndroidGgufPartialImports.release(independent);
        } finally {
            AndroidGgufPartialImports.release(first);
        }
        File second = AndroidGgufPartialImports.create(root);
        AndroidGgufPartialImports.release(second);
    }

    private static void fill(File root, int count) throws IOException {
        for (int i = 0; i < count; i++) Files.createFile(root.toPath().resolve("other-" + i));
    }

    private static void rejectCapacity(File root) throws IOException {
        int before = root.list().length;
        try {
            File extra = AndroidGgufPartialImports.create(root);
            AndroidGgufPartialImports.release(extra);
            fail("Import admitted without publication space");
        } catch (IOException expected) {
            assertEquals(before, root.list().length);
        }
    }
}
