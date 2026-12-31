// SPDX-License-Identifier: GPL-3.0-or-later
import de.simpleoffice4me.android.gguf.GgufMemoryScreen;
import static de.simpleoffice4me.android.gguf.GgufMemoryScreen.Result.*;

public final class GgufMemoryScreenAcceptance {
    private static final long M = 1024L * 1024L;
    private static int checked;

    private static void expect(GgufMemoryScreen.Result expected, long file, long available,
                               long total, long threshold, boolean low) {
        GgufMemoryScreen.Result actual = GgufMemoryScreen.evaluate(file, available, total, threshold, low);
        if (actual != expected) throw new AssertionError(expected + " != " + actual);
        checked++;
    }

    public static void main(String[] args) {
        expect(BUDGET_ONLY, M, 769*M, 1024*M, 0, false);
        expect(INSUFFICIENT, M, 769*M-1, 1024*M, 0, false);
        expect(INSUFFICIENT, M, 255*M, 1024*M, 0, false);
        expect(INSUFFICIENT, M, 768*M, 1024*M, 0, false);
        expect(BUDGET_ONLY, M, 1025*M, 2048*M, 512*M, false);
        expect(INSUFFICIENT, M, 1025*M-1, 2048*M, 512*M, false);
        expect(LOW_MEMORY, M, 2048*M, 2048*M, 0, true);
        expect(UNKNOWN, M, -1, 2048*M, 0, false);
        expect(UNKNOWN, M, 0, 0, 0, false);
        expect(UNKNOWN, M, 1025*M, 1024*M, 0, false);
        expect(UNKNOWN, M, 1024*M, 1024*M, -1, false);
        expect(UNKNOWN, M, 1024*M, 1024*M, 1025*M, false);
        expect(UNKNOWN, 0, 1024*M, 1024*M, 0, false);
        expect(UNKNOWN, -1, 1024*M, 1024*M, 0, false);
        expect(INSUFFICIENT, M, 0, 1024*M, 0, false);
        expect(INSUFFICIENT, Long.MAX_VALUE, Long.MAX_VALUE, Long.MAX_VALUE, 0, false);
        expect(BUDGET_ONLY, Long.MAX_VALUE-768*M, Long.MAX_VALUE, Long.MAX_VALUE, 0, false);
        expect(INSUFFICIENT, 1, Long.MAX_VALUE, Long.MAX_VALUE, Long.MAX_VALUE, false);
        System.out.println("PASS GGUF advisory memory screening: " + checked + " checks");
    }
}
