package de.simpleoffice4me.android;

/** Bounded foreground contact-import progress; no Android or network dependencies. */
final class AndroidContactBulkImport {
    private static final int MAX_RECORDS = 10_000;
    private static final int MAX_PAGE_ROWS = 25;

    record Page<T>(T value, long after, boolean more, int rows, int skipped, int conflicts) {}
    record Receipt(int created, int unchanged) {}
    record Progress(long after, int created, int unchanged, int skipped, int conflicts) {
        static Progress start(long after) {
            if (after < 0) throw new IllegalArgumentException("Invalid contact cursor");
            return new Progress(after, 0, 0, 0, 0);
        }
        int processed() { return created + unchanged + skipped; }
    }
    record Step(Progress progress, boolean more) {
        // Leave the next page intact if its maximum size could exceed the window.
        boolean needsNextWindow() { return more && progress.processed() > MAX_RECORDS - MAX_PAGE_ROWS; }
    }

    interface Reader<T> { Page<T> read(long after) throws Exception; }
    interface Writer<T> { Receipt commit(Page<T> page) throws Exception; }

    private AndroidContactBulkImport() {}

    static <T> Step next(Progress previous, Page<T> approved, Reader<T> reader, Writer<T> writer) throws Exception {
        long alreadyProcessed = (long) previous.created() + previous.unchanged() + previous.skipped();
        if (previous.after() < 0 || previous.created() < 0 || previous.unchanged() < 0 || previous.skipped() < 0
                || previous.conflicts() < 0 || previous.conflicts() > previous.skipped()
                || alreadyProcessed >= MAX_RECORDS)
            throw new IllegalStateException("Invalid or completed Android contact import window");
        Page<T> page = reader.read(previous.after());
        if (approved != null && !approved.equals(page))
            throw new IllegalStateException("Android contacts changed after preview");
        int count = page.rows() + page.skipped();
        if (page.rows() < 0 || page.rows() > MAX_PAGE_ROWS || page.skipped() < 0
                || page.skipped() > MAX_PAGE_ROWS || count > MAX_PAGE_ROWS
                || page.conflicts() < 0 || page.conflicts() > page.skipped()
                || (count == 0 ? page.more() || page.after() != previous.after() : page.after() <= previous.after())
                || previous.processed() + count > MAX_RECORDS)
            throw new IllegalStateException("Invalid or oversized Android contact page");
        Receipt receipt = page.rows() == 0 ? new Receipt(0, 0) : writer.commit(page);
        if (receipt.created() < 0 || receipt.unchanged() < 0 || receipt.created() > page.rows()
                || receipt.unchanged() != page.rows() - receipt.created())
            throw new IllegalStateException("Invalid Android contact receipt");
        return new Step(new Progress(page.after(), previous.created() + receipt.created(),
                previous.unchanged() + receipt.unchanged(), previous.skipped() + page.skipped(),
                previous.conflicts() + page.conflicts()), page.more());
    }
}
