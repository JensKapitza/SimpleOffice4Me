// SPDX-License-Identifier: GPL-3.0-or-later
package de.simpleoffice4me.android;

import java.io.IOException;
import java.io.InputStream;
import java.util.Objects;

/** Admission for a single explicitly selected document; size metadata is not trusted. */
final class AndroidGgufImportPolicy {
    static final long MAXIMUM_BYTES = 8L * 1024 * 1024 * 1024;
    static final long RESERVE_BYTES = 256L * 1024 * 1024;
    private static final long HEADER_BYTES = 24;

    enum Admission { READY, UNKNOWN_SIZE, INVALID_SIZE, TOO_LARGE, LOW_STORAGE }

    private AndroidGgufImportPolicy() { }

    static Admission admit(long declaredBytes, long availableBytes) {
        if (declaredBytes < 0) return Admission.UNKNOWN_SIZE;
        if (declaredBytes < HEADER_BYTES) return Admission.INVALID_SIZE;
        if (declaredBytes > MAXIMUM_BYTES) return Admission.TOO_LARGE;
        if (availableBytes < RESERVE_BYTES || declaredBytes > availableBytes - RESERVE_BYTES) {
            return Admission.LOW_STORAGE;
        }
        return Admission.READY;
    }

    /** Require the promised byte count before the store may publish the file. */
    static InputStream exactLength(InputStream source, long declaredBytes) {
        Objects.requireNonNull(source);
        if (declaredBytes < HEADER_BYTES || declaredBytes > MAXIMUM_BYTES) {
            throw new IllegalArgumentException("Invalid selected model size");
        }
        return new InputStream() {
            private long remaining = declaredBytes;

            @Override public int read() throws IOException {
                int value = source.read();
                if (remaining == 0) {
                    if (value != -1) throw new IOException("Selected model grew during import");
                    return -1;
                }
                if (value == -1) throw new IOException("Selected model was truncated");
                remaining--;
                return value;
            }

            @Override public int read(byte[] buffer, int offset, int length) throws IOException {
                Objects.requireNonNull(buffer);
                if (offset < 0 || length < 0 || offset > buffer.length - length) {
                    throw new IndexOutOfBoundsException();
                }
                if (length == 0) return 0;
                if (remaining == 0) return read(); // EOF or one extra byte is an error.
                int count = source.read(buffer, offset, (int) Math.min(length, remaining));
                if (count < 0) throw new IOException("Selected model was truncated");
                remaining -= count;
                return count;
            }

            @Override public void close() throws IOException { source.close(); }
        };
    }
}
