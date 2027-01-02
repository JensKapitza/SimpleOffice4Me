// SPDX-License-Identifier: GPL-3.0-or-later
package de.simpleoffice4me.android.gguf;

import java.util.concurrent.atomic.AtomicLong;

/** Internal JNI contract for a serial, OS-isolated native inference worker. */
public final class GgufNativeInference {
    private static final AtomicLong SEQUENCE = new AtomicLong();

    private GgufNativeInference() { }

    /** IDs are process-local, never reused, including after service recreation. */
    public static long nextRequestId() {
        return SEQUENCE.updateAndGet(Math::incrementExact);
    }

    // Caller loads only the packaged library and retains exclusive ownership of
    // the verified read-only descriptor until the native call returns.
    public static native byte[] infer(long requestId, int descriptor, long expectedBytes,
            long maximumBytes, long availableBytes, long reserveBytes, long workingBytes,
            int contextTokens, int outputTokens, int threads, long timeoutMillis, byte[] prompt);

    /** Cooperative cancellation, callable from a separate worker thread. */
    public static native boolean cancel(long requestId);
}
