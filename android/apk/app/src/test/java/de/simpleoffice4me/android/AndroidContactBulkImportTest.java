package de.simpleoffice4me.android;

import org.junit.Test;

public final class AndroidContactBulkImportTest {
    private static void check(boolean value) {
        if (!value) throw new AssertionError("Unexpected bulk import state");
    }

    @Test
    public void processesTenThousandWithOneStartAndCountsLinkedAndSkipped() throws Exception {
        var progress = AndroidContactBulkImport.Progress.start(0);
        int calls = 0;
        boolean more;
        do {
            var step = AndroidContactBulkImport.next(progress, null, after -> {
                int size = (int) Math.min(25, 10_000 - after);
                return new AndroidContactBulkImport.Page<>("source", after + size, after + size < 10_000,
                        size - 2, 2, 1);
            }, page -> new AndroidContactBulkImport.Receipt(20, 3));
            progress = step.progress();
            more = step.more();
            calls++;
        } while (more);
        check(calls == 400 && progress.after() == 10_000 && progress.created() == 8_000);
        check(progress.unchanged() == 1_200 && progress.skipped() == 800 && progress.conflicts() == 400);
    }

    @Test
    public void skippedOnlyPageAdvancesAndEmptyEndDoesNotWrite() throws Exception {
        var first = AndroidContactBulkImport.next(AndroidContactBulkImport.Progress.start(0), null,
                after -> new AndroidContactBulkImport.Page<>("source", 25, true, 0, 25, 3),
                page -> { throw new AssertionError("Skipped records must not be written"); });
        var end = AndroidContactBulkImport.next(first.progress(), null,
                after -> new AndroidContactBulkImport.Page<>("source", after, false, 0, 0, 0),
                page -> { throw new AssertionError("Empty page must not be written"); });
        check(!end.more() && end.progress().processed() == 25 && end.progress().conflicts() == 3);
    }

    @Test
    public void refusesChangedApprovalAndStalledCursorBeforeWrites() throws Exception {
        var start = AndroidContactBulkImport.Progress.start(0);
        var approved = new AndroidContactBulkImport.Page<>("old", 21, false, 21, 0, 0);
        for (var invalid : java.util.List.of(new AndroidContactBulkImport.Page<>("new", 21, false, 21, 0, 0),
                new AndroidContactBulkImport.Page<>("old", 0, true, 21, 0, 0))) {
            try {
                AndroidContactBulkImport.next(start, invalid.after() == 0 ? null : approved, after -> invalid,
                        page -> { throw new AssertionError("Invalid page must not be written"); });
                throw new AssertionError("Invalid page accepted");
            } catch (IllegalStateException expected) {
                check(start.processed() == 0);
            }
        }
    }

    @Test
    public void stopsAtLimitAndDoesNotAdvanceOnInvalidReceiptOrFailure() throws Exception {
        var atLimit = new AndroidContactBulkImport.Progress(10_000, 10_000, 0, 0, 0);
        try {
            AndroidContactBulkImport.next(atLimit, null,
                    after -> new AndroidContactBulkImport.Page<>("source", after + 1, false, 1, 0, 0),
                    page -> { throw new AssertionError("Limit must be checked before writing"); });
            throw new AssertionError("Limit was ignored");
        } catch (IllegalStateException expected) { check(atLimit.processed() == 10_000); }
        var start = AndroidContactBulkImport.Progress.start(0);
        for (boolean fail : new boolean[]{true, false}) {
            try {
                AndroidContactBulkImport.next(start, null,
                        after -> new AndroidContactBulkImport.Page<>("source", 21, false, 21, 0, 0), page -> {
                            if (fail) throw new java.io.IOException("synthetic failure");
                            return new AndroidContactBulkImport.Receipt(20, 0);
                        });
                throw new AssertionError("Invalid result accepted");
            } catch (java.io.IOException | IllegalStateException expected) { check(start.processed() == 0); }
        }
        var retry = AndroidContactBulkImport.next(start, null,
                after -> new AndroidContactBulkImport.Page<>("source", 21, false, 21, 0, 0),
                page -> new AndroidContactBulkImport.Receipt(0, 21));
        check(retry.progress().created() == 0 && retry.progress().unchanged() == 21);
    }
}
