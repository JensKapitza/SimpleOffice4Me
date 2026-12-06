package de.simpleoffice4me.android;

import android.content.ContentResolver;
import android.database.Cursor;
import android.os.CancellationSignal;
import android.provider.CalendarContract.Calendars;
import android.provider.CalendarContract.Events;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

/** Read-only provider boundary for an explicitly selected calendar and date range. */
final class AndroidCalendarImportProvider {
    static final int MAX_ROWS = 25;
    private static final int MAX_CALENDARS = 100;
    private static final int MAX_SCANNED_PER_PAGE = 100;
    private static final long MAX_RANGE_MS = 366L * 86_400_000;
    private static final String[] SOURCES = {Calendars._ID, Calendars.CALENDAR_DISPLAY_NAME,
            Calendars.ACCOUNT_TYPE, Calendars.ACCOUNT_NAME, Calendars.OWNER_ACCOUNT, Calendars.VISIBLE};
    static final String[] ROWS = {Events._ID, Events.CALENDAR_ID, Events.TITLE, Events.DTSTART, Events.DTEND,
            Events.ALL_DAY, Events.EVENT_TIMEZONE, Events.EVENT_END_TIMEZONE, Events.EVENT_LOCATION, Events.DELETED,
            Events.STATUS, Events.RRULE, Events.RDATE, Events.EXRULE, Events.EXDATE, Events.ORIGINAL_ID,
            Events.ORIGINAL_SYNC_ID, Events.ORIGINAL_INSTANCE_TIME, Events.DURATION, Events.LAST_SYNCED};

    record Source(long id, String label, String scope) {}
    record Page(List<AndroidCalendarImportRecord.Row> rows, int skipped, long after, boolean more) {}

    private final ContentResolver resolver;

    AndroidCalendarImportProvider(ContentResolver resolver) {
        this.resolver = resolver;
    }

    List<Source> sources(CancellationSignal signal) {
        List<Source> found = new ArrayList<>();
        String where = Calendars.VISIBLE + "=? AND " + Calendars.ACCOUNT_TYPE + "!=?";
        try (Cursor cursor = resolver.query(Calendars.CONTENT_URI, SOURCES, where,
                new String[]{"1", AndroidManagedSyncAccount.TYPE}, Calendars._ID + " ASC", signal)) {
            requireCursor(cursor);
            long previous = 0;
            while (cursor.moveToNext()) {
                signal.throwIfCanceled();
                Source source = source(cursor);
                if (source == null || source.id <= previous || found.size() >= MAX_CALENDARS)
                    throw new IllegalStateException("Calendar list is not safely enumerable");
                previous = source.id;
                found.add(source);
            }
        }
        return Collections.unmodifiableList(found);
    }

    Page read(Source selected, long after, long start, long end, CancellationSignal signal) {
        if (selected == null || selected.id <= 0 || after < 0 || start < 0
                || start >= end || end - start > MAX_RANGE_MS) throw new IllegalArgumentException("Invalid calendar range");
        signal.throwIfCanceled();
        requireCurrent(selected, signal);
        String where = Events.CALENDAR_ID + "=? AND " + Events._ID + ">? AND "
                + Events.DTSTART + ">=? AND " + Events.DTSTART + "<?";
        String[] args = {Long.toString(selected.id), Long.toString(after), Long.toString(start), Long.toString(end)};
        List<AndroidCalendarImportRecord.Row> rows = new ArrayList<>(MAX_ROWS);
        long lastSeen = after;
        int scanned = 0;
        int skipped = 0;
        boolean more = false;
        Boolean local = null;
        try (Cursor cursor = resolver.query(Events.CONTENT_URI, ROWS, where, args, Events._ID + " ASC", signal)) {
            requireCursor(cursor);
            while (cursor.moveToNext()) {
                signal.throwIfCanceled();
                if (rows.size() == MAX_ROWS || scanned == MAX_SCANNED_PER_PAGE) {
                    more = true;
                    break;
                }
                long id = cursor.getLong(0);
                if (id <= lastSeen || cursor.getLong(1) != selected.id || cursor.isNull(3)
                        || cursor.getLong(3) < start || cursor.getLong(3) >= end)
                    throw new IllegalStateException("Calendar event selection changed");
                lastSeen = id;
                scanned++;
                var item = event(cursor);
                var row = AndroidCalendarImportRecord.project(item);
                if (row == null && item.recurrence() && !item.deletedOrCancelled() && !cursor.isNull(11)) {
                    if (local == null) local = AndroidLocalAppointmentWriter.isLocalOwner(resolver, selected, signal);
                    if (local) row = series(selected, cursor, item, signal);
                }
                if (row == null) skipped++;
                else rows.add(row);
            }
        }
        requireCurrent(selected, signal);
        signal.throwIfCanceled();
        return new Page(Collections.unmodifiableList(rows), skipped, lastSeen, more);
    }

    private AndroidCalendarImportRecord.Row series(Source source, Cursor cursor,
            AndroidCalendarImportRecord.ProviderEvent item, CancellationSignal signal) {
        // Any additive rule, exception row or non-master marker rules out a lossless import.
        for (int i : new int[]{12, 13, 15, 16, 17}) {
            String value = cursor.getString(i);
            if (value != null && !value.isEmpty()) return null;
        }
        var result = AndroidCalendarImportSeries.project(item, cursor.getString(11), cursor.getString(18), cursor.getString(14));
        if (result == null) return null;
        String calendarId = Long.toString(source.id());
        String syncId;
        // Keep the additional sync-id projection out of the ordinary appointment path.
        try (Cursor current = resolver.query(Events.CONTENT_URI, new String[]{Events._SYNC_ID},
                Events.CALENDAR_ID + "=? AND " + Events._ID + "=?", new String[]{calendarId, result.id()},
                null, signal)) {
            requireCursor(current);
            if (!current.moveToFirst()) return null;
            syncId = current.getString(0);
            if (current.moveToNext()) return null;
        } catch (IllegalArgumentException unsupportedProjection) {
            return null;
        }
        boolean synced = syncId != null && !syncId.isEmpty();
        if (synced && syncId.length() > 1024) return null;
        String where = Events.CALENDAR_ID + "=? AND (" + Events.ORIGINAL_ID + "=?"
                + (synced ? " OR " + Events.ORIGINAL_SYNC_ID + "=?" : "") + ")";
        try (Cursor exceptions = resolver.query(Events.CONTENT_URI, new String[]{Events._ID}, where,
                synced ? new String[]{calendarId, result.id(), syncId} : new String[]{calendarId, result.id()},
                null, signal)) {
            requireCursor(exceptions);
            return exceptions.moveToFirst() ? null : result;
        }
    }

    AndroidCalendarImportRecord.Row readOne(Source selected, String id, CancellationSignal signal) {
        if (selected == null || id == null || !id.matches("[1-9][0-9]{0,18}"))
            throw new IllegalArgumentException("Invalid Android calendar row");
        signal.throwIfCanceled();
        requireCurrent(selected, signal);
        AndroidCalendarImportRecord.Row row;
        try (Cursor cursor = resolver.query(Events.CONTENT_URI, ROWS, Events.CALENDAR_ID + "=? AND " + Events._ID + "=?",
                new String[]{Long.toString(selected.id), id}, null, signal)) {
            requireCursor(cursor);
            if (!cursor.moveToFirst() || cursor.getLong(1) != selected.id || !id.equals(cursor.getString(0))
                    || cursor.isNull(3))
                throw new IllegalStateException("Android calendar row is no longer available");
            row = AndroidCalendarImportRecord.project(event(cursor));
            if (row == null || cursor.moveToNext()) throw new IllegalStateException("Ambiguous Android calendar row");
        }
        requireCurrent(selected, signal);
        signal.throwIfCanceled();
        return row;
    }

    private void requireCurrent(Source selected, CancellationSignal signal) {
        try (Cursor cursor = resolver.query(Calendars.CONTENT_URI, SOURCES, Calendars._ID + "=?",
                new String[]{Long.toString(selected.id)}, null, signal)) {
            requireCursor(cursor);
            Source current = cursor.moveToFirst() ? source(cursor) : null;
            if (current == null || !current.equals(selected) || cursor.moveToNext())
                throw new IllegalStateException("Android calendar is no longer available");
        }
    }

    private static Source source(Cursor cursor) {
        long id = cursor.getLong(0);
        String type = cursor.getString(2);
        String name = cursor.getString(3);
        String owner = cursor.getString(4);
        if (id <= 0 || cursor.getInt(5) != 1 || type == null || type.isEmpty()
                || AndroidManagedSyncAccount.TYPE.equals(type)) return null;
        return new Source(id, AndroidDeviceSourcePreview.safeText(cursor.getString(1), "Kalender " + id),
                scope(id, type, name, owner));
    }

    static String scope(long id, String type, String name, String owner) {
        try {
            MessageDigest hash = MessageDigest.getInstance("SHA-256");
            for (String value : new String[]{"android-calendar-v1", Long.toString(id), type, name, owner}) {
                if (value == null) {
                    hash.update((byte) 0);
                    continue;
                }
                if (value.length() > 1024) throw new IllegalArgumentException("Invalid calendar account identifier");
                byte[] bytes = value.getBytes(StandardCharsets.UTF_8);
                hash.update((byte) 1);
                hash.update((byte) (bytes.length >>> 8));
                hash.update((byte) bytes.length);
                hash.update(bytes);
            }
            StringBuilder result = new StringBuilder("calendar-");
            for (byte b : hash.digest()) {
                result.append(Character.forDigit((b & 0xFF) >>> 4, 16));
                result.append(Character.forDigit(b & 0xF, 16));
            }
            return result.toString();
        } catch (NoSuchAlgorithmException unavailable) {
            throw new IllegalStateException("SHA-256 unavailable", unavailable);
        }
    }

    static AndroidCalendarImportRecord.ProviderEvent event(Cursor cursor) {
        boolean series = false;
        for (int i = 11; i <= 18; i++) {
            String value = cursor.getString(i);
            if (value != null && !value.isEmpty()) series = true;
        }
        return new AndroidCalendarImportRecord.ProviderEvent(cursor.getLong(0), cursor.getString(2),
                cursor.getLong(3), cursor.isNull(4) ? null : cursor.getLong(4),
                cursor.isNull(5) ? -1 : cursor.getInt(5), cursor.getString(6), cursor.getString(7),
                cursor.getString(8), series,
                cursor.getInt(9) != 0 || cursor.getInt(10) == Events.STATUS_CANCELED || cursor.getInt(19) != 0);
    }

    private static void requireCursor(Cursor cursor) {
        if (cursor == null) throw new IllegalStateException("Android Calendar Provider unavailable");
    }
}
