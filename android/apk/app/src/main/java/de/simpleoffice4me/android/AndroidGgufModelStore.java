// SPDX-License-Identifier: GPL-3.0-or-later
package de.simpleoffice4me.android;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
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

    private AndroidGgufModelStore() { }

    /**
     * Copies an already user-selected stream into the supplied app-private directory.
     * The caller owns URI permission handling and must pass a private app directory.
     * This method closes the supplied stream on all exits, before publication.
     */
    static Result stage(InputStream source, File privateDirectory, long maximumBytes,
                        long availableBytes, long storageReserveBytes,
                        BooleanSupplier canceled) throws IOException {
        File temporary = null;
        boolean published = false;
        try {
            File root;
            MessageDigest digest = sha256();
            ByteArrayOutputStream header = new ByteArrayOutputStream(HEADER_BYTES);
            long total = 0;
            byte[] buffer = new byte[COPY_BUFFER_BYTES];
            try (InputStream input = source) {
                if (input == null || privateDirectory == null || canceled == null || maximumBytes < HEADER_BYTES
                        || availableBytes < 0 || storageReserveBytes < 0) {
                    throw new IllegalArgumentException("Invalid GGUF import parameters");
                }
                if (availableBytes < storageReserveBytes || availableBytes - storageReserveBytes < HEADER_BYTES) {
                    return result(Status.LOW_STORAGE, null, 0, null);
                }
                if (!privateDirectory.isDirectory() && !privateDirectory.mkdirs()) {
                    throw new IOException("Private model directory is unavailable");
                }
                root = privateDirectory.getCanonicalFile();
                if (!root.isDirectory() || !privateDirectory.getAbsoluteFile().equals(root)) {
                    throw new IOException("Private model directory is invalid");
                }
                if (!hasLiveStorage(root, storageReserveBytes, HEADER_BYTES)) {
                    return result(Status.LOW_STORAGE, null, 0, null);
                }
                temporary = File.createTempFile("import-", ".part", root);
                try (FileOutputStream output = new FileOutputStream(temporary)) {
                    while (true) {
                        if (canceled.getAsBoolean()) return result(Status.CANCELED, null, total, null);
                        int count = input.read(buffer);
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
                    if (!destination.isFile() || !destination.getCanonicalFile().equals(destination)
                            || destination.length() != total || !hash.equals(hashFile(destination))) {
                        throw new IOException("An existing model with this identity failed integrity checks");
                    }
                    if (canceled.getAsBoolean()) return result(Status.CANCELED, null, total, null);
                    return result(Status.ALREADY_PRESENT, hash, total, hash);
                }
                if (!temporary.renameTo(destination)) throw new IOException("Could not publish staged model");
                published = true;
            }
            return result(Status.IMPORTED, hash, total, hash);
        } finally {
            if (!published && temporary != null && temporary.exists() && !temporary.delete()) {
                throw new IOException("Could not remove incomplete model import");
            }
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

    private static String hashFile(File file) throws IOException {
        MessageDigest digest = sha256();
        byte[] buffer = new byte[COPY_BUFFER_BYTES];
        try (InputStream input = new java.io.FileInputStream(file)) {
            int count;
            while ((count = input.read(buffer)) >= 0) {
                if (count > 0) digest.update(buffer, 0, count);
            }
        }
        return hex(digest.digest());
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
