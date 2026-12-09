package de.simpleoffice4me.android;

import android.Manifest;
import android.app.UiAutomation;
import android.content.ContentResolver;
import android.content.ContentUris;
import android.content.ContentValues;
import android.content.Context;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.database.Cursor;
import android.net.Uri;
import android.provider.CalendarContract;
import android.provider.CalendarContract.Calendars;
import android.provider.CalendarContract.Events;

import java.time.LocalDate;
import java.time.ZoneOffset;

/** Test-only data for the normal APK on a newly started disposable emulator. */
final class AndroidCalendarRoundtripFixture {
    private static final String PICKED = "SimpleOffice Acceptance Calendar 724";
    private static final String UNRELATED = "SimpleOffice Unselected Calendar 724";
    private static final String TITLE = "SimpleOffice Acceptance Appointment 724";
    private static final String CHANGED = "[PRIVAT] SimpleOffice Reviewed Appointment 724";
    private static final String ANDROID_EDITED = "SimpleOffice Android Edited Appointment 724";
    private static final String ROOM = "Synthetic room 724";
    private static final String UTC = "UTC";

    private record Fixture(long calendar, long event) {}

    private AndroidCalendarRoundtripFixture() {}

    static void run(Context target, UiAutomation automation, String stage, String date) {
        require("seed".equals(stage) || "verify-initial".equals(stage) || "verify-exported".equals(stage)
                        || "mutate-android".equals(stage) || "verify-android-edited".equals(stage),
                "Unknown calendar fixture stage");
        require(date != null && date.matches("[0-9]{4}-[0-9]{2}-[0-9]{2}"), "Invalid calendar fixture date");
        LocalDate day = LocalDate.parse(date);
        require(day.toString().equals(date) && day.getYear() >= 2026 && day.getYear() < 2100,
                "Invalid calendar fixture date");
        ContentResolver resolver = target.getContentResolver();
        // This instrumentation executes as the target APK's UID, not the test package's UID.
        SharedPreferences state = target.getSharedPreferences("calendar-roundtrip-acceptance", Context.MODE_PRIVATE);
        long start = day.atStartOfDay(ZoneOffset.UTC).toInstant().toEpochMilli();
        long end = day.plusDays(2).atStartOfDay(ZoneOffset.UTC).toInstant().toEpochMilli();
        Fixture picked;
        Fixture unrelated;
        if ("seed".equals(stage)) {
            require(!state.contains("day"), "Calendar fixture metadata is not new");
            automation.grantRuntimePermission(target.getPackageName(), Manifest.permission.READ_CALENDAR);
            automation.grantRuntimePermission(target.getPackageName(), Manifest.permission.WRITE_CALENDAR);
            require(count(resolver, Calendars.CONTENT_URI, Calendars._ID) == 0
                            && count(resolver, Events.CONTENT_URI, Events._ID) == 0,
                    "Calendar fixture requires a provider with no existing calendars or appointments");
            picked = create(resolver, PICKED, start, end);
            unrelated = create(resolver, UNRELATED, start, end);
            require(state.edit().putString("day", date)
                            .putLong("picked-calendar", picked.calendar()).putLong("picked-event", picked.event())
                            .putLong("unrelated-calendar", unrelated.calendar())
                            .putLong("unrelated-event", unrelated.event()).commit(),
                    "Could not save independent test fixture identities");
        } else {
            // Only the explicit synthetic edit stage may write. No stage here grants access.
            require(target.checkSelfPermission(Manifest.permission.READ_CALENDAR) == PackageManager.PERMISSION_GRANTED,
                    "The app did not already have its separately approved read permission");
            require(date.equals(state.getString("day", "")), "Calendar fixture date or seed changed");
            picked = fromState(state, "picked");
            unrelated = fromState(state, "unrelated");
        }
        require(count(resolver, Calendars.CONTENT_URI, Calendars._ID) == 2
                        && count(resolver, Events.CONTENT_URI, Events._ID) == 2,
                "Calendar fixture gained or lost a calendar or appointment");
        verify(resolver, unrelated, UNRELATED, TITLE, start, end);
        String expected = switch (stage) {
            case "verify-exported", "mutate-android" -> CHANGED;
            case "verify-android-edited" -> ANDROID_EDITED;
            default -> TITLE;
        };
        verify(resolver, picked, PICKED, expected, start, end);
        if ("mutate-android".equals(stage)) {
            require(target.checkSelfPermission(Manifest.permission.WRITE_CALENDAR) == PackageManager.PERMISSION_GRANTED,
                    "The app did not already have its separately approved write permission");
            ContentValues edit = new ContentValues();
            edit.put(Events.TITLE, ANDROID_EDITED);
            // CalendarProvider does not allow caller selection on the event-item URI.
            // Keep the conditional write, using the collection plus exact row ID.
            int changed = resolver.update(Events.CONTENT_URI, edit,
                    Events._ID + " = ? AND " + Events.CALENDAR_ID + " = ? AND " + Events.TITLE + " = ?",
                    new String[]{Long.toString(picked.event()), Long.toString(picked.calendar()), CHANGED});
            require(changed == 1, "The synthetic edit must update exactly the recorded Android event");
            verify(resolver, picked, PICKED, ANDROID_EDITED, start, end);
            verify(resolver, unrelated, UNRELATED, TITLE, start, end);
        }
    }

    private static int count(ContentResolver resolver, Uri uri, String key) {
        try (Cursor rows = resolver.query(uri, new String[]{key}, null, null, null)) {
            require(rows != null, "Calendar fixture could not read provider rows");
            return rows.getCount();
        }
    }

    private static Fixture create(ContentResolver resolver, String name, long start, long end) {
        ContentValues calendar = new ContentValues();
        calendar.put(Calendars.ACCOUNT_NAME, name);
        calendar.put(Calendars.ACCOUNT_TYPE, CalendarContract.ACCOUNT_TYPE_LOCAL);
        calendar.put(Calendars.NAME, name);
        calendar.put(Calendars.CALENDAR_DISPLAY_NAME, name);
        calendar.put(Calendars.CALENDAR_COLOR, 0xff475569);
        calendar.put(Calendars.CALENDAR_TIME_ZONE, UTC);
        calendar.put(Calendars.OWNER_ACCOUNT, name);
        calendar.put(Calendars.CALENDAR_ACCESS_LEVEL, Calendars.CAL_ACCESS_OWNER);
        calendar.put(Calendars.VISIBLE, 1);
        calendar.put(Calendars.SYNC_EVENTS, 1);
        Uri scope = Calendars.CONTENT_URI.buildUpon()
                .appendQueryParameter(CalendarContract.CALLER_IS_SYNCADAPTER, "true")
                .appendQueryParameter(Calendars.ACCOUNT_NAME, name)
                .appendQueryParameter(Calendars.ACCOUNT_TYPE, CalendarContract.ACCOUNT_TYPE_LOCAL).build();
        Uri inserted = resolver.insert(scope, calendar);
        require(inserted != null, "Calendar fixture insert was refused");
        long returnedId = ContentUris.parseId(inserted);
        require(returnedId >= 0, "Calendar fixture returned an invalid calendar identity");
        long calendarId = ManagedCalendarProviderAcceptance.awaitLocalCalendarFixture(resolver, returnedId, name);
        ContentValues appointment = new ContentValues();
        appointment.put(Events.CALENDAR_ID, calendarId);
        appointment.put(Events.TITLE, TITLE);
        appointment.put(Events.EVENT_LOCATION, ROOM);
        appointment.put(Events.DTSTART, start);
        appointment.put(Events.DTEND, end);
        appointment.put(Events.EVENT_TIMEZONE, UTC);
        appointment.put(Events.ALL_DAY, 1);
        appointment.put(Events.STATUS, Events.STATUS_CONFIRMED);
        return new Fixture(calendarId, positiveId(resolver.insert(Events.CONTENT_URI, appointment)));
    }

    private static long positiveId(Uri value) {
        require(value != null, "Calendar fixture insert was refused");
        long id = ContentUris.parseId(value);
        require(id > 0, "Calendar fixture returned an invalid identity");
        return id;
    }

    private static Fixture fromState(SharedPreferences state, String key) {
        long calendar = state.getLong(key + "-calendar", 0);
        long event = state.getLong(key + "-event", 0);
        require(calendar > 0 && event > 0, "Calendar fixture has no recorded identity");
        return new Fixture(calendar, event);
    }

    private static void verify(ContentResolver resolver, Fixture fixture, String name, String title,
                               long start, long end) {
        try (Cursor row = resolver.query(ContentUris.withAppendedId(Calendars.CONTENT_URI, fixture.calendar()),
                new String[]{Calendars.ACCOUNT_NAME, Calendars.ACCOUNT_TYPE, Calendars.CALENDAR_DISPLAY_NAME},
                null, null, null)) {
            require(row != null && row.moveToFirst() && name.equals(row.getString(0))
                            && CalendarContract.ACCOUNT_TYPE_LOCAL.equals(row.getString(1))
                            && name.equals(row.getString(2)) && !row.moveToNext(),
                    "A fixture calendar changed identity or account");
        }
        try (Cursor row = resolver.query(ContentUris.withAppendedId(Events.CONTENT_URI, fixture.event()),
                new String[]{Events.CALENDAR_ID, Events.TITLE, Events.EVENT_LOCATION, Events.DTSTART, Events.DTEND,
                        Events.EVENT_TIMEZONE, Events.ALL_DAY, Events.DELETED, Events.STATUS}, null, null, null)) {
            require(row != null && row.moveToFirst() && row.getLong(0) == fixture.calendar()
                            && title.equals(row.getString(1)) && ROOM.equals(row.getString(2))
                            && row.getLong(3) == start && row.getLong(4) == end && UTC.equals(row.getString(5))
                            && row.getInt(6) == 1 && row.getInt(7) == 0 && row.getInt(8) == Events.STATUS_CONFIRMED
                            && !row.moveToNext(), "Calendar fixture identity, title or untouched fields did not match");
        }
    }

    private static void require(boolean good, String message) {
        if (!good) throw new AssertionError(message);
    }
}
