// SPDX-License-Identifier: GPL-3.0-or-later
package de.simpleoffice4me.android;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.InterruptedIOException;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.function.BooleanSupplier;

/** Bounded, atomic staging for an explicitly selected GGUF file. */
final class AndroidGgufModelStore {
    private static final int HEADER_BYTES = 24;
    private static final int COPY_BUFFER_BYTES = 64 * 1024;
    private static final long MAX_TENSORS = 1_000_000;
    private static final long MAX_METADATA_ENTRIES = 1_000_000;
    private static final Object STORAGE_WRITE_LOCK = new Object();

    enum Status { IMPORTED, ALREADY_PRESENT, CANCELED, TOO_LARGE, LOW_STORAGE, INVALID_GGUF }

    static final class Result {
        final Status status;
        final String modelId;
        final long sizeBytes;
        final String sha256;

        private Result(Status status, String modelId, long sizeBytes, String sha256) {
            this.status = status;
            this.modelId = modelId;
            this.sizeBytes = sizeBytes;
            this.sha256 = sha256;
        }
    }

    /** Atomically create the final name without replacing any existing directory entry. */
    interface PublishWithoutReplace {
        void publish(File temporary, File destination) throws IOException;
    }

    private AndroidGgufModelStore() { }

    /**
     * Copies an already user-selected stream into the supplied app-private directory.
     * The caller owns URI permission handling and must pass a private app directory.
     * This method closes the supplied stream on all exits, before publication.
     */
    static Result stage(InputStream source, File privateDirectory, long maximumBytes,
                        long availableBytes, long storageReserveBytes,
                        BooleanSupplier canceled, PublishWithoutReplace publisher) throws IOException {
        File temporary = null;
        try {
            File root;
            MessageDigest digest = sha256();
            ByteArrayOutputStream header = new ByteArrayOutputStream(HEADER_BYTES);
            long total = 0;
            byte[] buffer = new byte[COPY_BUFFER_BYTES];
            try (InputStream input = source) {
                if (input == null || privateDirectory == null || canceled == null || maximumBytes < HEADER_BYTES
                        || availableBytes < 0 || storageReserveBytes < 0 || publisher == null) {
                    throw new IllegalArgumentException("Invalid GGUF import parameters");
                }
                if (availableBytes < storageReserveBytes || availableBytes - storageReserveBytes < HEADER_BYTES) {
                    return result(Status.LOW_STORAGE, null, 0, null);
                }
                root = privateDirectory.getCanonicalFile();
                if (!privateDirectory.getAbsoluteFile().equals(root)) {
                    throw new IOException("Private model directory is invalid");
                }
                // Another import may create the directory between isDirectory and mkdirs.
                if (!privateDirectory.isDirectory() && !privateDirectory.mkdirs()
                        && !privateDirectory.isDirectory()) {
                    throw new IOException("Private model directory is unavailable");
                }
                if (!root.isDirectory() || !privateDirectory.getCanonicalFile().equals(root)) {
                    throw new IOException("Private model directory is invalid");
                }
                if (!hasLiveStorage(root, storageReserveBytes, HEADER_BYTES)) {
                    return result(Status.LOW_STORAGE, null, 0, null);
                }
                temporary = AndroidGgufPartialImports.create(root);
                try (FileOutputStream output = new FileOutputStream(temporary)) {
                    while (true) {
                        if (canceled.getAsBoolean()) return result(Status.CANCELED, null, total, null);
                        int count = input.read(buffer);
                        // A provider read may return only after cancellation was requested.
                        if (canceled.getAsBoolean()) return result(Status.CANCELED, null, total, null);
                        if (count < 0) break;
                        if (count == 0) throw new IOException("GGUF input made no progress");
                        if (count > maximumBytes - total) return result(Status.TOO_LARGE, null, total, null);
                        if (count > availableBytes - storageReserveBytes - total) {
                            return result(Status.LOW_STORAGE, null, total, null);
                        }
                        total += count;
                        digest.update(buffer, 0, count);
                        int headerCount = Math.min(count, HEADER_BYTES - header.size());
                        if (headerCount > 0) {
                            header.write(buffer, 0, headerCount);
                            if (header.size() == HEADER_BYTES
                                    && !headerCandidate(header.toByteArray(), maximumBytes)) {
                                return result(Status.INVALID_GGUF, null, total, null);
                            }
                        }
                        synchronized (STORAGE_WRITE_LOCK) {
                            if (canceled.getAsBoolean()) return result(Status.CANCELED, null, total - count, null);
                            if (!hasLiveStorage(root, storageReserveBytes, count)) {
                                return result(Status.LOW_STORAGE, null, total - count, null);
                            }
                            output.write(buffer, 0, count);
                        }
                    }
                    output.getFD().sync();
                }
            }
            if (canceled.getAsBoolean()) return result(Status.CANCELED, null, total, null);
            byte[] headerBytes = header.toByteArray();
            if (!headerCandidate(headerBytes, total)) {
                return result(Status.INVALID_GGUF, null, total, null);
            }
            String hash = hex(digest.digest());
            File destination = new File(root, hash + ".gguf");
            synchronized (AndroidGgufModelStore.class) {
                if (canceled.getAsBoolean()) return result(Status.CANCELED, null, total, null);
                if (destination.exists()) {
                    try (FileInputStream existing = openVerified(root, hash, total, canceled)) {
                        if (existing.getChannel().size() != total) {
                            throw new IOException("An existing model with this identity failed integrity checks");
                        }
                    } catch (InterruptedIOException interrupted) {
                        if (canceled.getAsBoolean()) return result(Status.CANCELED, null, total, null);
                        throw interrupted;
                    }
                    if (canceled.getAsBoolean()) return result(Status.CANCELED, null, total, null);
                    return result(Status.ALREADY_PRESENT, hash, total, hash);
                }
                // Hash the synchronized private copy, not only the bytes read from the provider.
                if (!temporary.isFile() || !temporary.getCanonicalFile().equals(temporary)) {
                    throw new IOException("Staged model is unavailable");
                }
                try (FileInputStream staged = new FileInputStream(temporary)) {
                    verifyOpenedModel(staged, hash, total, canceled);
                    if (staged.getChannel().size() != total) {
                        throw new IOException("Staged model size changed");
                    }
                } catch (InterruptedIOException interrupted) {
                    if (canceled.getAsBoolean()) return result(Status.CANCELED, null, total, null);
                    throw interrupted;
                }
                if (canceled.getAsBoolean()) return result(Status.CANCELED, null, total, null);
                // A dangling alias or a competing final name must never be replaced.
                publisher.publish(temporary, destination);
            }
            return result(Status.IMPORTED, hash, total, hash);
        } finally {
            if (temporary != null) AndroidGgufPartialImports.release(temporary);
        }
    }

    // The caller snapshot is an upper bound; concurrent imports must also consult live space.
    // This is a best-effort filesystem check, not an OS-level reservation.
    private static boolean hasLiveStorage(File root, long reserve, int nextBytes) {
        long usable = root.getUsableSpace();
        return usable >= reserve && usable - reserve >= nextBytes;
    }

    private static boolean headerCandidate(byte[] header, long size) {
        if (header.length != HEADER_BYTES || size < HEADER_BYTES || header[0] != 'G'
                || header[1] != 'G' || header[2] != 'U' || header[3] != 'F') return false;
        ByteBuffer bytes = ByteBuffer.wrap(header).order(ByteOrder.LITTLE_ENDIAN);
        if (Integer.toUnsignedLong(bytes.getInt(4)) != 3) return false;
        long tensors = bytes.getLong(8);
        long metadata = bytes.getLong(16);
        if (tensors <= 0 || tensors > MAX_TENSORS || metadata < 0 || metadata > MAX_METADATA_ENTRIES) return false;
        long remaining = size - HEADER_BYTES;
        if (metadata > remaining / 13) return false;
        remaining -= metadata * 13;
        return tensors <= remaining / 24;
    }

    /**
     * Reopens a staged model by its content identity, not a caller-supplied path.
     * The caller owns the returned read-only stream, rewound to byte zero. Use this
     * descriptor for subsequent reads rather than reopening the filename. The private
     * directory must remain app-owned and published files must not be modified in place.
     * This verifies bytes and the header candidate, not native model compatibility.
     */
    static FileInputStream openVerified(File privateDirectory, String modelId, long maximumBytes,
                                        BooleanSupplier canceled) throws IOException {
        if (privateDirectory == null || modelId == null || !modelId.matches("[0-9a-f]{64}")
                || maximumBytes < HEADER_BYTES || canceled == null) {
            throw new IllegalArgumentException("Invalid GGUF model reference");
        }
        checkReadCanceled(canceled);
        File root = privateDirectory.getCanonicalFile();
        File model = new File(root, modelId + ".gguf");
        if (!root.isDirectory() || !privateDirectory.getAbsoluteFile().equals(root)
                || !model.isFile() || !model.getCanonicalFile().equals(model)) {
            throw new IOException("Private GGUF model is unavailable");
        }
        FileInputStream input = new FileInputStream(model);
        try {
            verifyOpenedModel(input, modelId, maximumBytes, canceled);
            input.getChannel().position(0);
            checkReadCanceled(canceled);
            return input;
        } catch (IOException | RuntimeException | Error failure) {
            try {
                input.close();
            } catch (IOException closing) {
                failure.addSuppressed(closing);
            }
            throw failure;
        }
    }

    /** Read-only user-requested check of the exact inventory snapshot, not an engine load. */
    static void verifyStored(File privateDirectory, String modelId, long expectedBytes,
                             BooleanSupplier canceled) throws IOException {
        synchronized (AndroidGgufModelStore.class) {
            try (FileInputStream input = openVerified(privateDirectory, modelId, expectedBytes, canceled)) {
                if (input.getChannel().size() != expectedBytes) {
                    throw new IOException("Stored model changed; refresh the inventory");
                }
            }
            checkReadCanceled(canceled);
        }
    }

    private static void verifyOpenedModel(FileInputStream input, String modelId, long maximumBytes,
                                           BooleanSupplier canceled) throws IOException {
        long size = input.getChannel().size();
        if (size < HEADER_BYTES || size > maximumBytes) throw new IOException("Invalid GGUF model size");
        byte[] header = new byte[HEADER_BYTES];
        int offset = 0;
        while (offset < HEADER_BYTES) {
            checkReadCanceled(canceled);
            int count = input.read(header, offset, HEADER_BYTES - offset);
            if (count <= 0) throw new IOException("Incomplete GGUF model header");
            offset += count;
        }
        if (!headerCandidate(header, size)) throw new IOException("Invalid GGUF model header");
        MessageDigest digest = sha256();
        digest.update(header);
        long total = HEADER_BYTES;
        byte[] buffer = new byte[COPY_BUFFER_BYTES];
        while (true) {
            checkReadCanceled(canceled);
            int count = input.read(buffer);
            if (count < 0) break;
            if (count == 0 || count > size - total) throw new IOException("GGUF model size changed");
            total += count;
            digest.update(buffer, 0, count);
        }
        if (total != size || input.getChannel().size() != size || !modelId.equals(hex(digest.digest()))) {
            throw new IOException("GGUF model failed integrity checks");
        }
    }

    private static void checkReadCanceled(BooleanSupplier canceled) throws InterruptedIOException {
        if (canceled.getAsBoolean()) throw new InterruptedIOException("GGUF verification canceled");
    }

    private static MessageDigest sha256() {
        try {
            return MessageDigest.getInstance("SHA-256");
        } catch (NoSuchAlgorithmException impossible) {
            throw new IllegalStateException("SHA-256 is unavailable", impossible);
        }
    }

    private static String hex(byte[] value) {
        StringBuilder text = new StringBuilder(value.length * 2);
        for (byte item : value) text.append(String.format(java.util.Locale.ROOT, "%02x", item & 0xff));
        return text.toString();
    }

    private static Result result(Status status, String id, long size, String hash) {
        return new Result(status, id, size, hash);
    }
}
