// SPDX-License-Identifier: GPL-3.0-or-later
package de.simpleoffice4me.android.gguf;

/** Advisory snapshot only: never an engine admission or an allocation bound. */
public final class GgufMemoryScreen {
    private static final long MIB = 1024L * 1024L;
    public static final long WORKING_BYTES = 512 * MIB;
    public static final long MIN_RESERVE_BYTES = 256 * MIB;

    public enum Result { UNKNOWN, LOW_MEMORY, INSUFFICIENT, BUDGET_ONLY }

    private GgufMemoryScreen() { }

    public static Result evaluate(long fileBytes, long available, long total,
                                  long systemThreshold, boolean lowMemory) {
        if (fileBytes <= 0 || total <= 0 || available < 0 || available > total
                || systemThreshold < 0 || systemThreshold > total) return Result.UNKNOWN;
        if (lowMemory) return Result.LOW_MEMORY;
        long reserve = Math.max(systemThreshold, MIN_RESERVE_BYTES);
        if (available < reserve) return Result.INSUFFICIENT;
        long budget = available - reserve;
        if (budget < WORKING_BYTES || fileBytes > budget - WORKING_BYTES) {
            return Result.INSUFFICIENT;
        }
        return Result.BUDGET_ONLY;
    }
}
