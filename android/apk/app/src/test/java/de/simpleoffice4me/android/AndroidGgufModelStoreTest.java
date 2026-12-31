// SPDX-License-Identifier: GPL-3.0-or-later
package de.simpleoffice4me.android;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import java.io.ByteArrayInputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.InterruptedIOException;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.Rule;
import org.junit.Test;
import org.junit.rules.TemporaryFolder;

public class AndroidGgufModelStoreTest {
    @Rule public final TemporaryFolder temporary = new TemporaryFolder();

    @Test public void importsByContentHashAndIsIdempotent() throws Exception {
        byte[] model = fixture();
        File root = temporary.newFolder("models");
        AndroidGgufModelStore.Result first = stage(model, root, model.length, model.length + 4096, 1024, () -> false);
        assertEquals(AndroidGgufModelStore.Status.IMPORTED, first.status);
        assertEquals(model.length, first.sizeBytes);
        File stored = new File(root, first.modelId + ".gguf");
        assertTrue(stored.isFile());
        assertTrue(java.util.Arrays.equals(model, Files.readAllBytes(stored.toPath())));

        AndroidGgufModelStore.Result second = stage(model, root, model.length, model.length + 4096, 1024, () -> false);
        assertEquals(AndroidGgufModelStore.Status.ALREADY_PRESENT, second.status);
        assertEquals(first.sha256, second.sha256);
    }

    @Test public void rejectsOversizeAndInvalidHeaderWithoutPublishing() throws Exception {
        File root = temporary.newFolder("models");
        byte[] model = fixture();
        AndroidGgufModelStore.Result tooLarge = stage(model, root, model.length - 1, 10000, 1024, () -> false);
        assertEquals(AndroidGgufModelStore.Status.TOO_LARGE, tooLarge.status);
        assertFalse(hasPublishedModel(root));

        byte[] invalid = model.clone();
        invalid[0] = 'X';
        AndroidGgufModelStore.Result invalidResult = stage(invalid, root, 1000, 10000, 1024, () -> false);
        assertEquals(AndroidGgufModelStore.Status.INVALID_GGUF, invalidResult.status);
        assertFalse(hasPublishedModel(root));
        assertEquals(0, root.listFiles().length);
    }

    @Test public void cancellationAndStorageLimitRemovePartialCopy() throws Exception {
        File root = temporary.newFolder("models");
        byte[] model = fixture();
        AndroidGgufModelStore.Result canceled = stage(model, root, 1000, 10000, 1024, () -> true);
        assertEquals(AndroidGgufModelStore.Status.CANCELED, canceled.status);
        AndroidGgufModelStore.Result lowStorage = stage(model, root, 1000, model.length + 1023, 1024, () -> false);
        assertEquals(AndroidGgufModelStore.Status.LOW_STORAGE, lowStorage.status);
        assertEquals(0, root.listFiles().length);
    }

    @Test public void zeroProgressReadFailsAndCleansUp() throws Exception {
        File root = temporary.newFolder("models");
        AtomicInteger reads = new AtomicInteger();
        InputStream stalled = new InputStream() {
            @Override public int read() { return -1; }
            @Override public int read(byte[] buffer) {
                return reads.incrementAndGet() == 1 ? 0 : -1;
            }
        };
        try {
            AndroidGgufTestFiles.stage(stalled, root, 1000, 10000, 1024, () -> false);
            org.junit.Assert.fail("Expected no-progress failure");
        } catch (IOException expected) {
            assertEquals(1, reads.get());
        }
        assertEquals(0, root.listFiles().length);
    }

    @Test public void cancellationWhileWaitingForPublicationDoesNotPublish() throws Exception {
        File root = temporary.newFolder("models");
        AtomicBoolean canceled = new AtomicBoolean();
        AtomicInteger checks = new AtomicInteger();
        CountDownLatch copied = new CountDownLatch(1);
        AtomicReference<AndroidGgufModelStore.Result> result = new AtomicReference<>();
        AtomicReference<Throwable> error = new AtomicReference<>();
        Thread worker = new Thread(() -> {
            try {
                result.set(stage(fixture(), root, 1000, 10000, 1024, () -> {
                    boolean stopped = canceled.get();
                    if (checks.incrementAndGet() == 6) copied.countDown();
                    return stopped;
                }));
            } catch (Throwable failure) {
                error.set(failure);
            }
        });
        synchronized (AndroidGgufModelStore.class) {
            worker.start();
            try {
                assertTrue(copied.await(5, TimeUnit.SECONDS));
            } finally {
                canceled.set(true);
            }
        }
        worker.join(5000);
        assertFalse(worker.isAlive());
        org.junit.Assert.assertNull(error.get());
        assertEquals(AndroidGgufModelStore.Status.CANCELED, result.get().status);
        assertEquals(0, root.listFiles().length);
    }

    @Test public void duplicateCannotResolveThroughSameDirectorySymlink() throws Exception {
        File root = temporary.newFolder("models");
        AndroidGgufModelStore.Result first = stage(fixture(), root, 1000, 10000, 1024, () -> false);
        Path expected = root.toPath().resolve(first.sha256 + ".gguf");
        Path alias = root.toPath().resolve("other.gguf");
        Files.move(expected, alias);
        try {
            Files.createSymbolicLink(expected, alias.getFileName());
        } catch (UnsupportedOperationException | java.nio.file.FileSystemException unsupported) {
            org.junit.Assume.assumeNoException(unsupported);
        }
        try {
            stage(fixture(), root, 1000, 10000, 1024, () -> false);
            org.junit.Assert.fail("Expected existing symlink to be rejected");
        } catch (IOException expectedFailure) {
            assertTrue(Files.isSymbolicLink(expected));
            assertTrue(java.util.Arrays.equals(fixture(), Files.readAllBytes(alias)));
        }
        assertEquals(2, root.listFiles().length);
    }

    @Test public void earlyFailuresCloseSource() throws Exception {
        File root = temporary.newFolder("models");
        TrackingInput low = new TrackingInput(fixture());
        assertEquals(AndroidGgufModelStore.Status.LOW_STORAGE,
                AndroidGgufTestFiles.stage(low, root, 1000, 10, 1024, () -> false).status);
        assertEquals(1, low.closes);
        assertEquals(0, root.listFiles().length);

        File invalidRoot = temporary.newFile("not-a-directory");
        TrackingInput invalid = new TrackingInput(fixture());
        try {
            AndroidGgufTestFiles.stage(invalid, invalidRoot, 1000, 10000, 1024, () -> false);
            org.junit.Assert.fail("Expected directory failure");
        } catch (IOException expected) {
            assertEquals(1, invalid.closes);
        }
    }

    @Test public void invalidHeaderDoesNotReadRestOfStream() throws Exception {
        File root = temporary.newFolder("models");
        byte[] invalid = fixture();
        invalid[0] = 'X';
        TrackingInput source = new TrackingInput(invalid) {
            private int reads;
            @Override public synchronized int read(byte[] buffer, int offset, int length) {
                if (++reads > 1) throw new AssertionError("Read past invalid header");
                return super.read(buffer, offset, length);
            }
        };
        assertEquals(AndroidGgufModelStore.Status.INVALID_GGUF,
                AndroidGgufTestFiles.stage(source, root, 1000, 10000, 1024, () -> false).status);
        assertEquals(1, source.closes);
        assertEquals(0, root.listFiles().length);
    }

    @Test public void sourceCloseFailurePreventsPublication() throws Exception {
        File root = temporary.newFolder("models");
        TrackingInput source = new TrackingInput(fixture()) {
            @Override public void close() throws IOException {
                super.close();
                throw new IOException("Close failed");
            }
        };
        try {
            AndroidGgufTestFiles.stage(source, root, 1000, 10000, 1024, () -> false);
            org.junit.Assert.fail("Expected source close failure");
        } catch (IOException expected) {
            assertEquals(1, source.closes);
        }
        assertEquals(0, root.listFiles().length);
    }

    @Test public void staleAvailableSpaceDoesNotOverrideLiveFilesystemReserve() throws Exception {
        File root = temporary.newFolder("models");
        TrackingInput source = new TrackingInput(fixture());
        assertEquals(AndroidGgufModelStore.Status.LOW_STORAGE,
                AndroidGgufTestFiles.stage(source, root, 1000, Long.MAX_VALUE,
                        Long.MAX_VALUE - 4096, () -> false).status);
        assertEquals(1, source.closes);
        assertEquals(0, root.listFiles().length);
    }

    @Test public void spaceLostDuringReadPreventsNextWrite() throws Exception {
        File root = temporary.newFolder("models");
        long initial = root.getUsableSpace();
        org.junit.Assume.assumeTrue(initial > 16L * 1024 * 1024);
        long reserve = initial - 1024 * 1024;
        File competing = new File(root, "competing");
        InputStream source = new ByteArrayInputStream(fixture()) {
            private boolean first = true;
            @Override public int read(byte[] buffer) throws IOException {
                if (first) {
                    first = false;
                    try (FileOutputStream output = new FileOutputStream(competing)) {
                        output.write(new byte[8 * 1024 * 1024]);
                        output.getFD().sync();
                    }
                    // A shared CI filesystem can also free space concurrently.
                    org.junit.Assume.assumeTrue(root.getUsableSpace() < reserve);
                }
                return super.read(buffer, 0, buffer.length);
            }
        };
        assertEquals(AndroidGgufModelStore.Status.LOW_STORAGE,
                AndroidGgufTestFiles.stage(source, root, 1000, Long.MAX_VALUE,
                        reserve, () -> false).status);
        assertTrue(competing.isFile());
        assertEquals(1, root.listFiles().length);
    }

    @Test public void opensVerifiedModelAtStartAndRejectsChangedBytes() throws Exception {
        File root = temporary.newFolder("models");
        byte[] bytes = fixture();
        AndroidGgufModelStore.Result imported = stage(bytes, root, 1000, 10000, 1024, () -> false);
        try (FileInputStream input = AndroidGgufModelStore.openVerified(root, imported.modelId, bytes.length, () -> false)) {
            assertEquals(0, input.getChannel().position());
            byte[] reopened = new byte[bytes.length];
            new java.io.DataInputStream(input).readFully(reopened);
            org.junit.Assert.assertArrayEquals(bytes, reopened);
            assertEquals(-1, input.read());
        }
        try {
            AndroidGgufModelStore.openVerified(root, imported.modelId, bytes.length - 1, () -> false).close();
            org.junit.Assert.fail("Expected size rejection");
        } catch (IOException expected) {
            assertEquals(1, root.listFiles().length);
        }
        bytes[bytes.length - 1] = 1;
        Path file = root.toPath().resolve(imported.modelId + ".gguf");
        Files.write(file, bytes);
        try {
            AndroidGgufModelStore.openVerified(root, imported.modelId, bytes.length, () -> false).close();
            org.junit.Assert.fail("Expected hash rejection");
        } catch (IOException expected) {
            org.junit.Assert.assertArrayEquals(bytes, Files.readAllBytes(file));
        }
    }

    @Test public void reopenRejectsTraversalAndSymlink() throws Exception {
        File root = temporary.newFolder("models");
        AndroidGgufModelStore.Result imported = stage(fixture(), root, 1000, 10000, 1024, () -> false);
        try {
            AndroidGgufModelStore.openVerified(root, "../escape", 1000, () -> false).close();
            org.junit.Assert.fail("Expected invalid identity");
        } catch (IllegalArgumentException expected) {
            assertEquals(1, root.listFiles().length);
        }
        Path path = root.toPath().resolve(imported.modelId + ".gguf");
        Path alias = root.toPath().resolve("alias.gguf");
        Files.move(path, alias);
        try {
            Files.createSymbolicLink(path, alias.getFileName());
        } catch (UnsupportedOperationException | java.nio.file.FileSystemException unsupported) {
            org.junit.Assume.assumeNoException(unsupported);
        }
        try {
            AndroidGgufModelStore.openVerified(root, imported.modelId, 1000, () -> false).close();
            org.junit.Assert.fail("Expected symlink rejection");
        } catch (IOException expected) {
            assertTrue(Files.isSymbolicLink(path));
            org.junit.Assert.assertArrayEquals(fixture(), Files.readAllBytes(alias));
        }
    }

    @Test public void reopenCancellationPreservesPublishedModel() throws Exception {
        File root = temporary.newFolder("models");
        AndroidGgufModelStore.Result imported = stage(fixture(), root, 1000, 10000, 1024, () -> false);
        AtomicInteger checks = new AtomicInteger();
        try {
            AndroidGgufModelStore.openVerified(root, imported.modelId, 1000,
                    () -> checks.incrementAndGet() >= 3).close();
            org.junit.Assert.fail("Expected canceled verification");
        } catch (InterruptedIOException expected) {
            assertEquals(1, root.listFiles().length);
            org.junit.Assert.assertArrayEquals(fixture(),
                    Files.readAllBytes(root.toPath().resolve(imported.modelId + ".gguf")));
        }
    }

    @Test public void duplicateVerificationCanBeCanceledBeforeReturningExistingModel() throws Exception {
        File root = temporary.newFolder("models");
        AndroidGgufModelStore.Result imported = stage(fixture(), root, 1000, 10000, 1024, () -> false);
        AtomicInteger checks = new AtomicInteger();
        AndroidGgufModelStore.Result canceled = stage(fixture(), root, 1000, 10000, 1024,
                () -> checks.incrementAndGet() >= 10);
        assertEquals(AndroidGgufModelStore.Status.CANCELED, canceled.status);
        assertEquals(1, root.listFiles().length);
        org.junit.Assert.assertArrayEquals(fixture(),
                Files.readAllBytes(root.toPath().resolve(imported.modelId + ".gguf")));
    }

    @Test public void concurrentFirstDirectoryCreationAllowsImport() throws Exception {
        File target = new File(temporary.getRoot().getCanonicalFile(), "models");
        File racing = new File(target.getPath()) {
            @Override public boolean mkdirs() {
                // Deterministically reproduce another writer creating the directory first.
                assertTrue(target.mkdir());
                return false;
            }
        };
        TrackingInput source = new TrackingInput(fixture());
        AndroidGgufModelStore.Result imported = AndroidGgufTestFiles.stage(
                source, racing, 1000, 10000, 1024, () -> false);
        assertEquals(AndroidGgufModelStore.Status.IMPORTED, imported.status);
        assertEquals(1, source.closes);
        assertEquals(1, target.listFiles().length);
        org.junit.Assert.assertArrayEquals(fixture(),
                Files.readAllBytes(target.toPath().resolve(imported.modelId + ".gguf")));
    }

    @Test public void aliasedParentIsRejectedBeforeCreatingDirectory() throws Exception {
        Path parent = temporary.getRoot().getCanonicalFile().toPath();
        Path real = Files.createDirectory(parent.resolve("real"));
        Path alias = parent.resolve("alias");
        try {
            Files.createSymbolicLink(alias, real);
        } catch (UnsupportedOperationException | java.nio.file.FileSystemException unsupported) {
            org.junit.Assume.assumeNoException(unsupported);
        }
        TrackingInput source = new TrackingInput(fixture());
        try {
            AndroidGgufTestFiles.stage(source, alias.resolve("models").toFile(),
                    1000, 10000, 1024, () -> false);
            org.junit.Assert.fail("Expected aliased parent rejection");
        } catch (IOException expected) {
            assertEquals(1, source.closes);
            assertFalse(Files.exists(real.resolve("models")));
            assertTrue(Files.isSymbolicLink(alias));
        }
    }

    @Test public void genuineDirectoryCreationFailureStillClosesSource() throws Exception {
        File target = new File(temporary.getRoot().getCanonicalFile(), "missing");
        File refused = new File(target.getPath()) {
            @Override public boolean mkdirs() { return false; }
        };
        TrackingInput source = new TrackingInput(fixture());
        try {
            AndroidGgufTestFiles.stage(source, refused, 1000, 10000, 1024, () -> false);
            org.junit.Assert.fail("Expected directory creation failure");
        } catch (IOException expected) {
            assertEquals(1, source.closes);
            assertFalse(target.exists());
        }
    }

    @Test public void cancellationDuringProviderReadDiscardsReturnedBytes() throws Exception {
        File root = temporary.newFolder("models");
        AndroidGgufModelStore.Result first = stage(fixture(), root, 1000, 10000, 1024, () -> false);
        for (int kind = 0; kind < 3; kind++) {
            final int response = kind;
            AtomicBoolean canceled = new AtomicBoolean();
            byte[] data = fixture();
            if (response == 1) data[0] = 'X';
            TrackingInput source = new TrackingInput(data) {
                @Override public int read(byte[] buffer) throws IOException {
                    canceled.set(true);
                    return response == 2 ? 0 : super.read(buffer);
                }
            };
            AndroidGgufModelStore.Result result = AndroidGgufTestFiles.stage(
                    source, root, 1000, 10000, 1024, canceled::get);
            assertEquals(AndroidGgufModelStore.Status.CANCELED, result.status);
            assertEquals(0, result.sizeBytes);
            assertEquals(1, source.closes);
            assertEquals(1, root.listFiles().length);
            org.junit.Assert.assertArrayEquals(fixture(),
                    Files.readAllBytes(root.toPath().resolve(first.modelId + ".gguf")));
        }
    }

    @Test public void cancellationAtWriteLockDoesNotWriteChunk() throws Exception {
        File root = temporary.newFolder("models");
        AtomicInteger checks = new AtomicInteger();
        AndroidGgufModelStore.Result result = stage(fixture(), root, 1000, 10000, 1024,
                () -> checks.incrementAndGet() >= 3);
        assertEquals(AndroidGgufModelStore.Status.CANCELED, result.status);
        assertEquals(0, result.sizeBytes);
        assertEquals(0, root.listFiles().length);
    }

    @Test public void verifiesSelectedStoredCopyWithoutChangingBytes() throws Exception {
        File root = temporary.newFolder("models");
        byte[] bytes = fixture();
        AndroidGgufModelStore.Result imported = stage(bytes, root, 1000, 10000, 1024, () -> false);
        AndroidGgufModelStore.verifyStored(root, imported.modelId, bytes.length, () -> false);
        org.junit.Assert.assertArrayEquals(bytes, Files.readAllBytes(
                root.toPath().resolve(imported.modelId + ".gguf")));
        assertEquals(1, root.listFiles().length);
    }

    @Test public void selectedVerificationRejectsStaleSizeAndTampering() throws Exception {
        File root = temporary.newFolder("models");
        byte[] bytes = fixture();
        AndroidGgufModelStore.Result imported = stage(bytes, root, 1000, 10000, 1024, () -> false);
        try {
            AndroidGgufModelStore.verifyStored(root, imported.modelId, bytes.length + 1, () -> false);
            org.junit.Assert.fail("Expected stale inventory size rejection");
        } catch (IOException expected) {
            assertEquals(1, root.listFiles().length);
        }
        Path path = root.toPath().resolve(imported.modelId + ".gguf");
        bytes[bytes.length - 1] = 1;
        Files.write(path, bytes);
        try {
            AndroidGgufModelStore.verifyStored(root, imported.modelId, bytes.length, () -> false);
            org.junit.Assert.fail("Expected changed bytes to be rejected");
        } catch (IOException expected) {
            org.junit.Assert.assertArrayEquals(bytes, Files.readAllBytes(path));
        }
    }

    @Test public void selectedVerificationCancellationPreservesCopy() throws Exception {
        File root = temporary.newFolder("models");
        AndroidGgufModelStore.Result imported = stage(fixture(), root, 1000, 10000, 1024, () -> false);
        try {
            AndroidGgufModelStore.verifyStored(root, imported.modelId, imported.sizeBytes, () -> true);
            org.junit.Assert.fail("Expected cancellation");
        } catch (InterruptedIOException expected) {
            org.junit.Assert.assertArrayEquals(fixture(), Files.readAllBytes(
                    root.toPath().resolve(imported.modelId + ".gguf")));
        }
    }

    @Test public void changedStagedBytesAreNotPublishedAndExistingModelSurvives() throws Exception {
        File root = temporary.newFolder("models");
        byte[] previous = fixture();
        AndroidGgufModelStore.Result first = stage(previous, root, 1000, 10000, 0, () -> false);
        byte[] selected = fixture();
        selected[selected.length - 1] = 2;
        for (int length : new int[]{48, 47, 49}) {
            TrackingInput source = new TrackingInput(selected) {
                @Override public void close() throws IOException {
                    super.close();
                    File[] partials = root.listFiles((dir, name) -> name.endsWith(".part"));
                    assertEquals(1, partials.length);
                    byte[] changed = java.util.Arrays.copyOf(selected, length);
                    if (length == selected.length) changed[length - 1] = 3;
                    Files.write(partials[0].toPath(), changed);
                }
            };
            try {
                AndroidGgufTestFiles.stage(source, root, 1000, 10000, 0, () -> false);
                org.junit.Assert.fail("Expected staged-copy integrity failure");
            } catch (IOException expected) {
                assertEquals(1, source.closes);
                assertEquals(1, root.listFiles().length);
                org.junit.Assert.assertArrayEquals(previous, Files.readAllBytes(
                        root.toPath().resolve(first.modelId + ".gguf")));
            }
        }
    }

    @Test public void cancellationDuringStagedReadbackPreventsPublication() throws Exception {
        File root = temporary.newFolder("models");
        AtomicBoolean closed = new AtomicBoolean();
        AtomicInteger checks = new AtomicInteger();
        TrackingInput source = new TrackingInput(fixture()) {
            @Override public void close() throws IOException {
                super.close();
                closed.set(true);
            }
        };
        AndroidGgufModelStore.Result result = AndroidGgufTestFiles.stage(source, root,
                1000, 10000, 0, () -> closed.get() && checks.incrementAndGet() >= 3);
        assertEquals(AndroidGgufModelStore.Status.CANCELED, result.status);
        assertEquals(1, source.closes);
        assertEquals(0, root.listFiles().length);
    }

    @Test public void danglingDestinationSymlinkCannotBeReplaced() throws Exception {
        File root = temporary.newFolder("models");
        byte[] data = fixture();
        String id = sha256ForTest(data);
        Path target = root.toPath().resolve(id + ".gguf");
        Path missing = root.toPath().resolve("missing");
        try {
            Files.createSymbolicLink(target, missing.getFileName());
        } catch (UnsupportedOperationException | java.nio.file.FileSystemException unsupported) {
            org.junit.Assume.assumeNoException(unsupported);
        }
        try {
            stage(data, root, 1000, 10000, 0, () -> false);
            org.junit.Assert.fail("Expected dangling destination rejection");
        } catch (IOException expected) {
            assertTrue(Files.isSymbolicLink(target));
            assertEquals(missing.getFileName(), Files.readSymbolicLink(target));
            assertFalse(Files.exists(missing));
            assertEquals(1, root.listFiles().length);
        }
    }

    @Test public void competingDestinationAtPublicationIsNeverOverwritten() throws Exception {
        File root = temporary.newFolder("models");
        byte[] data = fixture();
        byte[] competing = {7};
        try {
            AndroidGgufModelStore.stage(new ByteArrayInputStream(data), root, 1000, 10000, 0,
                    () -> false, (partial, destination) -> {
                        Files.write(destination.toPath(), competing, java.nio.file.StandardOpenOption.CREATE_NEW);
                        AndroidGgufTestFiles.publish(partial, destination);
                    });
            org.junit.Assert.fail("Expected competing entry rejection");
        } catch (IOException expected) {
            Path target = root.toPath().resolve(sha256ForTest(data) + ".gguf");
            org.junit.Assert.assertArrayEquals(competing, Files.readAllBytes(target));
            assertEquals(1, root.listFiles().length);
        }
    }

    @Test public void unavailableNoReplaceOperationNeverFallsBackToRename() throws Exception {
        File root = temporary.newFolder("models");
        TrackingInput source = new TrackingInput(fixture());
        try {
            AndroidGgufModelStore.stage(source, root, 1000, 10000, 0, () -> false,
                    (partial, destination) -> { throw new IOException("No link support"); });
            org.junit.Assert.fail("Expected publication failure");
        } catch (IOException expected) {
            assertEquals(1, source.closes);
            assertEquals(0, root.listFiles().length);
        }
    }

    private static String sha256ForTest(byte[] bytes) throws Exception {
        byte[] digest = java.security.MessageDigest.getInstance("SHA-256").digest(bytes);
        StringBuilder text = new StringBuilder();
        for (byte value : digest) text.append(String.format(java.util.Locale.ROOT, "%02x", value & 0xff));
        return text.toString();
    }

    private static class TrackingInput extends ByteArrayInputStream {
        int closes;
        TrackingInput(byte[] data) { super(data); }
        @Override public void close() throws IOException { closes++; }
    }

    private AndroidGgufModelStore.Result stage(byte[] data, File root, long maxBytes,
                                                long available, long reserve,
                                                java.util.function.BooleanSupplier canceled) throws Exception {
        return AndroidGgufTestFiles.stage(new ByteArrayInputStream(data), root, maxBytes, available, reserve, canceled);
    }

    private static boolean hasPublishedModel(File root) {
        File[] children = root.listFiles((dir, name) -> name.endsWith(".gguf"));
        return children != null && children.length > 0;
    }

    private static byte[] fixture() {
        byte[] model = new byte[48];
        model[0] = 'G'; model[1] = 'G'; model[2] = 'U'; model[3] = 'F';
        ByteBuffer.wrap(model).order(ByteOrder.LITTLE_ENDIAN).putInt(4, 3).putLong(8, 1).putLong(16, 0);
        return model;
    }
}
