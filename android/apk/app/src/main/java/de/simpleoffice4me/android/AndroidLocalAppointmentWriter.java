package de.simpleoffice4me.android;

import android.content.ContentProviderOperation;
import android.content.ContentResolver;
import android.content.ContentValues;
import android.database.Cursor;
import android.os.CancellationSignal;
import android.provider.CalendarContract;
import android.provider.CalendarContract.Attendees;
import android.provider.CalendarContract.Calendars;
import android.provider.CalendarContract.Events;
import android.provider.CalendarContract.Reminders;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.function.BooleanSupplier;
import java.util.regex.Pattern;

/** Only an owned, device-local, standalone appointment may accept a confirmed text edit. */
final class AndroidLocalAppointmentWriter {
    private static final String LOCAL = CalendarContract.ACCOUNT_TYPE_LOCAL;
    private static final String CALENDAR = Calendars._ID + "=? AND " + Calendars.ACCOUNT_TYPE + "=? AND "
            + Calendars.CALENDAR_ACCESS_LEVEL + "=? AND " + Calendars.VISIBLE + "=1";
    private static final Pattern ID = Pattern.compile("[1-9][0-9]{0,18}");

    private AndroidLocalAppointmentWriter() {}

    static boolean isLocalOwner(ContentResolver resolver, AndroidCalendarImportProvider.Source source,
                                CancellationSignal signal) {
        return owner(resolver, source, signal) != null;
    }

    private static String owner(ContentResolver resolver, AndroidCalendarImportProvider.Source source,
                                CancellationSignal signal) {
        try (Cursor cursor = resolver.query(Calendars.CONTENT_URI,
                new String[]{Calendars.ACCOUNT_NAME, Calendars.OWNER_ACCOUNT}, CALENDAR, calendarArgs(source),
                null, signal)) {
            if (cursor == null || !cursor.moveToFirst()) return null;
            String name = cursor.getString(0);
            String owner = cursor.getString(1);
            if (name == null || name.isEmpty() || !name.equals(owner) || cursor.moveToNext()
                    || !AndroidCalendarImportProvider.scope(source.id(), LOCAL, name, owner).equals(source.scope()))
                return null;
            return name;
        }
    }

    static void replace(ContentResolver resolver, AndroidCalendarImportProvider.Source source,
                        AndroidCalendarImportRecord.Row expected, Map<String, String> changes,
                        CancellationSignal signal, BooleanSupplier current) throws Exception {
        ContentValues values = validateChanges(expected, changes);
        check(signal, current);
        String owner = owner(resolver, source, signal);
        if (owner == null) throw new SecurityException("The selected Android calendar is not locally owned");
        ArrayList<ContentProviderOperation> writes = new ArrayList<>();
        writes.add(ContentProviderOperation.newAssertQuery(Calendars.CONTENT_URI)
                .withSelection(CALENDAR + " AND " + Calendars.ACCOUNT_NAME + "=? AND " + Calendars.OWNER_ACCOUNT + "=?",
                        new String[]{Long.toString(source.id()), LOCAL, ownerLevel(), owner, owner})
                .withExpectedCount(1).build());
        writes.add(ContentProviderOperation.newAssertQuery(Attendees.CONTENT_URI)
                .withSelection(Attendees.EVENT_ID + "=?", new String[]{expected.id()}).withExpectedCount(0).build());
        writes.add(ContentProviderOperation.newAssertQuery(Reminders.CONTENT_URI)
                .withSelection(Reminders.EVENT_ID + "=?", new String[]{expected.id()}).withExpectedCount(0).build());
        writes.add(checkedWrite(resolver, source, expected, values, signal));
        check(signal, current);
        resolver.applyBatch(CalendarContract.AUTHORITY, writes);
    }

    private static ContentProviderOperation checkedWrite(ContentResolver resolver, AndroidCalendarImportProvider.Source source,
            AndroidCalendarImportRecord.Row expected, ContentValues values, CancellationSignal signal) {
        String[] columns = AndroidCalendarImportProvider.ROWS;
        String where = Events._ID + "=? AND " + Events.CALENDAR_ID + "=?";
        String[] args = {expected.id(), Long.toString(source.id())};
        StringBuilder exact = new StringBuilder(where);
        List<String> exactArgs = new ArrayList<>();
        java.util.Collections.addAll(exactArgs, args);
        try (Cursor cursor = resolver.query(Events.CONTENT_URI, columns, where, args, null, signal)) {
            if (cursor == null || !cursor.moveToFirst() || cursor.getLong(1) != source.id()
                    || !expected.equals(AndroidCalendarImportRecord.project(AndroidCalendarImportProvider.event(cursor))))
                throw new IllegalStateException("Android appointment changed");
            for (int i = 2; i < columns.length; i++) {
                exact.append(" AND ").append(columns[i]);
                if (cursor.isNull(i)) exact.append(" IS NULL");
                else {
                    exact.append("=?");
                    exactArgs.add(cursor.getString(i));
                }
            }
            if (cursor.moveToNext()) throw new IllegalStateException("Ambiguous Android appointment");
        }
        // A collection update, not an item URI: the exact projection predicates
        // must still match when CalendarProvider executes the transaction.
        return ContentProviderOperation.newUpdate(Events.CONTENT_URI).withValues(values)
                .withSelection(exact.toString(), exactArgs.toArray(new String[0])).withExpectedCount(1).build();
    }

    private static ContentValues validateChanges(AndroidCalendarImportRecord.Row expected, Map<String, String> changes) {
        if (expected == null || !ID.matcher(expected.id()).matches() || changes.isEmpty() || changes.size() > 4)
            throw new IllegalArgumentException("Invalid Android appointment edit");
        ContentValues values = new ContentValues();
        for (var field : changes.entrySet()) {
            String value = field.getValue();
            if (!AndroidCalendarImportRecord.validText(value, 250)) throw new IllegalArgumentException("Invalid text value");
            switch (field.getKey()) {
                case "title" -> {
                    if (value.isEmpty() || value.equals(expected.title())) throw new IllegalArgumentException("Invalid title");
                    values.put(Events.TITLE, value);
                }
                case "location" -> {
                    if (value.equals(expected.location())) throw new IllegalArgumentException("Location is unchanged");
                    values.put(Events.EVENT_LOCATION, value);
                }
                case "start", "end" -> {
                    String old = "start".equals(field.getKey()) ? expected.start() : expected.end();
                    if (value.equals(old)) throw new IllegalArgumentException("Appointment time is unchanged");
                    values.put("start".equals(field.getKey()) ? Events.DTSTART : Events.DTEND,
                            AndroidCalendarImportRecord.parseUtc(value, expected.allDay()));
                }
                default -> throw new IllegalArgumentException("Invalid Android appointment field");
            }
        }
        if (values.containsKey(Events.DTSTART) || values.containsKey(Events.DTEND)) {
            long start = AndroidCalendarImportRecord.parseUtc(changes.getOrDefault("start", expected.start()), expected.allDay());
            long end = AndroidCalendarImportRecord.parseUtc(changes.getOrDefault("end", expected.end()), expected.allDay());
            if (end <= start) throw new IllegalArgumentException("Invalid appointment range");
            values.put(Events.DTSTART, start);
            values.put(Events.DTEND, end);
        }
        return values;
    }

    private static String[] calendarArgs(AndroidCalendarImportProvider.Source source) {
        return new String[]{Long.toString(source.id()), LOCAL, ownerLevel()};
    }

    private static String ownerLevel() { return Integer.toString(Calendars.CAL_ACCESS_OWNER); }

    private static void check(CancellationSignal signal, BooleanSupplier current) {
        signal.throwIfCanceled();
        if (!current.getAsBoolean()) throw new SecurityException("Android appointment approval is no longer current");
    }
}
